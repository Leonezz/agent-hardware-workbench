//! One actor owns the connection. The pipe worker can block on either stream,
//! but may never queue the next operation before the last response is flushed.
use super::{Cli, Cmd, Gpio, enable_fixture, execute, parse_guides, select};
use anyhow::{Context, Result, bail, ensure};
use g1_domain::{Pin, Uid};
use g1_host::RunSignal;
use g1_links::Host;
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    io::{self, BufRead, Read, Write},
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc::{self, Receiver, RecvTimeoutError, SyncSender},
    },
    thread,
    time::{Duration, Instant},
};

pub const HELP: &str = r#"每行一个 JSON 对象，含换行最多 2048 字节。依次返回 line、ok、simulated、run_signal 和 result 或 error。
启动时枚举，discover 返回本次已核验的快照。无启动消息。错误后退出，不重试或自动换设备。
pin 为 0…7，mask 为 60 位十六进制字符串。定位 1…5000 ms，积分 10…100 ms，步进 10。
{"op":"discover"}
{"op":"read","addr":2}
{"op":"guides","addr":2,"mask":"0x800000000000001"}
{"op":"gpio","addr":2,"pin":0,"mode":"input"}
{"op":"gpio","addr":2,"pin":0,"mode":"pull-low","allow_drive":true}
{"op":"gpio","addr":2,"pin":0,"mode":"release"}
{"op":"gpio","addr":2,"pin":0,"mode":"hiz"}
{"op":"identify","addr":1,"ms":1200}
{"op":"integration","addr":4,"ms":30}
{"op":"stop"}

stop 明确请求全网停止并退出，后续行丢弃。{"op":"quit"} 或 EOF 只结束会话，已授权的夹具先请求子板停止再撤回 DTR。
--serial 路径默认只读，写入及全网停止还需 --uid。双板另需 --bench-io，UID 指向 2 号底板。
夹具首次 read 2、guides 2 或 gpio 2 时请求 RUN，最多 60 秒。保持灯亮须按时发 read，无自动续拉低。
拉低需逐次许可，受固件共享的 300 ms 开漏租约限制。run_signal 仅表示主机请求，非电气测量。"#;

#[derive(clap::Args, Clone, Copy)]
pub struct Options {
    /// 等待完整请求和刷新回复的最长时间（100…30000 ms），超时终止
    #[arg(long, default_value_t = 5000, value_parser = clap::value_parser!(u64).range(100..=30000))]
    idle_ms: u64,
}

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "kebab-case", deny_unknown_fields)]
enum Request {
    Discover {},
    Read {
        addr: u16,
    },
    Guides {
        addr: u16,
        mask: String,
    },
    Gpio {
        addr: u16,
        pin: u8,
        mode: Gpio,
        #[serde(default)]
        allow_drive: bool,
    },
    Identify {
        addr: u16,
        ms: u16,
    },
    Integration {
        addr: u16,
        ms: u16,
    },
    Stop {},
    Quit {},
}

const MAX_LINE: usize = 2048;
type Line = io::Result<Vec<u8>>;
type Response = (String, bool);

fn pipe(lines: &SyncSender<Line>, replies: Receiver<Response>) -> io::Result<()> {
    let mut input = io::stdin().lock();
    loop {
        let mut buf = Vec::new();
        if input
            .by_ref()
            .take(MAX_LINE as u64 + 1)
            .read_until(b'\n', &mut buf)?
            == 0
        {
            return Ok(());
        }
        if lines.send(Ok(buf)).is_err() {
            return Ok(());
        }
        let Ok((reply, last)) = replies.recv() else {
            return Ok(());
        };
        let mut output = io::stdout().lock();
        writeln!(output, "{reply}")?;
        output.flush()?;
        if last {
            return Ok(());
        }
    }
}

struct Session {
    bench: Host,
    uid: Option<Uid>,
    simulated: bool,
    fixture: bool,
    idle: Duration,
    run: Option<Run>,
}

// A telemetry read can involve many serial frames. Interrupt the host's
// bounded per-frame waits as well as the pipe wait on either deadline.
struct Run {
    end: Instant,
    alarm: SyncSender<Instant>,
    poll: Instant,
    next_addr: u16,
}

