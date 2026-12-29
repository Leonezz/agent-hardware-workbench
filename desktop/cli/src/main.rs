//! JSON client for agents and bench scripts. Offline signing never opens a
//! port. Without --serial, each process starts a fresh simulator.
#![forbid(unsafe_code)]
mod offline;
mod session;

use anyhow::{Context, Result, bail, ensure};
use clap::{Args, Parser, Subcommand, ValueEnum};
use g1_domain::{
    Action, Address, Drive, Guides, IdentifyMs, IntegrationMs, Mode, Pin, Target, Uid,
    placement::{DevKitC, HeaderPin, Rows, UsbEnd},
};
use g1_host::{
    ota::{BootIntent, Observed, Pending},
    release::{TrustAnchor, VerifiedRelease},
};
use g1_links::{BootWatch, Channel, Connection, Host, UsbSerial};
use serde_json::{Value, json};
use std::{
    io::{self, Write},
    path::{Path, PathBuf},
    process::ExitCode,
};

#[derive(Parser)]
#[command(
    version,
    about = "G1 硬件工作台 · JSON 控制接口，未指定 --serial 时使用全新离线模拟"
)]
struct Cli {
    /// 精确的 USB 串口路径，如 /dev/cu.usbmodemG1。不会自动选择设备。
    #[arg(long, global = true)]
    serial: Option<PathBuf>,
    /// 串口波特率，8N1
    #[arg(long, global = true, default_value_t = 1_000_000)]
    baud: u32,
    /// 独立可信的 Ed25519 公钥文件（原始 32 字节或 64 位 hex）
    #[arg(long, global = true)]
    public_key: Option<PathBuf>,
    /// 限定预期底板 UID（32 位 hex）。真机驱动、维护和 OTA 修改必须给出。
    #[arg(long, global = true)]
    uid: Option<String>,
    /// 仅供独立供电双板夹具使用。核验两板和槽卡后请求 RUN，命令或会话退出前撤回，输出与指引灯随之释放。
    #[arg(long, global = true, requires_all=["serial","uid"])]
    bench_io: bool,
    #[command(subcommand)]
    command: Cmd,
}
#[derive(Subcommand)]
enum Cmd {
    /// 离线核对 Core U7 的 STUSB4500 配置。输入均为 0xC0…0xE7 的 40 字节 NVM 原始数据，不写芯片
    PdProfile {
        /// 同一颗 U7 配置前的原始备份，列出要变更的字节
        #[arg(long)]
        before: Option<PathBuf>,
        /// 按工具配置后重新读取的原始备份，严格比对全部 40 字节
        #[arg(long, requires = "before")]
        readback: Option<PathBuf>,
    },
    /// 规划 IO-8 上 38 针 ESP32-DevKitC V4 的插位与指引灯，只计算，不打开设备
    Layout {
        /// 最左端列，范围 1…12
        #[arg(long, default_value_t = 6)]
        first: u8,
        /// 跨中槽的孔排
        #[arg(long, default_value = "bj", value_parser = parse_rows)]
        rows: Rows,
        /// 从正上方看开发板 USB 口朝向
        #[arg(long, default_value = "right", value_parser = parse_usb)]
        usb: UsbEnd,
        /// 仅选择一个排针位置（如 J3.14），默认同时指示 38 个插位
        #[arg(long)]
        pin: Option<HeaderPin>,
    },
    /// 本地打包与签名。不会打开串口或覆盖现存文件。
    Pack {
        #[arg(long)]
        input: PathBuf,
        /// 私有签名 seed 文件，32 字节或 64 位 hex。勿将私钥作为命令行参数。
        #[arg(long)]
        key: PathBuf,
        #[arg(long)]
        version: u32,
        #[arg(long)]
        output: PathBuf,
    },
    /// 只校验 G1UP 文件，需要 --public-key
    Verify { file: PathBuf },
    /// 列出可见串口路径，不打开设备
    Ports,
    /// 枚举、校验网络、列出模块属性
    Discover,
    /// 保留同一个网络，按行收发 JSON。用 session --help 查看完整示例
    #[command(after_help = session::HELP)]
    Session(session::Options),
    /// 读取状态、故障位、供电和功能端点
    Read { addr: u16 },
    /// 让指定模块短暂闪灯
    Identify {
        addr: u16,
        #[arg(long, default_value_t = 1200)]
        ms: u16,
    },
    /// 设定光照积分时间（10 到 100 ms，步进 10）
    Integration { addr: u16, ms: u16 },
    /// 开漏模式默认释放，拉低须显式许可。固件负责 300 ms 租约。
    Gpio {
        addr: u16,
        #[arg(value_parser=parse_pin)]
        pin: Pin,
        #[arg(value_enum)]
        mode: Gpio,
        #[arg(long)]
        allow_drive: bool,
    },
    /// 设定 60 位十六进制灯带掩码。0 关灯，最低位为后排左一
    Guides {
        addr: u16,
        #[arg(value_parser=parse_guides)]
        hex_mask: Guides,
    },
    /// 停止指定节点的驱动，省略地址则从叶到根尝试停止所有模块
    Stop { addr: Option<u16> },
    /// 仅维护。向已核对 UID 的 1 号主控申请清除可恢复故障，不恢复供电或输出。
    ClearFault {
        /// 必须为 1。子板和物理 STOP 锁存须现场断电复位。
        addr: u16,
        /// 明确确认已核查现场、移除故障源并停止所有输出。只发一次，随后读回。
        #[arg(long)]
        maintenance: bool,
    },
    /// 默认只查询。给出 --image 或 --demo 才会传输、试运行
    Ota(OtaArgs),
}
#[derive(ValueEnum, serde::Deserialize, Clone, Copy, PartialEq, Eq)]
#[serde(rename_all = "kebab-case")]
enum Gpio {
    Hiz,
    Input,
    Release,
    PullLow,
}

