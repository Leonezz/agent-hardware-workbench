use crate::{Address, Binding, CapabilityRev, Generation, Target, Uid};
use serde::{Deserialize, Serialize};
use std::collections::BTreeSet;
use thiserror::Error;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Error)]
pub enum RangeError {
    #[error("定位闪灯时长应为 1…5000 ms")]
    Pulse,
    #[error("积分时间须为 10…100 ms，步进 10 ms")]
    Integration,
    #[error("GPIO 编号须为 0…7")]
    Pin,
    #[error("电平只能是 0 或 1")]
    Level,
    #[error("灯带只有 60 位")]
    Guides,
}

macro_rules! constrained {
    ($name:ident, $base:ty, $variant:ident, $predicate:expr) => {
        #[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
        #[serde(transparent)]
        pub struct $name($base);
        impl $name {
            pub const fn get(self) -> $base {
                self.0
            }
        }
        impl TryFrom<$base> for $name {
            type Error = RangeError;
            fn try_from(x: $base) -> Result<Self, Self::Error> {
                if ($predicate)(x) {
                    Ok(Self(x))
                } else {
                    Err(RangeError::$variant)
                }
            }
        }
    };
}
constrained!(IdentifyMs, u16, Pulse, |x| (1..=5000).contains(&x));
constrained!(IntegrationMs, u16, Integration, |x: u16| (10..=100)
    .contains(&x)
    && x.is_multiple_of(10));
constrained!(Pin, u8, Pin, |x| x <= 7);
/// Serialized as exact hexadecimal, including for JSON clients with 53-bit numbers.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Guides(u64);
impl TryFrom<u64> for Guides {
    type Error = RangeError;
    fn try_from(value: u64) -> Result<Self, Self::Error> {
        if value >> 60 != 0 {
            return Err(RangeError::Guides);
        }
        Ok(Self(value))
    }
}
impl Serialize for Guides {
    fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.serialize_str(&format!("0x{:015x}", self.0))
    }
}

impl Guides {
    pub const OFF: Self = Self(0);
    pub const fn get(self) -> u64 {
        self.0
    }
    pub fn toggled(self, position: u8) -> Result<Self, RangeError> {
        if position >= 60 {
            return Err(RangeError::Guides);
        }
        Ok(Self(self.0 ^ (1u64 << position)))
    }
}

