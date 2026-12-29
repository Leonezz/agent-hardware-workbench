use crate::{
    Config, Envelope, LinkState, Module, Phase, Request, Snapshot, Stop, Tone,
    update::{Advance, Job},
};
use g1_domain::{Action, Card, Drive, Mode, Target};
use g1_host::{Error, Result, RunSignal, release::hex};
use g1_links::Connection;
use std::{
    sync::{
        Arc,
        atomic::Ordering,
        mpsc::{Receiver, RecvTimeoutError},
    },
    time::{Duration, Instant},
};

struct Actor {
    config: Config,
    view: Snapshot,
    origin: Instant,
    stop: Arc<Stop>,
    job: Option<Job>,
    next_poll: Instant,
    poll_turn: usize,
}
type Output = async_channel::Sender<Arc<Snapshot>>;

pub(crate) fn run(config: Config, rx: Receiver<Envelope>, tx: Output, stop: Arc<Stop>) {
    let mut actor = Actor::new(config, stop);
    let mut link = None;
    actor.refresh(&mut link);
    actor.publish(&mut link, &tx);
    let mut last_publish = Instant::now();
    while !tx.is_closed() && !actor.stop.closing.load(Ordering::Acquire) {
        let due = actor.job.as_ref().and_then(Job::next);
        let wake = if actor.busy() {
            due.unwrap_or_else(|| Instant::now() + Duration::from_secs(1))
        } else {
            actor.next_poll
        };
        let request = match rx.recv_timeout(wake.saturating_duration_since(Instant::now())) {
            Ok(envelope) => Some(envelope),
            Err(RecvTimeoutError::Timeout) => None,
            Err(RecvTimeoutError::Disconnected) => break,
        };
        if actor.stop.closing.load(Ordering::Acquire) {
            break;
        }
        actor.clock();
        let mut publish = true;
        if actor.stop.pending.swap(false, Ordering::AcqRel) {
            actor.stop_all(link.as_mut());
        } else if let Some(envelope) = request {
            if envelope.epoch != actor.stop.epoch.load(Ordering::Acquire) {
                continue;
            }
            let Some(request) = envelope.request else {
                continue;
            };
            if let Request::Switch(config) = request {
                if actor.busy()
                    || actor.view.run_signal == RunSignal::Requested
                    || (actor.view.online()
                        && actor.view.modules.values().any(|m| {
                            m.values
                                .state
                                .is_some_and(|s| s.value == g1_domain::BoardState::Driving)
                        }))
                {
                    actor.view.log(
                        Tone::Caution,
                        None,
                        "LOCK",
                        "请先结束升级或停止输出，再切换连接",
                    );
                } else {
                    // Drop the old stream and any staged but unstarted release.
                    // Invalidate all queued actions before opening the new link.
                    actor.stop.epoch.fetch_add(1, Ordering::AcqRel);
                    link = None;
                    actor.job = None;
                    actor.view = Snapshot::opening(config.channel.clone());
                    actor.config = config;
                    actor.origin = Instant::now();
                    actor.publish(&mut link, &tx);
                    actor.refresh(&mut link);
                }
            } else if matches!(request, Request::Refresh) {
                actor.refresh(&mut link);
            } else if let Some(c) = &mut link {
                if let Err(e) = actor.request(c, request) {
                    actor.report(c, e);
                }
            } else {
                actor
                    .view
                    .log(Tone::Error, None, "LINK", "尚未连接，请重新枚举");
            }
        } else if let Some(c) = &mut link {
            if due.is_some_and(|d| d <= Instant::now()) {
                match actor.advance(c) {
                    Ok(Advance::Idle) => publish = false,
                    Ok(Advance::Progress) => {
                        publish = last_publish.elapsed() >= Duration::from_millis(50)
                    }
                    Ok(_) => {}
                    Err(e) => actor.report(c, e),
                }
            } else {
                actor.poll(c);
            }
        } else {
            actor.next_poll = Instant::now() + Duration::from_secs(1);
            publish = false;
        }
        if publish {
            actor.publish(&mut link, &tx);
            last_publish = Instant::now();
        }
    }
    if let Some(c) = &mut link
        && let Err(e) = c.bench.finish_fixture()
    {
        eprintln!("{e}");
    }
}
impl Actor {
    fn new(config: Config, stop: Arc<Stop>) -> Self {
        let now = Instant::now();
        Self {
            view: Snapshot::opening(config.channel.clone()),
            config,
            origin: now,
            stop,
            job: None,
            next_poll: now,
            poll_turn: 0,
        }
    }
    fn clock(&mut self) {
        self.view.elapsed_ms = self.origin.elapsed().as_millis() as u64;
    }
    fn busy(&self) -> bool {
        self.job
            .as_ref()
            .is_some_and(|job| !job.phase().terminal() && job.phase() != Phase::Verified)
    }
    fn publish(&mut self, link: &mut Option<Connection>, tx: &Output) {
        self.clock();
        self.view.request_epoch = self.stop.epoch.load(Ordering::Acquire);
        self.view.key_file = self.config.public_key.clone();
        self.view.update = self.job.as_ref().map(Job::view);
        if let Some(c) = link {
            self.view.traffic = c.bench.stats();
            self.view.run_signal = c.bench.run_signal();
            self.view.fixture = c.bench.fixture_offer().filter(|_| self.view.online());
            for event in c.bench.events() {
                self.view.log(
                    if event.lost != 0 {
                        Tone::Caution
                    } else {
                        Tone::Normal
                    },
                    Some(event.source),
                    "EVENT",
                    format!(
                        "端点 {} · 事件 {} × {} · 丢失 {} · {} µs",
                        event.endpoint, event.event, event.count, event.lost, event.tick_us
                    ),
                );
            }
        }
        let _ = tx.force_send(Arc::new(self.view.clone()));
    }
    fn report(&mut self, c: &mut Connection, e: Error) {
        if matches!(e, Error::Cancelled) {
            if c.bench.topology().is_err() && !matches!(self.view.state, LinkState::Rebooting) {
                self.view.state = LinkState::Disconnected("停止打断了枚举，请重新连接".into());
            }
            return;
        }
        let msg = e.to_string();
        self.view
            .log(Tone::Error, self.view.selected, "ERROR", &msg);
        if c.bench.topology().is_err()
            || matches!(e, Error::Stale | Error::Io(_) | Error::Timeout)
            || (self.view.run_signal == RunSignal::Requested
                && (c.bench.run_signal() != RunSignal::Requested
                    || matches!(e, Error::Malformed(_) | Error::Inhibited | Error::Wire(_))))
        {
            if let Err(err) = c.bench.withdraw_fixture() {
                self.view.log(Tone::Error, None, "RUN", err.to_string());
            }
            self.view.state = LinkState::Disconnected(msg);
            if let Some(job) = &mut self.job
                && !job.phase().terminal()
            {
                let was_trial = job.phase() == Phase::Trial;
                job.observe_lost_trial(c, Some(&e));
                if job.phase() == Phase::Rebooting {
                    self.view.state = LinkState::Rebooting;
                    if was_trial {
                        self.log_phase();
                    }
                } else {
                    job.fail(&e);
                }
            }
        }
    }
    fn refresh(&mut self, link: &mut Option<Connection>) {
        if self.busy() {
            self.view.log(
                Tone::Caution,
                None,
                "LOCK",
                "请先结束当前升级，避免更换目标",
            );
            return;
        }
        self.next_poll = Instant::now() + Duration::from_millis(600);
        if link.is_none() {
            match self
                .config
                .channel
                .connect(self.config.public_key.as_deref())
            {
                Err(e) => {
                    self.view.log(Tone::Error, None, "LINK", e.to_string());
                    self.view.state = LinkState::Disconnected(e.to_string());
                    return;
                }
                Ok(mut c) => {
                    c.bench.set_interrupt(self.stop.pending.clone());
                    c.bench.set_closing(self.stop.closing.clone());
                    self.view.demo_enabled = c.packages.demo_enabled();
                    self.view.public_key = c.packages.anchor().map(|key| hex(&key.bytes()));
                    self.view.log(
                        Tone::Normal,
                        None,
                        "LINK",
                        format!("{} · NB v1", self.config.channel.label()),
                    );
                    *link = Some(c);
                }
            }
        } else if matches!(self.view.state, LinkState::Disconnected(_))
            && let Some(c) = link
            && let Err(e) = self.config.channel.reconnect(&mut c.bench)
        {
            self.report(c, e);
            return;
        }
        let c = link.as_mut().expect("connected above");
        if c.bench.run_signal() == RunSignal::Requested {
            self.stop.epoch.fetch_add(1, Ordering::AcqRel);
            match c.bench.finish_fixture() {
                Ok(Some(t)) => {
                    self.view
                        .log(Tone::Good, Some(t), "RUN", "子板已确认停止，已撤回台架 RUN")
                }
                Ok(None) => {}
                Err(e) => {
                    self.report(c, e);
                    return;
                }
            }
        }
        let result = c
            .bench
            .discover()
            .map(|_| ())
            .and_then(|()| self.populate(c, true));
        if let Err(e) = result {
            self.view.state = LinkState::Disconnected(e.to_string());
            self.report(c, e);
        }
    }
    fn populate(&mut self, c: &mut Connection, announce: bool) -> Result<()> {
        let top = Arc::new(c.bench.topology()?.clone());
        let mut modules = std::collections::BTreeMap::new();
        for node in top.nodes() {
            let t = node.target;
            let profile = Arc::new(c.bench.profile(t)?.clone());
            let values = c.bench.telemetry(t)?;
            let device_update = if profile.ota && profile.compatible() {
                Some(c.bench.ota_status(t)?)
            } else {
                None
            };
            self.clock();
            modules.insert(
                t.addr,
                Module {
                    target: t,
                    profile,
                    values,
                    sampled_ms: self.view.elapsed_ms,
                    device_update,
                },
            );
        }
        let wanted = self.job.as_ref().map(Job::target).or(self.view.selected);
        self.view.selected = wanted
            .and_then(|t| top.by_uid(t.uid))
            .or_else(|| {
                modules
                    .values()
                    .find(|m| m.profile.card == Card::Light)
                    .map(|m| m.target)
            })
            .or_else(|| {
                modules
                    .values()
                    .find(|m| m.profile.fitted_card() == Card::Gpio)
                    .map(|m| m.target)
            })
            .or_else(|| modules.values().next().map(|m| m.target));
        if self
            .job
            .as_ref()
            .is_some_and(|job| !top.is_current(job.target()))
        {
            self.job = None;
        }
        if announce {
            for m in modules.values() {
                let count = m.profile.endpoints.iter().filter(|ep| ep.available).count();
                self.view.log(
                    if m.has_fault() {
                        Tone::Error
                    } else {
                        Tone::Normal
                    },
                    Some(m.target),
                    "DESCRIBE",
                    format!(
                        "{}  ·  {} 个可用端点  ·  固件 v{}",
                        m.label(),
                        count,
                        m.profile.firmware
                    ),
                );
            }
            let active = top.links().iter().filter(|l| l.active).count();
            self.view.log(
                Tone::Good,
                None,
                "DISCOVER",
                format!(
                    "已发现 {} 个模块，{} 条工作链路，{} 条备用链路",
                    modules.len(),
                    active,
                    top.links().len() - active
                ),
            );
        }
        self.view.topology = Some(top);
        self.view.modules = modules;
        self.view.state = LinkState::Online;
        self.next_poll = Instant::now() + Duration::from_millis(400);
        Ok(())
    }
    fn sample(&mut self, c: &mut Connection, t: Target, ota: bool) -> Result<()> {
        let m = self
            .view
            .modules
            .get_mut(&t.addr)
            .filter(|m| m.target == t)
            .ok_or(Error::Stale)?;
        let old = m.values.faults.map(|v| v.value);
        let had_driver = m
            .values
            .state
            .is_some_and(|r| r.value == g1_domain::BoardState::Driving);
        let was_active = c.bench.run_signal() == RunSignal::Requested;
        m.values = c.bench.telemetry(t)?;
        if was_active && c.bench.run_signal() != RunSignal::Requested {
            return Err(Error::Fixture("已撤回台架 RUN，请核对故障并重新枚举"));
        }
        if ota && m.profile.ota && m.profile.compatible() {
            m.device_update = Some(c.bench.ota_status(t)?);
        }
        m.sampled_ms = self.origin.elapsed().as_millis() as u64;
        let new = m.values.faults.map(|v| v.value);
        if old != new {
            let bits = new.map_or_else(|| "未知".into(), |v| format!("0x{v:08X}"));
            self.view.log(
                if new == Some(0) {
                    Tone::Good
                } else {
                    Tone::Error
                },
                Some(t),
                "FAULT",
                format!("故障位变更 · {bits}"),
            );
        } else if had_driver
            && m.values
                .state
                .is_some_and(|r| r.value != g1_domain::BoardState::Driving)
        {
            self.view
                .log(Tone::Normal, Some(t), "GET", "读回已退出驱动态");
        }
        Ok(())
    }
    fn poll(&mut self, c: &mut Connection) {
        let now = Instant::now();
        self.next_poll = now + Duration::from_millis(400);
        if !self.view.online() || self.busy() {
            return;
        }
        let Some(selected) = self.view.selected else {
            return;
        };
        let turn = self.poll_turn;
        self.poll_turn = self.poll_turn.wrapping_add(1);
        let t = if turn.is_multiple_of(2) {
            selected
        } else {
            self.view
                .modules
                .values()
                .nth((turn / 2) % self.view.modules.len())
                .map_or(selected, |m| m.target)
        };
        if let Err(e) = self.sample(c, t, false) {
            self.report(c, e);
        }
    }
    fn stop_all(&mut self, link: Option<&mut Connection>) {
        if let Some(job) = &mut self.job {
            job.pause();
        }
        let Some(c) = link else {
            self.view
                .log(Tone::Error, None, "STOP", "尚未连接，未发送停止");
            return;
        };
        let had_fixture = c.bench.run_signal() == RunSignal::Requested
            || self.view.run_signal == RunSignal::Requested
            || self
                .view
                .modules
                .values()
                .any(|m| m.profile.bench_io && m.profile.card == Card::Gpio);
        let results = match c.bench.stop_all() {
            Ok(v) => v,
            Err(e) => {
                self.report(c, e);
                self.view
                    .log(Tone::Error, None, "STOP", "没有有效路由，停止未经确认");
                return;
            }
        };
        let total = results.len();
        let mut confirmed = 0;
        for (t, r) in &results {
            match r {
                Ok(_) => confirmed += 1,
                Err(e) => self.view.log(Tone::Error, Some(*t), "STOP", e.to_string()),
            }
        }
        self.view.log(
            if confirmed == total {
                Tone::Good
            } else {
                Tone::Error
            },
            None,
            "STOP",
            format!("{confirmed} / {total} 个模块确认停止 · 回执不代表已物理断电"),
        );
        if confirmed < total {
            self.view.state = LinkState::Disconnected("存在未确认停止的模块，需检查连接".into());
            return;
        }
        if had_fixture {
            self.view.log(
                Tone::Normal,
                None,
                "RUN",
                "已撤回台架 RUN，重新读取双板能力",
            );
            if let Err(e) = c
                .bench
                .discover()
                .map(|_| ())
                .and_then(|_| self.populate(c, false))
            {
                self.report(c, e);
            }
            return;
        }
        for (t, _) in results {
            if let Err(e) = self.sample(c, t, false) {
                self.report(c, e);
                break;
            }
        }
    }
    fn advance(&mut self, c: &mut Connection) -> Result<Advance> {
        let job = self.job.as_mut().expect("only active OTA has a deadline");
        let last = job.phase();
        let eval = job.advance(c);
        if let Err(ref e) = eval {
            if matches!(e, Error::Cancelled) && last == Phase::Writing {
                job.pause();
                if job.phase() == Phase::Paused {
                    return Ok(Advance::Transition);
                }
            }
            job.fail(e);
            if last == Phase::Rebooting {
                self.view.state = LinkState::Disconnected(e.to_string());
            }
        }
        let change = eval?;
        match change {
            Advance::Idle | Advance::Progress => {}
            Advance::Observing => {
                self.view.state = LinkState::Rebooting;
                self.log_phase();
            }
            Advance::Rediscover => {
                self.populate(c, false)?;
                self.log_phase();
            }
            Advance::Transition => {
                let t = job.target();
                self.log_phase();
                self.sample(c, t, true)?;
            }
        }
        Ok(change)
    }
    fn log_phase(&mut self) {
        let Some(job) = &self.job else { return };
        let info = job.view();
        let tone = match info.phase {
            Phase::Failed => Tone::Error,
            Phase::Confirmed | Phase::Ready | Phase::Verified => Tone::Good,
            Phase::Rebooting | Phase::Trial | Phase::Paused | Phase::RolledBack => Tone::Caution,
            _ => Tone::Normal,
        };
        self.view.log(
            tone,
            Some(info.target),
            "OTA",
            format!(
                "{} · v{} · {} / {} B",
                info.phase.label(),
                info.version,
                info.acknowledged,
                info.bytes
            ),
        );
    }
    fn request(&mut self, c: &mut Connection, request: Request) -> Result<()> {
        if !self.view.online() {
            return Err(Error::Stale);
        }
        if let Request::Select(t) = request {
            c.bench.profile(t)?;
            if self.busy() && self.view.selected != Some(t) {
                return Err(Error::Update("升级期间固定当前模块"));
            }
            if self.view.selected != Some(t) {
                self.job = None;
            }
            self.view.selected = Some(t);
            return self.sample(c, t, true);
        }
        if let Request::EnableFixture(offer) = request {
            if self.busy()
                || self.view.selected != Some(offer.peer())
                || self.view.fixture != Some(offer)
            {
                return Err(Error::Fixture("请重新选择双板夹具的 I/O 底板"));
            }
            self.stop.epoch.fetch_add(1, Ordering::AcqRel);
            self.job = None;
            c.bench.enable_fixture(offer)?;
            if let Err(e) = self.populate(c, false) {
                c.bench.withdraw_fixture()?;
                self.view.state = LinkState::Disconnected(e.to_string());
                return Err(e);
            }
            if c.bench.run_signal() != RunSignal::Requested {
                return Err(Error::Inhibited);
            }
            self.view.log(
                Tone::Caution,
                Some(offer.peer()),
                "RUN",
                "已请求台架 RUN，IO8 身份与能力已重新核对",
            );
            return Ok(());
        }
        let t = match &request {
            Request::Read(t)
            | Request::Invoke(t, _)
            | Request::PullLow(t, _)
            | Request::ToggleGuide(t, _)
            | Request::Prepare(t, _)
            | Request::Dismiss(t)
            | Request::Transfer(t)
            | Request::Pause(t)
            | Request::Abort(t)
            | Request::Boot(t)
            | Request::Confirm(t)
            | Request::Rollback(t) => *t,
            _ => unreachable!(),
        };
        if Some(t) != self.view.selected {
            return Err(Error::Update("目标已变化，未执行旧命令"));
        }
        c.bench.profile(t)?;
        match request {
            Request::Read(_) => {
                self.sample(c, t, true)?;
                self.view
                    .log(Tone::Normal, Some(t), "GET", "已读回状态、供电和功能端点");
                return Ok(());
            }
            Request::Prepare(_, source) if !self.busy() => {
                if !c.bench.run_signal().allows_ota() {
                    return Err(Error::Fixture("升级需要 DTR 可控且已撤回台架 RUN"));
                }
                self.job = None;
                self.job = Some(Job::prepare(c, t, source)?);
                self.log_phase();
                return Ok(());
            }
            Request::Dismiss(_) if !self.busy() => {
                self.job = None;
                return Ok(());
            }
            Request::Abort(_) if self.job.is_none() => {
                c.bench.abort_update(t)?;
                self.view
                    .log(Tone::Caution, Some(t), "OTA", "已中止候选传输");
                return self.sample(c, t, true);
            }
            Request::Transfer(_)
            | Request::Pause(_)
            | Request::Abort(_)
            | Request::Boot(_)
            | Request::Confirm(_)
            | Request::Rollback(_) => {
                let job = self.job.as_mut().ok_or(Error::Update("请先验证升级包"))?;
                job.command(c, request)?;
                let phase = job.phase();
                self.log_phase();
                if phase == Phase::Rebooting {
                    self.view.state = LinkState::Rebooting;
                } else if phase != Phase::Writing {
                    self.sample(c, t, true)?;
                }
                return Ok(());
            }
            _ => {}
        }
        if self.busy() && !matches!(request, Request::Invoke(_, Action::Stop)) {
            return Err(Error::Inhibited);
        }
        let (kind, message) = match request {
            Request::Invoke(_, Action::Stop) if c.bench.run_signal() == RunSignal::Requested => {
                self.stop.epoch.fetch_add(1, Ordering::AcqRel);
                self.stop_all(Some(c));
                return Ok(());
            }
            Request::Invoke(_, action) => {
                // Only PullLow is allowed to combine a new lease with a low command.
                c.bench.execute(t, action)?;
                match action {
                    Action::Stop => ("STOP", "已确认停止该模块的驱动和指引灯".into()),
                    Action::Identify(ms) => ("CALL", format!("已请求定位闪灯 {} ms", ms.get())),
                    Action::SetIntegration(ms) => {
                        ("SET", format!("积分时间已设为 {} ms", ms.get()))
                    }
                    Action::SetMode(p, m) => (
                        "SET",
                        format!(
                            "D{} · {}",
                            p.get(),
                            match m {
                                Mode::HighImpedance => "高阻",
                                Mode::Input => "输入",
                                Mode::OpenDrain => "开漏释放",
                            }
                        ),
                    ),
                    Action::SetDrive(p, v) => (
                        "SET",
                        format!(
                            "D{} · {}",
                            p.get(),
                            if v == Drive::Release {
                                "释放"
                            } else {
                                "拉低"
                            }
                        ),
                    ),
                    Action::SetGuides(mask) => ("SET", format!("指引灯 · 0x{:015X}", mask.get())),
                }
            }
            Request::PullLow(_, p) => {
                c.bench.execute(t, Action::SetMode(p, Mode::OpenDrain))?;
                c.bench.execute(t, Action::SetDrive(p, Drive::PullLow))?;
                self.next_poll = Instant::now() + Duration::from_millis(330);
                self.poll_turn = 0;
                ("SET", format!("D{} · 开漏拉低，租约上限 300 ms", p.get()))
            }
            Request::ToggleGuide(_, position) => {
                // Read-modify-write on the worker, not from a possibly old UI snapshot.
                let prior = c
                    .bench
                    .telemetry(t)?
                    .guides
                    .filter(|r| !r.stale)
                    .ok_or(Error::Unsupported)?
                    .value;
                let mask = prior.toggled(position).map_err(|_| Error::Unsupported)?;
                c.bench.execute(t, Action::SetGuides(mask))?;
                ("SET", format!("指引灯 · 0x{:015X}", mask.get()))
            }
            _ => return Err(Error::Inhibited),
        };
        self.view.log(Tone::Good, Some(t), kind, message);
        self.sample(c, t, false)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Package;
    use g1_host::{Bench, Transport};
    use std::{io, sync::atomic::AtomicBool};

    struct Interrupted {
        channel: Box<dyn Transport>,
        drop_next: Arc<AtomicBool>,
    }
    impl Transport for Interrupted {
        fn run_signal(&self) -> RunSignal {
            self.channel.run_signal()
        }
        fn send(&mut self, bytes: &[u8], timeout: Duration) -> io::Result<()> {
            if self.drop_next.swap(false, Ordering::AcqRel) {
                return Err(io::ErrorKind::NotConnected.into());
            }
            self.channel.send(bytes, timeout)
        }
        fn receive(&mut self, bytes: &mut [u8], timeout: Duration) -> io::Result<usize> {
            self.channel.receive(bytes, timeout)
        }
    }
    fn read_boot(actor: &mut Actor, c: &mut Connection) -> Target {
        assert!(matches!(actor.view.state, LinkState::Rebooting));
        let next = actor.job.as_ref().unwrap().next().unwrap();
        std::thread::sleep(next.saturating_duration_since(Instant::now()));
        assert!(matches!(actor.advance(c), Ok(Advance::Rediscover)));
        assert!(actor.view.online());
        assert_eq!(actor.job.as_ref().unwrap().phase(), Phase::Trial);
        actor.view.selected.unwrap()
    }
    #[test]
    fn trial_recovers_if_manual_or_periodic_read_loses_the_gateway() {
        let mut actor = Actor::new(Config::default(), Arc::default());
        let mut c = actor.config.channel.connect(None).unwrap();
        let drop_next = Arc::new(AtomicBool::new(false));
        c.bench = Bench::new(Box::new(Interrupted {
            channel: c.bench.into_inner(),
            drop_next: drop_next.clone(),
        }));
        let mut link = Some(c);
        actor.refresh(&mut link);
        let c = link.as_mut().unwrap();
        let original = actor.view.selected.unwrap();
        actor
            .request(c, Request::Prepare(original, Package::Demo))
            .unwrap();
        actor.request(c, Request::Transfer(original)).unwrap();
        while actor.job.as_ref().unwrap().phase() == Phase::Writing {
            actor.advance(c).unwrap();
        }
        actor.request(c, Request::Boot(original)).unwrap();
        let trial = read_boot(&mut actor, c);
        assert_ne!(trial.binding, original.binding);
        assert_eq!(trial.uid, original.uid);
        drop_next.store(true, Ordering::Release);
        let err = actor.request(c, Request::Read(trial)).unwrap_err();
        assert!(matches!(err, Error::Io(_)));
        actor.report(c, err);
        assert_eq!(read_boot(&mut actor, c), trial);
        drop_next.store(true, Ordering::Release);
        assert!(matches!(actor.advance(c), Ok(Advance::Observing)));
        assert_eq!(read_boot(&mut actor, c), trial);
        actor.request(c, Request::Confirm(trial)).unwrap();
        assert_eq!(actor.job.as_ref().unwrap().phase(), Phase::Confirmed);
    }
}