fn parse_rows(arg: &str) -> Result<Rows, &'static str> {
    match arg {
        "ai" => Ok(Rows::AI),
        "bj" => Ok(Rows::BJ),
        _ => Err("孔排只接受 ai 或 bj"),
    }
}
fn parse_usb(arg: &str) -> Result<UsbEnd, &'static str> {
    match arg {
        "left" => Ok(UsbEnd::Left),
        "right" => Ok(UsbEnd::Right),
        _ => Err("USB 朝向只接受 left 或 right"),
    }
}

fn parse_pin(arg: &str) -> Result<Pin, String> {
    let n = arg.parse::<u8>().map_err(|e| e.to_string())?;
    Pin::try_from(n).map_err(|e| e.to_string())
}
fn parse_guides(arg: &str) -> Result<Guides, String> {
    let digits = arg
        .strip_prefix("0x")
        .or_else(|| arg.strip_prefix("0X"))
        .unwrap_or(arg);
    if !digits.bytes().all(|c| c.is_ascii_hexdigit()) {
        return Err("请使用十六进制灯带掩码".into());
    }
    let bits = u64::from_str_radix(digits, 16).map_err(|e| e.to_string())?;
    Guides::try_from(bits).map_err(|e| e.to_string())
}

#[derive(Args)]
struct OtaArgs {
    addr: u16,
    /// 经过签名的 G1UP 文件，恢复传输时须与候选完全一致
    #[arg(long, conflicts_with = "demo")]
    image: Option<PathBuf>,
    /// 当前进程临时签名的测试映像，只能在未指定公钥的模拟链路中使用
    #[arg(long)]
    demo: bool,
    /// 中止尚未启用的候选，保留稳定版本
    #[arg(long,conflicts_with_all=["image","demo","stage_only","confirm","rollback"])]
    abort: bool,
    /// 仅写入和封存，等待下一次指令再启动
    #[arg(long,conflicts_with_all=["confirm","rollback"])]
    stage_only: bool,
    /// 在签名、UID、启动实例、版本和健康检查成功后确认升级
    #[arg(long, conflicts_with = "rollback")]
    confirm: bool,
    /// 真机只回滚正试运行的同一签名包。离线可配合 --image 或 --demo 验证从传输到回滚的完整流程。
    #[arg(long)]
    rollback: bool,
}