impl Pin {
    pub const fn endpoint(self) -> u16 {
        256 + self.0 as u16
    }
    pub fn all() -> impl Iterator<Item = Self> {
        (0..8).map(Self)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[repr(u8)]
pub enum Level {
    Low = 0,
    High = 1,
}
impl TryFrom<u8> for Level {
    type Error = RangeError;
    fn try_from(x: u8) -> Result<Self, Self::Error> {
        match x {
            0 => Ok(Self::Low),
            1 => Ok(Self::High),
            _ => Err(RangeError::Level),
        }
    }
}
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[repr(u8)]
pub enum Mode {
    HighImpedance = 0,
    Input = 1,
    OpenDrain = 2,
}
/// Never conflate the commanded transistor state with sampled pin voltage.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[repr(u8)]
pub enum Drive {
    PullLow = 0,
    Release = 1,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub enum BoardState {
    Booting,
    Management,
    Ready,
    Driving,
    Fault,
    Unknown(u8),
}
impl From<u8> for BoardState {
    fn from(n: u8) -> Self {
        match n {
            0 => Self::Booting,
            1 => Self::Management,
            2 => Self::Ready,
            3 => Self::Driving,
            4 => Self::Fault,
            _ => Self::Unknown(n),
        }
    }
}
impl BoardState {
    pub fn label(self) -> &'static str {
        match self {
            Self::Booting => "启动中",
            Self::Management => "管理就绪",
            Self::Ready => "功能就绪",
            Self::Driving => "输出中",
            Self::Fault => "故障锁存",
            Self::Unknown(_) => "未知状态",
        }
    }
    pub fn operable(self) -> bool {
        matches!(self, Self::Ready | Self::Driving)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Card {
    Core,
    Gpio,
    Empty,
    Light,
    #[serde(other)]
    Unknown,
}

impl Card {
    pub fn label(self) -> &'static str {
        match self {
            Self::Core => "主控",
            Self::Gpio => "数字 I/O",
            Self::Light => "光照传感器",
            Self::Empty => "空载底板",
            Self::Unknown => "未识别模块",
        }
    }
    pub fn code(self) -> &'static str {
        match self {
            Self::Core => "CORE",
            Self::Gpio => "IO",
            Self::Light => "LIGHT",
            Self::Empty => "BASE",
            Self::Unknown => "UNKNOWN",
        }
    }
}

/// Closed set of allowed side-effects. No client can submit a raw management frame.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Action {
    Stop,
    Identify(IdentifyMs),
    SetIntegration(IntegrationMs),
    SetMode(Pin, Mode),
    SetDrive(Pin, Drive),
    SetGuides(Guides),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub enum Source {
    Unknown,
    Controller,
    Requested,
    Register,
    Measured,
    Derived,
}
impl Source {
    pub fn from_code(v: u8) -> Self {
        match v & 0x7f {
            1 => Self::Controller,
            2 => Self::Requested,
            3 => Self::Register,
            4 => Self::Measured,
            5 => Self::Derived,
            _ => Self::Unknown,
        }
    }
    pub fn label(self) -> &'static str {
        match self {
            Self::Controller => "控制器",
            Self::Requested => "请求值",
            Self::Register => "寄存器",
            Self::Measured => "测量",
            Self::Derived => "推导",
            Self::Unknown => "未知",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct Reading<T> {
    pub value: T,
    pub source: Source,
    pub stale: bool,
    pub age_us: Option<u32>,
    pub tick_us: Option<u64>,
}
impl<T> Reading<T> {
    pub fn map<U>(self, f: impl FnOnce(T) -> U) -> Reading<U> {
        Reading {
            value: f(self.value),
            source: self.source,
            stale: self.stale,
            age_us: self.age_us,
            tick_us: self.tick_us,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(transparent)]
pub struct MilliVolts(pub u16);
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(transparent)]
pub struct MilliAmps(pub u16);
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(transparent)]
pub struct MilliLux(pub u32);
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(transparent)]
pub struct MicroAmps(pub i32);

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "snake_case")]
pub enum IdentitySource {
    Bid1,
    SiliconFallback,
    Simulation,
    #[default]
    #[serde(other)]
    Unknown,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Property {
    pub id: u16,
    pub name: String,
    #[serde(rename = "type")]
    pub wire_type: String,
    pub access: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub unit: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub bits: Option<u8>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub source: Option<String>,
    #[serde(default)]
    pub required: Vec<String>,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Command {
    pub id: u16,
    pub name: String,
    #[serde(default)]
    pub required: Vec<String>,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Endpoint {
    pub id: u16,
    pub name: String,
    pub class: String,
    #[serde(default)]
    pub available: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub drive: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub zero: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub one: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub lease_ms: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub on_stop: Option<String>,
    #[serde(default)]
    pub properties: Vec<Property>,
    #[serde(default)]
    pub commands: Vec<Command>,
    #[serde(default)]
    pub required: Vec<String>,
}

/// Only known wire types, explicitly declared operations, and matching target
/// identities may be promoted to typed actions. A missing flag is not a grant.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Profile {
    pub schema: [u16; 2],
    #[serde(flatten)]
    pub generation: Generation,
    pub addr: Address,
    pub binding: Binding,
    pub base_uid: Uid,
    pub card_uid: Option<Uid>,
    #[serde(default)]
    pub id_source: IdentitySource,
    #[serde(default)]
    pub bench_io: bool,
    #[serde(default)]
    pub slot_profile: u16,
    #[serde(default)]
    pub slot_uid: Option<Uid>,
    pub caps_rev: CapabilityRev,
    pub board_id: u32,
    pub firmware: u32,
    pub card: Card,
    #[serde(default)]
    pub ota: bool,
    pub endpoints: Vec<Endpoint>,
    #[serde(default)]
    pub required: Vec<String>,
}

impl Profile {
    pub const IO8_PROFILE: u16 = 0x1101;
    /// A populated but inhibited slot still has a faceplate. The electrical
    /// capability checks must continue to use the *active* card and endpoints.
    pub fn fitted_card(&self) -> Card {
        if self.card == Card::Empty
            && self.slot_uid.is_some()
            && self.slot_profile == Self::IO8_PROFILE
        {
            Card::Gpio
        } else {
            self.card
        }
    }
    pub fn matches(&self, t: Target) -> bool {
        self.generation == t.generation
            && self.addr == t.addr
            && self.binding == t.binding
            && self.base_uid == t.uid
    }
    pub fn unique_endpoints(&self) -> bool {
        let mut ids = BTreeSet::new();
        self.endpoints.iter().all(|ep| {
            let mut props = BTreeSet::new();
            let mut commands = BTreeSet::new();
            ids.insert(ep.id)
                && ep.properties.iter().all(|p| props.insert(p.id))
                && ep.commands.iter().all(|c| commands.insert(c.id))
        })
    }
    pub fn compatible(&self) -> bool {
        self.schema[0] == 1 && self.required.is_empty()
    }
    pub fn endpoint(&self, id: u16) -> Option<&Endpoint> {
        self.endpoints
            .iter()
            .find(|e| e.id == id && e.available && e.required.is_empty())
    }
    fn property(&self, ep: u16, key: u16, ty: &str) -> Option<&Property> {
        self.endpoint(ep)?
            .properties
            .iter()
            .find(|p| p.id == key && p.wire_type == ty && p.required.is_empty())
    }
    pub fn readable(&self, ep: u16, key: u16, ty: &str) -> bool {
        (self.compatible() || ep == 1)
            && self
                .property(ep, key, ty)
                .is_some_and(|p| matches!(p.access.as_str(), "r" | "rw"))
    }
    fn writable(&self, ep: u16, key: u16, ty: &str, name: &str) -> bool {
        self.compatible()
            && self
                .property(ep, key, ty)
                .is_some_and(|p| p.access == "rw" && p.name == name)
    }
    fn open_drain(&self, pin: Pin) -> bool {
        self.card == Card::Gpio
            && self.endpoint(pin.endpoint()).is_some_and(|ep| {
                ep.class == "gpio"
                    && ep.drive.as_deref() == Some("open_drain")
                    && ep.one.as_deref() == Some("release")
                    && ep.zero.as_deref() == Some("sink")
                    && ep.on_stop.as_deref() == Some("high_z")
                    && ep.lease_ms == Some(300)
            })
    }
    pub fn supports(&self, a: Action) -> bool {
        match a {
            Action::Stop => true,
            Action::Identify(_) => {
                self.compatible()
                    && self.endpoint(1).is_some_and(|e| {
                        e.commands
                            .iter()
                            .any(|c| c.id == 1 && c.name == "identify" && c.required.is_empty())
                    })
            }
            Action::SetIntegration(_) => {
                self.card == Card::Light
                    && self.writable(256, 2, "u16", "integration")
                    && self
                        .endpoint(256)
                        .is_some_and(|ep| ep.class == "sensor.light")
                    && self
                        .property(256, 2, "u16")
                        .is_some_and(|p| p.unit.as_deref() == Some("ms"))
            }
            Action::SetMode(pin, _) => {
                self.open_drain(pin) && self.writable(pin.endpoint(), 1, "u8", "mode")
            }
            Action::SetDrive(pin, _) => {
                self.open_drain(pin) && self.writable(pin.endpoint(), 2, "u8", "level")
            }
            Action::SetGuides(_) => {
                self.card == Card::Gpio
                    && self.writable(264, 1, "u64", "mask")
                    && self
                        .endpoint(264)
                        .is_some_and(|ep| ep.class == "led" && ep.on_stop.as_deref() == Some("off"))
                    && self
                        .property(264, 1, "u64")
                        .is_some_and(|p| p.bits == Some(60))
            }
        }
    }
}

#[derive(Clone, Debug, Serialize, Default)]
pub struct Telemetry {
    pub state: Option<Reading<BoardState>>,
    pub faults: Option<Reading<u32>>,
    pub voltage_mv: Option<Reading<MilliVolts>>,
    pub current_ma: Option<Reading<MilliAmps>>,
    /// Per-edge readings in N, E, S, W order. Unavailable rails stay absent.
    pub rails: [EdgeRails; 4],
    pub illuminance_mlx: Option<Reading<MilliLux>>,
    pub exposure_ms: Option<Reading<IntegrationMs>>,
    pub pins: [PinState; 8],
    pub guides: Option<Reading<Guides>>,
}
#[derive(Clone, Copy, Debug, Serialize, Default)]
pub struct EdgeRails {
    pub main_mv: Option<Reading<MilliVolts>>,
    pub main_ua: Option<Reading<MicroAmps>>,
    pub aux_mv: Option<Reading<MilliVolts>>,
    pub aux_ua: Option<Reading<MicroAmps>>,
}
#[derive(Clone, Copy, Debug, Serialize, Default)]
pub struct PinState {
    pub mode: Option<Reading<Mode>>,
    pub level: Option<Reading<Level>>,
}
impl Telemetry {
    pub fn permits_control(&self) -> bool {
        self.state
            .is_some_and(|s| !s.stale && s.value.operable() && s.source == Source::Controller)
            && self
                .faults
                .is_some_and(|f| !f.stale && f.value == 0 && f.source == Source::Controller)
    }
}
