//! Upgrade stages are distinct types. A staged image is not a booted image;
//! a checked trial is not yet a permanent update. Never repeat a reboot on timeout.
use crate::{Bench, Error, Result, Transport, release::VerifiedRelease};
use g1_domain::{Action, BoardState, Source, Target};
use g1_wire::{
    opcode,
    ota::{CHUNK_SIZE, Manifest, Phase, Progress},
};
use serde::Serialize;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub enum DevicePhase {
    Idle,
    Receiving,
    Ready,
    Trial,
}
#[derive(Debug, Clone, Copy, Serialize)]
pub struct UpdateStatus {
    pub phase: DevicePhase,
    pub next_offset: u32,
    pub running: u32,
    pub confirmed: u32,
    pub candidate: u32,
}
impl TryFrom<Progress> for UpdateStatus {
    type Error = Error;
    fn try_from(p: Progress) -> Result<Self> {
        let phase = match p.phase {
            Phase::Idle if p.candidate == 0 && p.next_offset == 0 && p.running == p.confirmed => {
                DevicePhase::Idle
            }
            Phase::Receiving if p.candidate > p.confirmed && p.running == p.confirmed => {
                DevicePhase::Receiving
            }
            Phase::Ready if p.candidate > p.confirmed && p.running == p.confirmed => {
                DevicePhase::Ready
            }
            Phase::Trial if p.candidate > p.confirmed && p.running == p.candidate => {
                DevicePhase::Trial
            }
            _ => return Err(Error::Malformed("升级阶段与版本组合不一致")),
        };
        if p.confirmed == 0 {
            return Err(Error::Malformed("已确认版本为零"));
        }
        Ok(Self {
            phase,
            next_offset: p.next_offset,
            running: p.running,
            confirmed: p.confirmed,
            candidate: p.candidate,
        })
    }
}

pub struct Receiving {
    next: u32,
}
pub struct Ready;
pub struct Trial;

pub struct Stage<S> {
    target: Target,
    release: VerifiedRelease,
    prior: u32,
    state: S,
}
impl<S> Stage<S> {
    pub fn target(&self) -> Target {
        self.target
    }
    pub fn previous_version(&self) -> u32 {
        self.prior
    }
    pub fn manifest(&self) -> Manifest {
        self.release.manifest()
    }
    fn transition<U>(self, state: U) -> Stage<U> {
        Stage {
            target: self.target,
            release: self.release,
            prior: self.prior,
            state,
        }
    }
}
impl Stage<Receiving> {
    pub fn next_offset(&self) -> u32 {
        self.state.next
    }
    pub fn all_acked(&self) -> bool {
        self.manifest().image_len == self.next_offset()
    }
}

pub enum Pending {
    Receiving(Stage<Receiving>),
    Ready(Stage<Ready>),
    Trial(Stage<Trial>),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub enum BootIntent {
    TryCandidate,
    Rollback,
}

/// Contains no instruction to reboot again. Only enumeration and inspection
/// are allowed after an acknowledgement or a lost reply.
pub struct AwaitBoot {
    original: Target,
    release: VerifiedRelease,
    prior: u32,
    pub intent: BootIntent,
    pub acknowledged: bool,
}
impl AwaitBoot {
    pub fn original(&self) -> Target {
        self.original
    }
}
pub enum Observed {
    Trial(Stage<Trial>),
    RolledBack(Target),
}

impl<T: Transport> Bench<T> {
    fn upgrade_allowed(&self, t: Target) -> Result<()> {
        let p = self.profile(t)?;
        if !p.compatible() || !p.ota {
            return Err(Error::Unsupported);
        }
        Ok(())
    }