fn select(bench: &Host, addr: u16, uid: Option<Uid>) -> Result<Target> {
    let t = bench
        .topology()?
        .node(Address::try_from(addr)?)
        .context("节点不在本次枚举中")?
        .target;
    ensure!(
        uid.is_none_or(|expected| expected == t.uid),
        "目标 UID 与指定短地址不匹配"
    );
    Ok(t)
}
fn update(c: &mut Connection, t: Target, opts: OtaArgs) -> Result<Value> {
    if opts.abort {
        return Ok(json!({"phase":"aborted","device":c.bench.abort_update(t)?}));
    }
    if !opts.demo && opts.image.is_none() {
        ensure!(
            !opts.confirm && !opts.rollback && !opts.stage_only,
            "恢复、确认或回滚需要同一签名包"
        );
        return Ok(json!(c.bench.ota_status(t)?));
    }
    // A fresh simulator has no state from the previous invocation. Only it
    // may start a new transfer in order to demonstrate a rollback.
    if opts.rollback && !c.simulated() {
        ensure!(
            c.bench.ota_status(t)?.phase == g1_host::ota::DevicePhase::Trial,
            "仅允许回滚已经进入试运行的候选包"
        );
    }
    let release = if let Some(path) = opts.image {
        c.packages.file(path)?
    } else {
        c.packages.demo(
            c.bench
                .profile(t)?
                .firmware
                .checked_add(1)
                .context("版本号已用尽")?,
        )?
    };
    let summary = offline::summary(&release);
    let mut chunks = 0;
    let mut acknowledgements = Vec::new();
    let pending = c.bench.begin_update(t, release)?;
    let pending = if let Pending::Receiving(mut stage) = pending {
        while !stage.all_acked() {
            c.bench.transmit_next(&mut stage)?;
            chunks += 1;
        }
        Pending::Ready(c.bench.seal_update(stage)?)
    } else {
        pending
    };
    let trial = match pending {
        Pending::Ready(stage) => {
            if opts.stage_only {
                return Ok(
                    json!({"phase":"ready","chunks":chunks,"package":summary,"device":c.bench.ota_status(t)?}),
                );
            }
            let wait = c.bench.boot_trial(stage)?;
            acknowledgements.push(wait.acknowledged);
            match BootWatch::reboot(c, wait).wait(c)? {
                Observed::Trial(stage) => stage,
                Observed::RolledBack(_) => bail!("候选未成功进入试运行，设备已回滚"),
            }
        }
        Pending::Trial(trial) => {
            ensure!(!opts.stage_only, "此候选已经进入试运行");
            trial
        }
        Pending::Receiving(_) => unreachable!(),
    };
    let mut target = trial.target();
    let (phase, device) = if opts.confirm {
        ("confirmed", c.bench.confirm_update(trial)?)
    } else if opts.rollback {
        let wait = c.bench.rollback(trial)?;
        ensure!(wait.intent == BootIntent::Rollback, "回滚请求未发出");
        acknowledgements.push(wait.acknowledged);
        match BootWatch::reboot(c, wait).wait(c)? {
            Observed::RolledBack(stable) => {
                target = stable;
                ("rolled_back", c.bench.ota_status(stable)?)
            }
            Observed::Trial(_) => bail!("未回滚至稳定版本"),
        }
    } else {
        ("trial_requires_confirmation", c.bench.ota_status(target)?)
    };
    Ok(
        json!({"phase":phase,"target":target,"package":summary,"device":device,"chunks":chunks,"reboot_ack":acknowledgements}),
    )
}

fn offline_only(serial: Option<&Path>) -> Result<()> {
    ensure!(serial.is_none(), "离线命令不接受 --serial");
    Ok(())
}

impl Cli {
    fn channel(&self) -> Channel {
        match &self.serial {
            Some(path) => Channel::Serial {
                path: path.clone(),
                baud: self.baud,
            },
            None => Channel::Simulation,
        }
    }
}

fn enable_fixture(bench: &mut Host, uid: Uid) -> Result<()> {
    let target = select(bench, 2, Some(uid))?;
    let offer = bench
        .fixture_offer()
        .context("缺少可用的双板夹具或明确的 RUN 许可条件")?;
    ensure!(offer.peer() == target, "夹具实例已变化");
    bench.enable_fixture(offer)?;
    Ok(())
}