impl Run {
    fn start(bench: &mut Host) -> Self {
        let end = Instant::now() + Duration::from_secs(60);
        let (alarm, deadlines) = mpsc::sync_channel(1);
        let expired = Arc::new(AtomicBool::new(false));
        bench.set_interrupt(expired.clone());
        thread::spawn(move || {
            let mut until = end;
            while Instant::now() < until {
                match deadlines.recv_timeout(until.saturating_duration_since(Instant::now())) {
                    Ok(deadline) => until = end.min(deadline),
                    Err(RecvTimeoutError::Timeout) => break,
                    Err(RecvTimeoutError::Disconnected) => return,
                }
            }
            expired.store(true, Ordering::Release);
        });
        Self {
            end,
            alarm,
            poll: Instant::now(),
            next_addr: 2,
        }
    }
}

impl Session {
    fn request(&mut self, line: &[u8]) -> Result<(Value, bool)> {
        ensure!(line.len() <= MAX_LINE, "请求超过 {MAX_LINE} 字节");
        ensure!(line.ends_with(b"\n"), "缺少换行，拒绝执行不完整请求");
        let op = serde_json::from_slice::<Request>(line)?;
        if self.fixture {
            ensure!(
                matches!(
                    op,
                    Request::Discover {}
                        | Request::Read { addr: 2 }
                        | Request::Gpio { addr: 2, .. }
                        | Request::Guides { addr: 2, .. }
                        | Request::Stop {}
                        | Request::Quit {}
                ),
                "--bench-io 仅可操作 2 号夹具子板或全网停止"
            );
        }
        if !self.simulated
            && !matches!(
                op,
                Request::Discover {} | Request::Read { .. } | Request::Quit {}
            )
        {
            ensure!(self.uid.is_some(), "真机写操作需要 --uid");
            ensure!(
                self.fixture || !matches!(op, Request::Gpio { .. } | Request::Guides { .. }),
                "真机 I/O 需要 --bench-io"
            );
        }
        let cmd = match op {
            Request::Quit {} => {
                return Ok((
                    json!({"fixture_stop_ack": self.bench.finish_fixture()?}),
                    true,
                ));
            }
            // An explicit global STOP is terminal even if only some nodes ACK.
            Request::Stop {} => {
                return Ok((
                    execute(&mut self.bench, Cmd::Stop { addr: None }, None)?,
                    true,
                ));
            }
            Request::Discover {} => Cmd::Discover,
            Request::Read { addr } => Cmd::Read { addr },
            Request::Identify { addr, ms } => Cmd::Identify { addr, ms },
            Request::Integration { addr, ms } => Cmd::Integration { addr, ms },
            Request::Guides { addr, mask } => Cmd::Guides {
                addr,
                hex_mask: parse_guides(&mask).map_err(anyhow::Error::msg)?,
            },
            Request::Gpio {
                addr,
                pin,
                mode,
                allow_drive,
            } => {
                ensure!(
                    mode != Gpio::PullLow || allow_drive,
                    "拉低须明确提供 allow_drive=true"
                );
                Cmd::Gpio {
                    addr,
                    pin: Pin::try_from(pin)?,
                    mode,
                    allow_drive,
                }
            }
        };
        if self.fixture && self.run.is_none() && !matches!(cmd, Cmd::Discover) {
            let mut run = Run::start(&mut self.bench);
            enable_fixture(&mut self.bench, self.uid.context("需要 --uid")?)?;
            run.poll = Instant::now() + Duration::from_millis(400);
            self.run = Some(run);
        }
        let value = execute(&mut self.bench, cmd, self.uid)?;
        self.check_run()?;
        Ok((value, false))
    }

    fn check_run(&self) -> Result<()> {
        if let Some(run) = &self.run {
            ensure!(Instant::now() < run.end, "夹具 RUN 已超时");
            ensure!(
                self.bench.run_signal() == RunSignal::Requested,
                "夹具 RUN 已撤回"
            );
        }
        Ok(())
    }

    fn wait(&mut self, lines: &Receiver<Line>) -> Result<Vec<u8>> {
        let Some(run) = &mut self.run else {
            return Ok(lines
                .recv_timeout(self.idle)
                .context("会话输入或输出超时或已断开")??);
        };
        let deadline = Instant::now() + self.idle;
        run.alarm.send(deadline).context("夹具 RUN 已超时")?;
        loop {
            let until = deadline.min(run.end);
            ensure!(Instant::now() < until, "夹具 RUN 或会话输入输出超时");
            if Instant::now() >= run.poll {
                // The same read-only polling cadence as the desktop actor.
                // Neither the host timeout nor the 300 ms lease is refreshed.
                let target = select(&self.bench, run.next_addr, None)?;
                let sample = self.bench.telemetry(target)?;
                ensure!(
                    self.bench.run_signal() == RunSignal::Requested
                        && (run.next_addr == 1 || sample.permits_control()),
                    "夹具状态失效"
                );
                run.next_addr = if run.next_addr == 2 { 1 } else { 2 };
                run.poll = Instant::now() + Duration::from_millis(400);
                continue;
            }
            match lines.recv_timeout(
                until
                    .min(run.poll)
                    .saturating_duration_since(Instant::now()),
            ) {
                Ok(line) => {
                    ensure!(Instant::now() < until, "夹具 RUN 或会话输入输出超时");
                    run.alarm.send(run.end).context("夹具 RUN 已超时")?;
                    return Ok(line?);
                }
                Err(RecvTimeoutError::Disconnected) => bail!("会话管道已断开"),
                Err(RecvTimeoutError::Timeout) => continue,
            }
        }
    }

