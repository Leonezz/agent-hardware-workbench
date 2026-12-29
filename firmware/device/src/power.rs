//! 供电协议的本地状态机。电源动作是请求，不能用输出寄存器代替电压、电流回读。
use crate::{guard::Feedback, node::Identity};
use g1_wire::{
    Status,
    link::Side,
    power::{Phase, Rail, Record, Renewal},
};
pub const AUX_PROBE_MA: u16 = 400;
// G1 engineering screen, per edge (hardware/budget/power_tree.py).
// Passing this ceiling never substitutes for a whole-tree reservation.
pub const MAX_MAIN_MA: u16 = 700;
pub const MIN_MAIN_MV: u16 = 16_000;
pub const MIN_AUX_MV: u16 = 4_000;
pub const MAX_LEASE_MS: u16 = 300;

// Treat a readback outside the design windows as a fault even if an
// over-generous upstream offer would otherwise allow the current.
fn window(rail: Rail) -> (u16, u16, u16) {
    match rail {
        // Ceiling below the nominal 22.07 V input comparator threshold.
        Rail::Main => (MAX_MAIN_MA, MIN_MAIN_MV, 21_000),
        // Below the estimated 5.236 V minimum AUX eFuse OVLO threshold.
        Rail::Aux => (AUX_PROBE_MA, MIN_AUX_MV, 5_200),
    }
}

#[derive(Copy, Clone, Debug, PartialEq, Eq)]
pub enum ProbeStage {
    Idle,
    Debounce,
    Listen,
    Aux,
    Joined,
    Blocked,
}
#[derive(Clone, Copy, Debug)]
pub struct Probe {
    side: Side,
    since: u64,
    phase: ProbeStage,
    held_until: u64,
    last: u64,
}
impl Probe {
    pub fn new(side: Side) -> Self {
        Self {
            side,
            since: 0,
            phase: ProbeStage::Idle,
            held_until: 0,
            last: 0,
        }
    }
    pub fn stage(&self) -> ProbeStage {
        self.phase
    }
    pub fn observe(&mut self, now: u64, fb: Feedback) {
        let bit = self.side.bit();
        if fb.present & bit == 0 {
            self.phase = ProbeStage::Idle;
            self.held_until = 0;
        } else if now < self.last
            || fb.fault
            || !fb.stop_ok
            || !fb.leased
            || fb.aux_fault & bit != 0
            || fb.parent & bit != 0
        {
            self.phase = ProbeStage::Blocked;
        } else {
            match self.phase {
                ProbeStage::Idle => {
                    self.phase = ProbeStage::Debounce;
                    self.since = now;
                }
                ProbeStage::Debounce if now - self.since >= 20 => {
                    self.phase = ProbeStage::Listen;
                    self.since = now;
                }
                ProbeStage::Aux if now >= self.held_until => self.phase = ProbeStage::Blocked,
                _ => {}
            }
        }
        self.last = now;
    }
    pub fn hello(&mut self, valid: bool) -> Result<(), Status> {
        match self.phase {
            ProbeStage::Listen => {
                self.phase = ProbeStage::Blocked;
                Err(Status::Conflict)
            }
            ProbeStage::Aux if valid => {
                self.phase = ProbeStage::Joined;
                Ok(())
            }
            _ => {
                self.phase = ProbeStage::Blocked;
                Err(Status::Inhibited)
            }
        }
    }
    /// 调用方持有根的唯一探测令牌，并已计入整条路径上的 400 mA。
    pub fn start(&mut self, now: u64, fb: Feedback, reserved_ma: u16) -> Result<(), Status> {
        self.observe(now, fb);
        if self.phase != ProbeStage::Listen || now - self.since < 150 {
            return Err(Status::Busy);
        }
        if reserved_ma != AUX_PROBE_MA {
            return Err(Status::NoBudget);
        }
        let bit = self.side.bit();
        if !fb.main_good || fb.main_dry & fb.aux_dry & bit == 0 || fb.main_out & bit != 0 {
            self.phase = ProbeStage::Blocked;
            return Err(Status::Inhibited);
        }
        self.phase = ProbeStage::Aux;
        self.held_until = now.saturating_add(500);
        Ok(())
    }
    pub fn block(&mut self) {
        self.phase = ProbeStage::Blocked;
    }
}

