//! 管理面不经过桌面应用转发。功率批准沿途逐次扣减，不接受零/倒退的续租。
use crate::{WireError, le16, le32};
pub const REQUEST: u16 = 6;
pub const OFFER: u16 = 7;
pub const ACCEPT: u16 = 8;
pub const GRANT: u16 = 9;
pub const POWER_GOOD: u16 = 10;
pub const REVOKE: u16 = 11;
pub const RESULT: u16 = 12;
pub const RENEW: u16 = 13;
#[repr(u8)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Rail {
    Aux = 1,
    Main = 2,
}
#[repr(u8)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Phase {
    Request,
    Prepare,
    Source,
    Good,
    Revoked,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Record {
    pub id: u32,
    pub rail: Rail,
    pub phase: Phase,
    pub parent: u16,
    pub parent_port: crate::link::Side,
    pub child_port: crate::link::Side,
    pub child: u16,
    pub binding: u32,
    pub continuous_ma: u16,
    pub peak_ma: u16,
    pub peak_ms: u16,
    pub min_mv: u16,
    pub ramp_ms: u16,
    pub ttl_ms: u16,
    pub measured_mv: u16,
    pub measured_ma: u16,
}
impl Record {
    pub fn encode(self) -> [u8; 32] {
        let mut b = [0; 32];
        b[..4].copy_from_slice(&self.id.to_le_bytes());
        b[4] = self.rail as u8;
        b[5] = self.phase as u8;
        b[6..8].copy_from_slice(&self.parent.to_le_bytes());
        b[8] = self.parent_port as u8;
        b[9] = self.child_port as u8;
        b[10..12].copy_from_slice(&self.child.to_le_bytes());
        b[12..16].copy_from_slice(&self.binding.to_le_bytes());
        for (pair, x) in b[16..].as_chunks_mut::<2>().0.iter_mut().zip([
            self.continuous_ma,
            self.peak_ma,
            self.peak_ms,
            self.min_mv,
            self.ramp_ms,
            self.ttl_ms,
            self.measured_mv,
            self.measured_ma,
        ]) {
            *pair = x.to_le_bytes();
        }
        b
    }
    pub fn decode(b: &[u8]) -> Result<Self, WireError> {
        if b.len() != 32 {
            return Err(WireError::Length);
        }
        let u = |i| le16(&b[i..]);
        let r = Self {
            id: le32(b),
            rail: match b[4] {
                1 => Rail::Aux,
                2 => Rail::Main,
                _ => return Err(WireError::Value),
            },
            phase: *[
                Phase::Request,
                Phase::Prepare,
                Phase::Source,
                Phase::Good,
                Phase::Revoked,
            ]
            .get(usize::from(b[5]))
            .ok_or(WireError::Value)?,
            parent: u(6),
            parent_port: b[8].try_into()?,
            child_port: b[9].try_into()?,
            child: u(10),
            binding: le32(&b[12..]),
            continuous_ma: u(16),
            peak_ma: u(18),
            peak_ms: u(20),
            min_mv: u(22),
            ramp_ms: u(24),
            ttl_ms: u(26),
            measured_mv: u(28),
            measured_ma: u(30),
        };
        if r.parent_port.opposite() != r.child_port
            || !(1..0xfffe).contains(&r.parent)
            || !(2..0xfffe).contains(&r.child)
            || r.parent == r.child
            || r.binding == 0
            || (r.id == 0 && r.phase != Phase::Request)
            || r.continuous_ma == 0
            || r.continuous_ma > r.peak_ma
            || r.ttl_ms == 0
        {
            return Err(WireError::Value);
        }
        Ok(r)
    }
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Renewal {
    pub id: u32,
    pub remaining_ms: u16,
    pub seq: u32,
}
impl Renewal {
    pub fn decode(d: &[u8]) -> Result<Self, WireError> {
        if d.len() != 10 {
            return Err(WireError::Length);
        }
        let r = Self {
            id: le32(d),
            remaining_ms: le16(&d[4..]),
            seq: le32(&d[6..]),
        };
        if r.id == 0 || r.remaining_ms == 0 || r.seq == 0 {
            return Err(WireError::Value);
        }
        Ok(r)
    }
    pub fn encode(self) -> [u8; 10] {
        let mut d = [0; 10];
        d[..4].copy_from_slice(&self.id.to_le_bytes());
        d[4..6].copy_from_slice(&self.remaining_ms.to_le_bytes());
        d[6..].copy_from_slice(&self.seq.to_le_bytes());
        d
    }
    pub fn forward(mut self, queued_ms: u16, max_hop_ms: Option<u16>) -> Result<Self, WireError> {
        let budget = max_hop_ms
            .filter(|&v| v > 0)
            .and_then(|v| v.checked_add(queued_ms))
            .ok_or(WireError::Value)?;
        self.remaining_ms = self
            .remaining_ms
            .checked_sub(budget)
            .filter(|&v| v > 0)
            .ok_or(WireError::Value)?;
        Ok(self)
    }
}
