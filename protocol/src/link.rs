//! NB v1 只在相邻端口交换的消息。管理帧不会由主机 CDC 透传。
use crate::{Frame, Header, Kind, Status, WireError, le16, le32};

pub const PEER: u16 = 0xfffe;
pub const ALL: u16 = 0xffff;
pub const HELLO: u16 = 1;
pub const ADOPT: u16 = 2;
pub const ACK: u16 = 3;
pub const KEEPALIVE: u16 = 4;
pub const RATE: u16 = 5;
/// 只保留控制面地址，不延长驱动、RUN、供电或 FPGA 租期。
pub const MAINTENANCE: u8 = 5;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct KeepAlive {
    pub boot: u64,
    pub state: u8,
    pub fault: u16,
}
impl KeepAlive {
    pub fn encode(self) -> [u8; 11] {
        let mut out = [0; 11];
        out[..8].copy_from_slice(&self.boot.to_le_bytes());
        out[8] = self.state;
        out[9..].copy_from_slice(&self.fault.to_le_bytes());
        out
    }
    pub fn decode(bytes: &[u8]) -> Result<Self, WireError> {
        let b: &[u8; 11] = bytes.try_into().map_err(|_| WireError::Length)?;
        let boot = u64::from_le_bytes(b[..8].try_into().unwrap());
        if boot == 0 {
            return Err(WireError::Value);
        }
        Ok(Self {
            boot,
            state: b[8],
            fault: le16(&b[9..]),
        })
    }
}

#[repr(u8)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Side {
    North,
    East,
    South,
    West,
}
impl Side {
    pub const ALL: [Self; 4] = [Self::North, Self::East, Self::South, Self::West];
    pub const fn opposite(self) -> Self {
        Self::ALL[(self as usize + 2) % 4]
    }
    pub const fn bit(self) -> u8 {
        1 << (self as u8)
    }
    pub const fn name(self) -> &'static str {
        ["N", "E", "S", "W"][self as usize]
    }
}
impl TryFrom<u8> for Side {
    type Error = WireError;
    fn try_from(value: u8) -> Result<Self, Self::Error> {
        Self::ALL
            .get(usize::from(value))
            .copied()
            .ok_or(WireError::Value)
    }
}
#[repr(u8)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Role {
    Off,
    Listen,
    Probe,
    Parent,
    Child,
    Standby,
}
impl TryFrom<u8> for Role {
    type Error = WireError;
    fn try_from(value: u8) -> Result<Self, Self::Error> {
        use Role::*;
        [Off, Listen, Probe, Parent, Child, Standby]
            .get(usize::from(value))
            .copied()
            .ok_or(WireError::Value)
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Hello {
    pub uid: [u8; 16],
    pub boot: u64,
    pub port: Side,
    pub parent: Option<Side>,
    pub root: [u8; 16],
    pub versions: u16,
    pub rates: u8,
    pub role: Role,
}
fn valid_uid(uid: [u8; 16]) -> bool {
    uid != [0; 16] && uid != [255; 16]
}
impl Hello {
    pub fn decode(d: &[u8]) -> Result<Self, WireError> {
        let d: &[u8; 48] = d.try_into().map_err(|_| WireError::Length)?;
        if d[24] != d[25] || d[26] != 0 {
            return Err(WireError::Value);
        }
        let mut uid = [0; 16];
        uid.copy_from_slice(&d[..16]);
        let mut root = [0; 16];
        root.copy_from_slice(&d[28..44]);
        let h = Self {
            uid,
            boot: u64::from_le_bytes(d[16..24].try_into().unwrap()),
            port: d[24].try_into()?,
            parent: if d[27] == 255 {
                None
            } else {
                Some(d[27].try_into()?)
            },
            root,
            versions: le16(&d[44..]),
            rates: d[46],
            role: d[47].try_into()?,
        };
        if !valid_uid(uid)
            || root == [255; 16]
            || h.boot == 0
            || h.versions & 1 == 0
            || h.rates & 1 == 0
            || h.rates & !7 != 0
        {
            return Err(WireError::Value);
        }
        Ok(h)
    }
    pub fn encode(self) -> [u8; 48] {
        let mut d = [0; 48];
        d[..16].copy_from_slice(&self.uid);
        d[16..24].copy_from_slice(&self.boot.to_le_bytes());
        d[24] = self.port as u8;
        d[25] = d[24];
        d[27] = self.parent.map_or(255, |p| p as u8);
        d[28..44].copy_from_slice(&self.root);
        d[44..46].copy_from_slice(&self.versions.to_le_bytes());
        d[46] = self.rates;
        d[47] = self.role as u8;
        d
    }
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Adopt {
    pub uid: [u8; 16],
    pub boot: u64,
    pub addr: u16,
    pub binding: u32,
    pub parent_addr: u16,
    pub parent_port: Side,
    pub child_port: Side,
}
impl Adopt {
    pub fn decode(d: &[u8]) -> Result<Self, WireError> {
        let d: &[u8; 34] = d.try_into().map_err(|_| WireError::Length)?;
        let mut uid = [0; 16];
        uid.copy_from_slice(&d[..16]);
        let a = Self {
            uid,
            boot: u64::from_le_bytes(d[16..24].try_into().unwrap()),
            addr: le16(&d[24..]),
            binding: le32(&d[26..]),
            parent_addr: le16(&d[30..]),
            parent_port: d[32].try_into()?,
            child_port: d[33].try_into()?,
        };
        if !valid_uid(a.uid)
            || a.boot == 0
            || a.binding == 0
            || !(2..PEER).contains(&a.addr)
            || !(1..PEER).contains(&a.parent_addr)
            || a.addr == a.parent_addr
            || a.parent_port.opposite() != a.child_port
        {
            return Err(WireError::Value);
        }
        Ok(a)
    }
    pub fn encode(self) -> [u8; 34] {
        let mut d = [0; 34];
        d[..16].copy_from_slice(&self.uid);
        d[16..24].copy_from_slice(&self.boot.to_le_bytes());
        d[24..26].copy_from_slice(&self.addr.to_le_bytes());
        d[26..30].copy_from_slice(&self.binding.to_le_bytes());
        d[30..32].copy_from_slice(&self.parent_addr.to_le_bytes());
        d[32] = self.parent_port as u8;
        d[33] = self.child_port as u8;
        d
    }
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Ack {
    pub operation: u16,
    pub status: Status,
    pub detail: u32,
}
impl Ack {
    pub fn decode(d: &[u8]) -> Result<Self, WireError> {
        if d.len() != 8 {
            return Err(WireError::Length);
        }
        Ok(Self {
            operation: le16(d),
            status: le16(&d[2..]).try_into()?,
            detail: le32(&d[4..]),
        })
    }
    pub fn encode(self) -> [u8; 8] {
        let mut d = [0; 8];
        d[..2].copy_from_slice(&self.operation.to_le_bytes());
        d[2..4].copy_from_slice(&(self.status as u16).to_le_bytes());
        d[4..].copy_from_slice(&self.detail.to_le_bytes());
        d
    }
}
pub fn local(h: Header, op: u16, body: &[u8]) -> Result<Frame, WireError> {
    Frame::new(
        Header {
            kind: Kind::Link,
            hops: 1,
            flags: 0,
            dst: PEER,
            endpoint: 0,
            opcode: op,
            ..h
        },
        body,
    )
}