    fn progress(&mut self, t: Target, op: u16, bytes: &[u8]) -> Result<UpdateStatus> {
        self.upgrade_allowed(t)?;
        let reply = self.port.request(Some(t), 0, op, bytes)?;
        if reply.ty != 7 || reply.quality != 1 {
            return Err(Error::Malformed("升级结果类型或状态来源错误"));
        }
        UpdateStatus::try_from(Progress::decode(&reply.value)?)
    }
    pub fn ota_status(&mut self, t: Target) -> Result<UpdateStatus> {
        self.progress(t, opcode::OTA_STATUS, &[])
    }
    fn candidate(&mut self, t: Target) -> Result<Option<Manifest>> {
        self.upgrade_allowed(t)?;
        let reply = self.port.request(Some(t), 0, opcode::OTA_MANIFEST, &[])?;
        if reply.ty != 6 || reply.quality != 1 {
            return Err(Error::Malformed("无法确认候选映像的完整清单"));
        }
        if reply.value.is_empty() {
            return Ok(None);
        }
        Ok(Some(Manifest::decode(&reply.value)?))
    }
    fn match_candidate(&mut self, t: Target, m: Manifest) -> Result<()> {
        if self.candidate(t)? != Some(m) {
            return Err(Error::Update("候选清单与所选包不一致，请先中止旧传输"));
        }
        Ok(())
    }
    pub(crate) fn healthy(&mut self, t: Target) -> Result<()> {
        let info = self.status(t)?;
        let ok = info.state.is_some_and(|v| {
            matches!(v.value, BoardState::Ready | BoardState::Management)
                && v.source == Source::Controller
                && !v.stale
        }) && info
            .faults
            .is_some_and(|v| v.value == 0 && v.source == Source::Controller && !v.stale);
        if ok { Ok(()) } else { Err(Error::Inhibited) }
    }
    /// A stage may be reconstructed after reconnecting only by re-verifying
    /// the *same* signed file, board and UID at the newly selected target.
    pub fn begin_update(&mut self, t: Target, release: VerifiedRelease) -> Result<Pending> {
        if !self.run_signal().allows_ota() {
            return Err(Error::Fixture("升级前须撤销 RUN 并确认 DTR 可用"));
        }
        self.upgrade_allowed(t)?;
        let m = release.manifest();
        let profile = self.profile(t)?;
        if profile.board_id != m.board_id {
            return Err(Error::Update("升级包与目标硬件不匹配"));
        }
        let running = profile.firmware;
        let mut status = self.ota_status(t)?;
        if status.running != running {
            return Err(Error::Stale);
        }
        if m.version <= status.confirmed {
            return Err(Error::Update("禁止同版本重装或降级"));
        }
        let prior = status.confirmed;
        if status.phase == DevicePhase::Idle {
            // No automatic rearming of outputs before or after an update.
            self.execute(t, Action::Stop)?;
            self.healthy(t)?;
            status = self.progress(t, opcode::OTA_BEGIN, &m.encode())?;
            if status.phase != DevicePhase::Receiving
                || status.next_offset != 0
                || status.confirmed != prior
            {
                return Err(Error::Malformed("设备未进入写入态"));
            }
        } else if status.phase != DevicePhase::Trial {
            self.healthy(t)?;
        }
        // A faulty trial still needs a route back to the known good version.
        // Confirm always performs its own fresh health check.
        self.match_candidate(t, m)?;
        if status.candidate != m.version || status.next_offset > m.image_len {
            return Err(Error::Malformed("候选版本或写入游标越界"));
        }
        let state = Receiving {
            next: status.next_offset,
        };
        let stage = Stage {
            target: t,
            prior,
            release,
            state,
        };
        match status.phase {
            DevicePhase::Receiving => Ok(Pending::Receiving(stage)),
            DevicePhase::Ready if stage.all_acked() => Ok(Pending::Ready(stage.transition(Ready))),
            DevicePhase::Trial if stage.all_acked() => Ok(Pending::Trial(stage.transition(Trial))),
            _ => Err(Error::Malformed("设备升级阶段或写入长度异常")),
        }
    }
    /// Exactly one chunk. The worker regains control here to service STOP or abort.
    pub fn transmit_next(&mut self, stage: &mut Stage<Receiving>) -> Result<u32> {
        let start = stage.next_offset() as usize;
        let image = stage.release.image();
        if start >= image.len() {
            return Err(Error::Update("映像已全部发送"));
        }
        let end = (start + CHUNK_SIZE).min(image.len());
        let body = [&stage.next_offset().to_le_bytes()[..], &image[start..end]].concat();
        let p = self.progress(stage.target, opcode::OTA_CHUNK, &body)?;
        if p.phase != DevicePhase::Receiving
            || p.next_offset != end as u32
            || p.candidate != stage.manifest().version
            || p.confirmed != stage.prior
        {
            return Err(Error::Malformed("写入回执没有确认本块末端"));
        }
        stage.state.next = p.next_offset;
        Ok(stage.state.next)
    }
    pub fn seal_update(&mut self, stage: Stage<Receiving>) -> Result<Stage<Ready>> {
        if !stage.all_acked() {
            return Err(Error::Update("尚未写完，不能封存"));
        }
        self.match_candidate(stage.target, stage.manifest())?;
        let p = self.progress(stage.target, opcode::OTA_FINISH, &[])?;
        if p.phase != DevicePhase::Ready
            || p.next_offset != stage.manifest().image_len
            || p.candidate != stage.manifest().version
            || p.confirmed != stage.prior
        {
            return Err(Error::Malformed("设备没有确认映像已校验"));
        }
        Ok(stage.transition(Ready))
    }
    pub fn abort_update(&mut self, t: Target) -> Result<UpdateStatus> {
        let previous = self.ota_status(t)?;
        if previous.phase == DevicePhase::Trial {
            return Err(Error::Update("试运行中的设备需要明确回滚"));
        }
        if previous.phase == DevicePhase::Idle {
            return Ok(previous);
        }
        let p = self.progress(t, opcode::OTA_ABORT, &[])?;
        if p.phase != DevicePhase::Idle || p.confirmed != previous.confirmed {
            return Err(Error::Malformed("升级中止未得到确认"));
        }
        Ok(p)
    }
    pub fn boot_trial(&mut self, stage: Stage<Ready>) -> Result<AwaitBoot> {
        self.reboot(stage, BootIntent::TryCandidate)
    }
    pub fn rollback(&mut self, stage: Stage<Trial>) -> Result<AwaitBoot> {
        self.reboot(stage, BootIntent::Rollback)
    }
    fn reboot<S>(&mut self, stage: Stage<S>, intent: BootIntent) -> Result<AwaitBoot> {
        self.match_candidate(stage.target, stage.manifest())?;
        let expected = match intent {
            BootIntent::TryCandidate => DevicePhase::Ready,
            BootIntent::Rollback => DevicePhase::Trial,
        };
        if self.ota_status(stage.target)?.phase != expected {
            return Err(Error::Update("设备升级阶段已改变，请重新读取"));
        }
        let result = self.progress(stage.target, opcode::OTA_REBOOT, &[]);
        let acknowledged = match result {
            Ok(p) if p.phase == expected && p.candidate == stage.manifest().version => true,
            Err(e @ (Error::Rejected(_) | Error::Cancelled)) => return Err(e),
            // A reboot can drop the serial adapter before the response arrives.
            // A missing or corrupt reply authorizes only readback, never retry.
            _ => false,
        };
        self.port.topology = None;
        Ok(AwaitBoot {
            original: stage.target,
            release: stage.release,
            prior: stage.prior,
            intent,
            acknowledged,
        })
    }
    pub fn observe_boot(&mut self, waiting: &AwaitBoot) -> Result<Observed> {
        self.observe_after(
            waiting.original,
            &waiting.release,
            waiting.prior,
            Some(waiting.intent),
        )
    }
    /// A transient CDC disconnect may leave a trial running on the original
    /// binding. Only readback is allowed here. Never restart a transfer in the
    /// Idle state, which could be the result of an automatic rollback.
    pub fn observe_trial(&mut self, trial: &Stage<Trial>) -> Result<Observed> {
        self.observe_after(trial.target, &trial.release, trial.prior, None)
    }
    fn observe_after(
        &mut self,
        original: Target,
        release: &VerifiedRelease,
        prior: u32,
        intent: Option<BootIntent>,
    ) -> Result<Observed> {
        let t = self.discover()?.by_uid(original.uid).ok_or(Error::Stale)?;
        let fresh =
            t.binding != original.binding || t.generation.session != original.generation.session;
        if intent.is_some() && !fresh {
            return Err(Error::Update("未观察到新启动实例，不能确认"));
        }
        let m = release.manifest();
        let p = self.ota_status(t)?;
        let profile = self.profile(t)?;
        if profile.board_id != m.board_id || profile.firmware != p.running || p.confirmed != prior {
            return Err(Error::Stale);
        }
        if fresh && p.phase == DevicePhase::Idle && p.running == prior {
            return Ok(Observed::RolledBack(t));
        }
        if intent == Some(BootIntent::Rollback)
            || p.phase != DevicePhase::Trial
            || p.running != m.version
            || p.next_offset != m.image_len
        {
            return Err(Error::Update("重启后的版本或阶段不符合预期"));
        }
        self.match_candidate(t, m)?;
        Ok(Observed::Trial(Stage {
            target: t,
            release: release.clone(),
            prior,
            state: Trial,
        }))
    }
    pub fn confirm_update(&mut self, trial: Stage<Trial>) -> Result<UpdateStatus> {
        let t = trial.target;
        let m = trial.manifest();
        self.match_candidate(t, m)?;
        let p = self.ota_status(t)?;
        if p.phase != DevicePhase::Trial
            || p.running != m.version
            || p.confirmed != trial.prior
            || p.next_offset != m.image_len
        {
            return Err(Error::Update("设备已离开匹配的试运行态"));
        }
        self.healthy(t)?;
        let confirmed = self.progress(t, opcode::OTA_CONFIRM, &[])?;
        if confirmed.phase != DevicePhase::Idle || confirmed.confirmed != m.version {
            return Err(Error::Update("没有收到正确版本的确认"));
        }
        Ok(confirmed)
    }
}