/// 一笔电源授权只属于当时的会话、拓扑、子实例和那一对物理端口。
#[derive(Clone, Copy, Debug)]
pub struct Lease {
    record: Record,
    id: Identity,
    expires: u64,
    last_seq: u32,
    last: u64,
}
impl Lease {
    pub fn offer(id: Identity, r: Record, now: u64, available_ma: u16) -> Result<Self, Status> {
        Record::decode(&r.encode()).map_err(|_| Status::BadFormat)?;
        if r.phase != Phase::Prepare || r.child != id.addr() || r.binding != id.binding() {
            return Err(Status::Stale);
        }
        let (max_ma, minimum, maximum) = window(r.rail);
        if r.peak_ma > max_ma.min(available_ma)
            || r.ttl_ms > MAX_LEASE_MS
            || !(minimum..=maximum).contains(&r.min_mv)
            || (r.peak_ma > r.continuous_ma && r.peak_ms == 0)
            || r.ramp_ms >= r.ttl_ms
            || r.peak_ms > r.ttl_ms
            || r.measured_ma != u16::MAX
            || r.measured_mv != u16::MAX
        {
            return Err(Status::NoBudget);
        }
        Ok(Self {
            record: r,
            id,
            expires: now.saturating_add(r.ttl_ms.into()),
            last_seq: 0,
            last: now,
        })
    }
    pub fn phase(&self) -> Phase {
        self.record.phase
    }
    pub fn revoke(&mut self) {
        self.record.phase = Phase::Revoked;
    }
    pub fn valid(&mut self, id: Identity, now: u64) -> bool {
        if self.id != id || now < self.last || now >= self.expires {
            self.revoke();
        }
        self.last = now;
        self.phase() != Phase::Revoked
    }
    pub fn advance(&mut self, id: Identity, now: u64, next: Record) -> Result<(), Status> {
        if !self.valid(id, now) {
            return Err(Status::Stale);
        }
        let expected = Record {
            phase: next.phase,
            measured_ma: next.measured_ma,
            measured_mv: next.measured_mv,
            ..self.record
        };
        if next != expected {
            self.revoke();
            return Err(Status::Conflict);
        }
        match (self.phase(), next.phase) {
            (_, Phase::Revoked) => {}
            (Phase::Prepare, Phase::Source)
                if next.measured_ma == u16::MAX && next.measured_mv == u16::MAX => {}
            (Phase::Source, Phase::Good)
                if (next.min_mv..=window(next.rail).2).contains(&next.measured_mv)
                    && next.measured_ma <= next.peak_ma => {}
            _ => {
                self.revoke();
                return Err(Status::Inhibited);
            }
        }
        self.record = next;
        Ok(())
    }
    pub fn renew(&mut self, id: Identity, now: u64, r: Renewal) -> Result<(), Status> {
        if !self.valid(id, now)
            || r.id != self.record.id
            || self.phase() != Phase::Good
            || r.seq <= self.last_seq
        {
            return Err(Status::Stale);
        }
        if r.remaining_ms == 0 || r.remaining_ms > self.record.ttl_ms {
            return Err(Status::Range);
        }
        self.last_seq = r.seq;
        self.expires = now.saturating_add(u64::from(r.remaining_ms));
        Ok(())
    }
    pub fn energized(&mut self, id: Identity, now: u64) -> bool {
        self.valid(id, now) && self.phase() == Phase::Good
    }
    pub fn record(&self) -> Record {
        self.record
    }
}
