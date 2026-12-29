//! 仅供隔离供电的双板夹具。计划里没有电源方向、跨板外送或旁路位。
//! 父板 RUN 只在 USB 主机维持 DTR 且已建立邻接时有效。
//! 子板 PERMIT 还依赖本地用户命令的独立租期和上一轮 FPGA 状态。
use crate::{
    guard::{Feedback, Plan},
    node::Node,
};
use g1_wire::link::Side;
#[derive(Clone, Copy)]
pub struct Conditions {
    pub root: bool,
    pub live: Option<Side>,
    pub host: bool,
    pub pins_ok: bool,
    pub feedback: Feedback,
}
impl Conditions {
    pub fn physical_side(self) -> Option<Side> {
        let f = self.feedback;
        if !self.pins_ok || !f.safe(self.root) || f.present.count_ones() != 1 || f.main_out != 0 {
            return None;
        }
        let side = Side::try_from(f.present.trailing_zeros() as u8).ok()?;
        if !self.root && f.parent != side.bit() {
            return None;
        }
        Some(side)
    }
    pub fn eligible(self, node: &Node) -> bool {
        let Some(side) = self.physical_side() else {
            return false;
        };
        if !node.normal()
            || !node.supports_update()
            || node.id_source() != "bid1"
            || self.live != Some(side)
        {
            return false;
        }
        if self.root {
            self.host && node.identity().addr() == 1
        } else {
            self.feedback.run_in & side.bit() != 0 && node.identity().addr() == 2
        }
    }
    /// STOP 或许可到期后，必须在同一条有效父链路看到 RUN 低电平、
    /// 卡已掉电且硬件门已关闭。断线形成的低读数不能当作重新授权。
    pub fn observed_off(self) -> bool {
        !self.root
            && self.live.is_some()
            && self.live == self.physical_side()
            && self.feedback.run_in & self.feedback.parent == 0
            && !self.feedback.running
            && !self.feedback.permitted
            && !self.feedback.card_healthy
    }
    pub fn plan(self, node: &Node, allow_io: bool, slot: Plan, initialized: bool) -> Plan {
        let Some(side) = self.physical_side() else {
            return Plan::default();
        };
        let mut p = Plan {
            tx: side.bit(),
            listen: side.bit(),
            ..Plan::default()
        };
        if self.live == Some(side) {
            p.tree = side.bit();
        }
        if !allow_io || !self.eligible(node) {
            return p;
        }
        p.run = true;
        if !self.root {
            p.f3v3 = slot.f3v3;
            p.release = p.f3v3 && slot.release && self.feedback.card_healthy;
            p.permit = p.release && initialized && node.permitted();
        }
        p
    }
}

/// 关断整卡只用于 STOP、真实故障、脱离上级或进入非运行状态。
/// 普通漏极租约到期与最后一路切换回高阻时，撤 ARM 后只清 P1 锁存。
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum OutputChange {
    Keep,
    Release,
    Shutdown,
}
pub fn output_change(armed: bool, node: &Node, healthy: bool, stop: bool) -> OutputChange {
    if stop || !healthy || !node.normal() {
        OutputChange::Shutdown
    } else if armed && !node.permitted() {
        OutputChange::Release
    } else {
        OutputChange::Keep
    }
}

/// 低 DTR 发现 → 高 DTR → 绑定当前子板的显式 CALL 4 → 150 ms 稳定期。
/// 操作系统打开串口造成的 DTR 脉冲永远不能单独取得 RUN。
#[derive(Default)]
pub enum HostGate {
    #[default]
    Closed,
    Discovered(u64),
    High(u64),
    Authorized(u64),
}
impl HostGate {
    pub const WINDOW_MS: u64 = 5_000;
    pub fn discovered(&mut self, now: u64, dtr: bool) {
        if !dtr {
            *self = Self::Discovered(now);
        }
    }
    pub fn cancel(&mut self) {
        *self = Self::Closed;
    }
    pub fn authorize(&mut self, now: u64) -> bool {
        if let Self::High(since) = *self
            && now.checked_sub(since).is_some_and(|n| n < Self::WINDOW_MS)
        {
            *self = Self::Authorized(now);
            return true;
        }
        self.cancel();
        false
    }
    pub fn sample(&mut self, now: u64, dtr: bool) -> bool {
        match *self {
            Self::Discovered(at) | Self::High(at)
                if now.checked_sub(at).is_some_and(|n| n < Self::WINDOW_MS) =>
            {
                if dtr {
                    *self = Self::High(at);
                } else if matches!(self, Self::High(_)) {
                    self.cancel();
                }
            }
            Self::Authorized(at) if dtr && now >= at => return now - at >= 150,
            _ => self.cancel(),
        }
        false
    }
}