fn run(cli: Cli) -> Result<Value> {
    if let Cmd::ClearFault { addr, maintenance } = &cli.command {
        ensure!(
            *addr == Address::ROOT.get()
                && *maintenance
                && cli.serial.is_some()
                && cli.uid.is_some()
                && !cli.bench_io,
            "仅支持 --serial 路径 --uid 根板完整UID clear-fault 1 --maintenance，禁止同时申请 RUN"
        );
    }
    if cli.bench_io {
        ensure!(
            cli.serial.is_some()
                && cli.uid.is_some()
                && matches!(
                    &cli.command,
                    Cmd::Read { addr: 2 } | Cmd::Gpio { addr: 2, .. } | Cmd::Guides { addr: 2, .. }
                ),
            "--bench-io 仅供指定 --serial 与 --uid 的 read 2、gpio 2 或 guides 2 使用"
        );
    }
    if let Cmd::Gpio {
        mode: Gpio::PullLow,
        allow_drive: false,
        ..
    } = &cli.command
    {
        bail!("拉低须显式提供 --allow-drive");
    }
    if cli.serial.is_some() {
        ensure!(
            !matches!(cli.command, Cmd::Ota(OtaArgs { demo: true, .. })),
            "示例固件仅适用于离线模拟"
        );
        ensure!(
            cli.bench_io || !matches!(cli.command, Cmd::Gpio { .. } | Cmd::Guides { .. }),
            "真机 I/O 仅支持已确认独立供电的双板夹具，需明确提供 --bench-io"
        );
    }
    match cli.command {
        Cmd::PdProfile { before, readback } => {
            offline_only(cli.serial.as_deref())?;
            return offline::pd_profile(before.as_deref(), readback.as_deref());
        }
        Cmd::Layout {
            first,
            rows,
            usb,
            pin,
        } => {
            offline_only(cli.serial.as_deref())?;
            return Ok(offline::layout(DevKitC::new(first, rows, usb)?, pin));
        }
        Cmd::Pack {
            input,
            key,
            version,
            output,
        } => {
            offline_only(cli.serial.as_deref())?;
            return offline::pack(&input, &key, version, &output);
        }
        Cmd::Verify { file } => {
            offline_only(cli.serial.as_deref())?;
            let key = TrustAnchor::from_file(
                cli.public_key
                    .context("请使用 --public-key 指定发布公钥文件")?,
            )?;
            return Ok(offline::summary(&VerifiedRelease::load(file, key)?));
        }
        Cmd::Ports => return Ok(json!({"ports":UsbSerial::ports()?})),
        _ => {}
    }
    let channel = cli.channel();
    let uid = cli.uid.map(Uid::try_from).transpose()?;
    let modifies = match &cli.command {
        Cmd::Gpio { .. }
        | Cmd::Integration { .. }
        | Cmd::Guides { .. }
        | Cmd::ClearFault { .. } => true,
        Cmd::Ota(a) => a.image.is_some() || a.demo || a.abort,
        _ => false,
    };
    ensure!(
        channel.simulated() || !modifies || uid.is_some(),
        "真机写操作需要 --uid 绑定物理设备，请先 discover"
    );
    let mut c = channel.connect(cli.public_key.as_deref())?;
    c.bench.discover()?;
    if cli.bench_io {
        enable_fixture(&mut c.bench, uid.context("需要 --uid")?)?;
    }
    let result = match cli.command {
        Cmd::Ota(opts) => {
            let t = select(&c.bench, opts.addr, uid)?;
            update(&mut c, t, opts)?
        }
        command => execute(&mut c.bench, command, uid)?,
    };
    let stop_ack = c.bench.finish_fixture()?;
    Ok(
        json!({"source":channel.label(),"simulated":channel.simulated(),"result":result,"traffic":c.bench.stats(),
            "bench_io_requested":cli.bench_io,"fixture_stop_ack":stop_ack,"run_signal_at_exit":c.bench.run_signal()}),
    )
}

