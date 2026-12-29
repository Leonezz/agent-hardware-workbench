//! IO8 A 卡 TCA9539PWR 的通电顺序。RESET_N 实际由 FPGA 拉低。
//! 即使后续版本放行，上层也必须在每个 50 ms 刷新点重新检查全部硬件条件。
use crate::guard::Plan;
use g1_wire::Status;
pub const ADDRESS: u8 = 0x74;
pub const REFRESH_MS: u64 = 50;
pub const HEALTH_WINDOW_MS: u64 = 350;
pub const HEALTH_TIMEOUT_MS: u64 = 550;
pub const INPUT0: u8 = 0;
pub const OUTPUT1: u8 = 3;

pub trait CardBus {
    /// 一次 64 位事务，MSB 先发，CS_N 的最后一个上升沿锁存。
    fn shift(&mut self, frame: [u8; 8]) -> Result<(), Status>;
    fn write(&mut self, address: u8, register: u8, value: u8) -> Result<(), Status>;
    fn read(&mut self, address: u8, register: u8) -> Result<u8, Status>;
}
pub fn write_checked(bus: &mut impl CardBus, reg: u8, v: u8) -> Result<(), Status> {
    bus.write(ADDRESS, reg, v)?;
    if bus.read(ADDRESS, reg)? != v {
        return Err(Status::Fault);
    }
    Ok(())
}
fn initialize(bus: &mut impl CardBus) -> Result<(), Status> {
    // 第一帧全黑，解除消隐后才允许访问 TCA9539。方向切换前先释放全部漏极。
    bus.shift([0; 8])?;
    for (reg, value) in [(OUTPUT1, 0), (6, 255), (4, 0), (7, 0)] {
        write_checked(bus, reg, value)?;
    }
    Ok(())
}
#[derive(Debug, Default, PartialEq, Eq)]
enum Phase {
    #[default]
    Off,
    Waiting(u64),
    ResetReleased,
    Ready,
    Fault,
}
#[derive(Default)]
pub struct Sequencer {
    phase: Phase,
    last: u64,
}
impl Sequencer {
    pub fn start(&mut self, now: u64) -> Result<Plan, Status> {
        if self.phase != Phase::Off {
            return Err(Status::Busy);
        }
        self.phase = Phase::Waiting(now);
        self.last = now;
        Ok(Plan {
            f3v3: true,
            ..Plan::default()
        })
    }
    /// 从运行、故障和撤销状态恢复，必须先确认门已断开且硬件 RESET_N 已拉低。
    pub fn reset(&mut self, confirmed_off: bool) -> Result<(), Status> {
        if !confirmed_off {
            return Err(Status::Inhibited);
        }
        self.phase = Phase::Off;
        Ok(())
    }
    pub fn ready(&self) -> bool {
        self.phase == Phase::Ready
    }
    pub fn revoke(&mut self) -> Plan {
        self.phase = Phase::Fault;
        Plan::default()
    }
    pub fn step(
        &mut self,
        now: u64,
        leased: bool,
        healthy: bool,
        bus: &mut impl CardBus,
    ) -> Result<Plan, Status> {
        if now < self.last || now - self.last > 2 * REFRESH_MS || !leased {
            self.revoke();
            return Err(Status::Inhibited);
        }
        self.last = now;
        match self.phase {
            Phase::Waiting(start) if now - start >= HEALTH_TIMEOUT_MS => {
                self.revoke();
                return Err(Status::Fault);
            }
            Phase::Waiting(start) if now - start < HEALTH_WINDOW_MS || !healthy => {
                return Ok(Plan {
                    f3v3: true,
                    ..Plan::default()
                });
            }
            Phase::Waiting(_) => self.phase = Phase::ResetReleased,
            Phase::ResetReleased if healthy => {
                if let Err(status) = initialize(bus) {
                    self.revoke();
                    return Err(status);
                }
                self.phase = Phase::Ready;
            }
            Phase::Ready if healthy => {}
            _ => {
                self.revoke();
                return Err(Status::Inhibited);
            }
        }
        Ok(Plan {
            f3v3: true,
            release: true,
            ..Plan::default()
        })
    }
}