    fn serve(&mut self) -> Result<()> {
        let (input, lines) = mpsc::sync_channel(1);
        let (output, replies) = mpsc::sync_channel(1);
        thread::spawn(move || {
            let end = pipe(&input, replies).map(|()| Vec::new());
            let _ = input.send(end);
        });
        for n in 1u64.. {
            let line = self.wait(&lines)?;
            if line.is_empty() {
                self.bench.finish_fixture()?;
                return Ok(());
            }
            let result = self.request(&line);
            if result.is_err() {
                self.bench.withdraw_fixture()?;
            }
            let mut response = json!({"line":n,"simulated":self.simulated,"run_signal":self.bench.run_signal(),"ok":result.is_ok()});
            let (last, status) = match result {
                Ok((value, last)) => {
                    response["result"] = value;
                    (last, Ok(()))
                }
                Err(e) => {
                    response["error"] = json!(format!("{e:#}"));
                    (true, Err(e))
                }
            };
            output
                .try_send((response.to_string(), last))
                .context("会话输出已断开")?;
            if last {
                // Wait for the last flush with RUN already withdrawn.
                lines
                    .recv_timeout(self.idle)
                    .context("未确认会话输出完成")??;
                return status;
            }
        }
        unreachable!()
    }
}

pub fn run(cli: Cli, options: Options) -> Result<()> {
    let channel = cli.channel();
    let uid = cli.uid.map(Uid::try_from).transpose()?;
    let mut bench = channel.connect(cli.public_key.as_deref())?.bench;
    let graph = bench.discover()?;
    if let Some(uid) = uid {
        graph.by_uid(uid).context("指定 UID 不在本次枚举中")?;
    }
    let mut session = Session {
        bench,
        uid,
        simulated: channel.simulated(),
        fixture: cli.bench_io,
        idle: Duration::from_millis(options.idle_ms),
        run: None,
    };
    let result = session.serve();
    session.bench.withdraw_fixture()?;
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    use g1_host::Transport;
    use g1_links::Loopback;

    // Model an already active CDC line that stops returning GET responses.
    // The host and its interruptible per-frame timeout remain unchanged.
    struct Stalled(Loopback, Arc<AtomicBool>);

    impl Transport for Stalled {
        fn run_signal(&self) -> RunSignal {
            if self.1.load(Ordering::Acquire) {
                RunSignal::Requested
            } else {
                RunSignal::Withdrawn
            }
        }
        fn set_run(&mut self, requested: bool) -> io::Result<()> {
            assert!(!requested, "must never auto-authorize");
            self.1.store(false, Ordering::Release);
            Ok(())
        }
        fn send(&mut self, bytes: &[u8], timeout: Duration) -> io::Result<()> {
            self.0.send(bytes, timeout)
        }
        fn receive(&mut self, bytes: &mut [u8], timeout: Duration) -> io::Result<usize> {
            if self.run_signal() == RunSignal::Requested {
                thread::sleep(timeout);
                return Err(io::ErrorKind::TimedOut.into());
            }
            self.0.receive(bytes, timeout)
        }
    }

    #[test]
    fn missed_input_deadline_interrupts_a_stalled_poll_and_withdraws_dtr() {
        let active = Arc::new(AtomicBool::new(false));
        let port = Stalled(Loopback::new([0; 32]), active.clone());
        let mut bench = Host::with_timeout(Box::new(port), Duration::from_secs(5));
        bench.discover().unwrap();
        active.store(true, Ordering::Release);
        let run = Run::start(&mut bench);
        let mut session = Session {
            bench,
            simulated: false,
            uid: None,
            fixture: true,
            run: Some(run),
            idle: Duration::from_millis(120),
        };
        let (_input, lines) = mpsc::sync_channel(1);
        let start = Instant::now();
        assert!(session.wait(&lines).is_err());
        assert!(!active.load(Ordering::Acquire));
        assert!(start.elapsed() < Duration::from_secs(2));
    }
}
