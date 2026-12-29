//! Host OTA state machine. View labels are projections of the actual stage.
//
//! All stage-changing calls consume a typed host token. Only an explicit user
//! request can start a transfer, reboot, confirm, roll back, or erase a candidate.
use crate::{Package, Phase, Request, Update};
use g1_domain::Target;
use g1_host::{
    Error, Result,
    ota::{AwaitBoot, DevicePhase, Observed, Pending, Ready, Receiving, Stage, Trial},
    release::hex,
};
use g1_links::{BootWatch, Connection};
use std::time::{Duration, Instant};

enum Step {
    Verified(g1_host::release::VerifiedRelease),
    Writing(Stage<Receiving>),
    Paused(Stage<Receiving>),
    Ready(Stage<Ready>),
    Waiting(BootWatch),
    Trial(Stage<Trial>),
    Done(Phase),
    Failed(String),
}
pub(crate) enum Advance {
    Idle,
    Progress,
    Observing,
    Transition,
    Rediscover,
}
pub(crate) struct Job {
    info: Update,
    step: Step,
    next: Instant,
}
impl Job {
    pub fn prepare(c: &mut Connection, t: Target, source: Package) -> Result<Self> {
        let profile = c.bench.profile(t)?;
        if !profile.compatible() || !profile.ota {
            return Err(Error::Unsupported);
        }
        let (filename, package) = match source {
            Package::File(path) => {
                let name = path
                    .file_name()
                    .unwrap_or_default()
                    .to_string_lossy()
                    .into_owned();
                (name, c.packages.file(path)?)
            }
            Package::Demo => {
                let version = profile
                    .firmware
                    .checked_add(1)
                    .ok_or(Error::Update("版本号已用尽"))?;
                (format!("G1-SIM-v{version}.g1up"), c.packages.demo(version)?)
            }
        };
        let m = package.manifest();
        if m.board_id != profile.board_id {
            return Err(Error::Update("所选包与此模块的硬件号不符"));
        }
        let status = c.bench.ota_status(t)?;
        if m.version <= status.confirmed {
            return Err(Error::Update("版本必须高于当前已确认版本"));
        }
        if status.phase != DevicePhase::Idle && status.candidate != m.version {
            return Err(Error::Update("设备上有另一份候选，请先恢复原包或中止"));
        }
        let info = Update {
            target: t,
            phase: Phase::Verified,
            filename,
            sha256: hex(&m.sha256),
            version: m.version,
            prior: status.confirmed,
            bytes: m.image_len,
            acknowledged: 0,
            issue: None,
        };
        Ok(Self {
            info,
            step: Step::Verified(package),
            next: Instant::now(),
        })
    }
    pub fn target(&self) -> Target {
        self.info.target
    }
    pub fn phase(&self) -> Phase {
        match &self.step {
            Step::Verified(_) => Phase::Verified,
            Step::Writing(_) => Phase::Writing,
            Step::Paused(_) => Phase::Paused,
            Step::Ready(_) => Phase::Ready,
            Step::Waiting(_) => Phase::Rebooting,
            Step::Trial(_) => Phase::Trial,
            Step::Done(p) => *p,
            Step::Failed(_) => Phase::Failed,
        }
    }
    pub fn view(&self) -> Update {
        let mut view = self.info.clone();
        view.phase = self.phase();
        if let Step::Failed(error) = &self.step {
            view.issue = Some(error.clone());
        }
        view
    }
    fn take(&mut self) -> Step {
        std::mem::replace(&mut self.step, Step::Done(Phase::Failed))
    }
    pub fn fail(&mut self, e: &Error) {
        self.step = Step::Failed(e.to_string());
    }
    /// Both the periodic trial watch and user-triggered telemetry can be
    /// the first operation to discover a watchdog reset. Preserve the
    /// original signed release and never extend an existing watch.
    pub fn observe_lost_trial(&mut self, c: &mut Connection, reason: Option<&Error>) {
        if matches!(self.step, Step::Trial(_))
            && let Step::Trial(previous) = self.take()
        {
            self.info.issue = Some("试运行链路或实例已变化，只读核对设备与回滚状态".into());
            self.step = Step::Waiting(BootWatch::lost_trial(c, previous, reason));
        }
    }
    pub fn pause(&mut self) {
        if matches!(self.step, Step::Writing(_))
            && let Step::Writing(s) = self.take()
        {
            self.step = Step::Paused(s);
        }
    }
    pub fn command(&mut self, c: &mut Connection, request: Request) -> Result<()> {
        let result = self.apply(c, request);
        // A transition consumes the stage token. Never reuse it on an ambiguous
        // error. Resume must re-verify the same file and re-read OTA_MANIFEST.
        if let Err(ref e) = result
            && matches!(self.step, Step::Done(Phase::Failed))
        {
            self.fail(e);
        }
        result
    }
    fn apply(&mut self, c: &mut Connection, request: Request) -> Result<()> {
        let t = self.target();
        let phase = self.phase();
        match request {
            Request::Transfer(x) if x == t && matches!(phase, Phase::Verified | Phase::Paused) => {
                self.step = match self.take() {
                    Step::Verified(pkg) => match c.bench.begin_update(t, pkg)? {
                        Pending::Receiving(s) => {
                            self.info.acknowledged = s.next_offset();
                            Step::Writing(s)
                        }
                        Pending::Ready(s) => {
                            self.info.acknowledged = self.info.bytes;
                            Step::Ready(s)
                        }
                        Pending::Trial(s) => {
                            self.info.acknowledged = self.info.bytes;
                            Step::Trial(s)
                        }
                    },
                    Step::Paused(s) => Step::Writing(s),
                    _ => unreachable!(),
                };
                self.next = Instant::now();
            }
            Request::Pause(x) if x == t && phase == Phase::Writing => self.pause(),
            Request::Abort(x)
                if x == t
                    && matches!(
                        phase,
                        Phase::Writing | Phase::Paused | Phase::Ready | Phase::Failed
                    ) =>
            {
                c.bench.abort_update(t)?;
                self.step = Step::Done(Phase::Aborted);
            }
            Request::Boot(x) if x == t && phase == Phase::Ready => {
                let Step::Ready(s) = self.take() else {
                    unreachable!()
                };
                let wait = c.bench.boot_trial(s)?;
                self.wait(c, wait);
            }
            Request::Rollback(x) if x == t && phase == Phase::Trial => {
                let Step::Trial(s) = self.take() else {
                    unreachable!()
                };
                let wait = c.bench.rollback(s)?;
                self.wait(c, wait);
            }
            Request::Confirm(x) if x == t && phase == Phase::Trial => {
                let Step::Trial(s) = self.take() else {
                    unreachable!()
                };
                c.bench.confirm_update(s)?;
                self.step = Step::Done(Phase::Confirmed);
            }
            _ => return Err(Error::Update("请求与当前设备或升级阶段不一致")),
        }
        Ok(())
    }
    fn wait(&mut self, c: &mut Connection, wait: AwaitBoot) {
        if !wait.acknowledged {
            self.info.issue = Some("重启回执缺失，只读取启动结果".into());
        }
        self.step = Step::Waiting(BootWatch::reboot(c, wait));
    }
    pub fn next(&self) -> Option<Instant> {
        match &self.step {
            Step::Waiting(watch) => Some(watch.next_attempt()),
            Step::Writing(_) | Step::Trial(_) => Some(self.next),
            _ => None,
        }
    }
    /// Process at most one transfer block before checking the priority barrier
    /// and the command queue again. Only the demo paces blocks for visibility.
    pub fn advance(&mut self, c: &mut Connection) -> Result<Advance> {
        match &mut self.step {
            Step::Writing(s) if !s.all_acked() => {
                self.info.acknowledged = c.bench.transmit_next(s)?;
                self.next = Instant::now()
                    + if c.simulated() {
                        Duration::from_millis(14)
                    } else {
                        Duration::ZERO
                    };
                Ok(Advance::Progress)
            }
            Step::Writing(_) => {
                let Step::Writing(s) = self.take() else {
                    unreachable!()
                };
                self.step = Step::Ready(c.bench.seal_update(s)?);
                Ok(Advance::Transition)
            }
            Step::Waiting(watch) => {
                match watch.attempt(c)? {
                    Some(Observed::Trial(s)) => {
                        self.info.target = s.target();
                        self.info.issue = None;
                        self.step = Step::Trial(s);
                        self.next = Instant::now() + Duration::from_millis(650);
                    }
                    Some(Observed::RolledBack(t)) => {
                        self.info.target = t;
                        self.info.issue = None;
                        self.step = Step::Done(Phase::RolledBack);
                    }
                    None => return Ok(Advance::Idle),
                }
                Ok(Advance::Rediscover)
            }
            Step::Trial(s) => {
                self.next = Instant::now() + Duration::from_millis(750);
                let t = s.target();
                match c.bench.ota_status(t) {
                    Ok(p)
                        if p.phase == DevicePhase::Trial
                            && p.running == self.info.version
                            && p.confirmed == self.info.prior
                            && p.next_offset == self.info.bytes =>
                    {
                        Ok(Advance::Idle)
                    }
                    Err(Error::Cancelled) => Ok(Advance::Idle),
                    lost => {
                        self.observe_lost_trial(c, lost.as_ref().err());
                        Ok(Advance::Observing)
                    }
                }
            }
            _ => Ok(Advance::Idle),
        }
    }
}
