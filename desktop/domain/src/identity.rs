use serde::{Deserialize, Serialize};
use std::{
    fmt,
    num::{NonZeroU16, NonZeroU32},
};
use thiserror::Error;

#[derive(Debug, Clone, Copy, Error, PartialEq, Eq)]
pub enum IdentityError {
    #[error("地址 {0} 不能用于已枚举节点")]
    Address(u16),
    #[error("硬件 ID 必须是 32 个十六进制字符，不能全为 0 或 F")]
    Uid,
}

/// Never a broadcast, a neighbour-only destination or an unassigned address.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Deserialize, Serialize)]
#[serde(try_from = "u16", into = "u16")]
pub struct Address(NonZeroU16);

impl Address {
    pub const ROOT: Self = Self(NonZeroU16::MIN);

    pub const fn get(self) -> u16 {
        self.0.get()
    }
}

impl TryFrom<u16> for Address {
    type Error = IdentityError;

    fn try_from(value: u16) -> Result<Self, Self::Error> {
        NonZeroU16::new(value)
            .filter(|v| v.get() <= 0xfffd)
            .map(Self)
            .ok_or(IdentityError::Address(value))
    }
}

impl From<Address> for u16 {
    fn from(value: Address) -> Self {
        value.get()
    }
}

impl fmt::Display for Address {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        fmt::Display::fmt(&self.0, f)
    }
}

macro_rules! generation {
    ($name:ident) => {
        #[derive(
            Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Deserialize, Serialize,
        )]
        #[serde(transparent)]
        pub struct $name(NonZeroU32);
        impl $name {
            pub fn new(n: u32) -> Option<Self> {
                NonZeroU32::new(n).map(Self)
            }
            pub const fn get(self) -> u32 {
                self.0.get()
            }
        }
    };
}

generation!(Session);
generation!(TopologyRev);
generation!(Binding);
generation!(CapabilityRev);

/// Physical identity is distinct from the short-lived address and incarnation.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Deserialize, Serialize)]
#[serde(try_from = "String", into = "String")]
pub struct Uid(u128);

impl Uid {
    /// UID bytes follow the order printed by DISCOVER, unlike LE integers.
    pub const fn bytes(self) -> [u8; 16] {
        self.0.to_be_bytes()
    }
}

impl TryFrom<String> for Uid {
    type Error = IdentityError;

    fn try_from(v: String) -> Result<Self, Self::Error> {
        if v.len() != 32 || !v.bytes().all(|b| b.is_ascii_hexdigit()) {
            return Err(IdentityError::Uid);
        }
        u128::from_str_radix(&v, 16)
            .ok()
            .filter(|v| *v != 0 && *v != u128::MAX)
            .map(Self)
            .ok_or(IdentityError::Uid)
    }
}
impl From<Uid> for String {
    fn from(x: Uid) -> String {
        x.to_string()
    }
}
impl fmt::Display for Uid {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{:032x}", self.0)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Deserialize, Serialize)]
pub struct Generation {
    pub session: Session,
    pub topology_rev: TopologyRev,
}

/// Every queued action captures the exact instance. Only a validated topology
/// can issue this handle, so a delayed command never silently retargets an address.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize)]
#[non_exhaustive]
pub struct Target {
    #[serde(flatten)]
    pub generation: Generation,
    pub addr: Address,
    pub binding: Binding,
    pub uid: Uid,
}

impl Target {
    pub fn same_board(self, other: Self) -> bool {
        self.uid == other.uid
    }
}