fn execute(bench: &mut Host, command: Cmd, uid: Option<Uid>) -> Result<Value> {
    Ok(match command {
        Cmd::Discover => {
            let topology = bench.topology()?;
            let profiles = topology
                .nodes()
                .map(|n| bench.profile(n.target))
                .collect::<g1_host::Result<Vec<_>>>()?;
            json!({"topology":topology,"profiles":profiles,"fixture_offer":bench.fixture_offer()})
        }
        Cmd::Read { addr } => {
            let t = select(bench, addr, uid)?;
            json!({"target":t,"telemetry":bench.telemetry(t)?})
        }
        Cmd::ClearFault { addr, .. } => {
            let root = select(bench, addr, uid)?;
            json!(bench.clear_root_fault(root)?)
        }
        Cmd::Identify { addr, ms } => {
            let t = select(bench, addr, uid)?;
            json!({"target":t,"applied":bench.execute(t,Action::Identify(IdentifyMs::try_from(ms)?))?})
        }
        Cmd::Integration { addr, ms } => {
            let t = select(bench, addr, uid)?;
            let applied = bench.execute(t, Action::SetIntegration(IntegrationMs::try_from(ms)?))?;
            json!({"target":t,"applied":applied,"exposure_ms":bench.telemetry(t)?.exposure_ms})
        }
        Cmd::Guides { addr, hex_mask } => {
            let t = select(bench, addr, uid)?;
            let applied = bench.execute(t, Action::SetGuides(hex_mask))?;
            json!({"target":t,"applied":applied,"guides":bench.telemetry(t)?.guides})
        }
        Cmd::Gpio {
            addr, pin: p, mode, ..
        } => {
            let t = select(bench, addr, uid)?;
            let pin = p.get();
            let pin_mode = match mode {
                Gpio::Hiz => Mode::HighImpedance,
                Gpio::Input => Mode::Input,
                Gpio::Release | Gpio::PullLow => Mode::OpenDrain,
            };
            let applied = bench.execute(t, Action::SetMode(p, pin_mode))?;
            if mode == Gpio::PullLow {
                bench.execute(t, Action::SetDrive(p, Drive::PullLow))?;
            }
            json!({"target":t,"pin":pin,"mode_ack":applied,"observed":bench.telemetry(t)?.pins[pin as usize]})
        }
        Cmd::Stop { addr: Some(addr) } => {
            let t = select(bench, addr, uid)?;
            json!({"target":t,"applied":bench.execute(t,Action::Stop)?})
        }
        Cmd::Stop { addr: None } => {
            ensure!(uid.is_none(), "指定 --uid 时还需指定 stop 的节点地址");
            let results = bench.stop_all()?;
            let missed: Vec<_> = results
                .iter()
                .filter_map(|(t, r)| r.as_ref().err().map(|e| format!("{} {e}", t.addr)))
                .collect();
            ensure!(
                missed.is_empty(),
                "下列节点未确认停止：{}",
                missed.join(" / ")
            );
            json!({"acknowledged":results.into_iter().map(|(t,_)|t).collect::<Vec<_>>()})
        }
        _ => unreachable!(),
    })
}

fn main() -> ExitCode {
    let cli = Cli::parse();
    let result = match cli.command {
        Cmd::Session(options) => session::run(cli, options).map(|()| None),
        _ => run(cli).map(Some),
    };
    match result {
        Ok(None) => ExitCode::SUCCESS,
        Ok(Some(value)) => match writeln!(io::stdout().lock(), "{value}") {
            Ok(()) => ExitCode::SUCCESS,
            // A downstream consumer (e.g. head -c) may already have enough bytes.
            Err(e) if e.kind() == io::ErrorKind::BrokenPipe => ExitCode::SUCCESS,
            Err(e) => {
                let _ = writeln!(io::stderr().lock(), "{}", json!({"error":e.to_string()}));
                ExitCode::FAILURE
            }
        },
        Err(err) => {
            let _ = writeln!(
                io::stderr().lock(),
                "{}",
                json!({"error":format!("{err:#}")})
            );
            ExitCode::FAILURE
        }
    }
}
