//! NB v1. Multi-byte fields are little-endian. No allocation is needed on a link.
#![no_std]
#![forbid(unsafe_code)]

mod frame;
pub use frame::*;
pub mod link;
pub mod ota;
pub mod power;

/// GET board.fault_bits 使用的位图。仅允许维护人员清除已消失的供电或健康故障。
pub mod fault {
    pub const STOPPED: u32 = 1;
    pub const BOARD_FAULT: u32 = 2;
    pub const UNHEALTHY: u32 = 4;
    pub const CLOCK_FAULT: u32 = 8;
    pub const UPDATE_FAULT: u32 = 16;
    pub const CLEARABLE: u32 = BOARD_FAULT | UNHEALTHY;
}

pub mod opcode {
    pub const DISCOVER: u16 = 1;
    pub const DESCRIBE: u16 = 2;
    pub const GET: u16 = 3;
    pub const SET: u16 = 4;
    pub const CALL: u16 = 5;
    pub const SUBSCRIBE: u16 = 6;
    pub const STREAM: u16 = 7;
    pub const READ: u16 = 8;
    pub const WRITE: u16 = 9;
    pub const STOP: u16 = 10;
    pub const RESET: u16 = 11;
    pub const OTA_BEGIN: u16 = 0x7001;
    pub const OTA_CHUNK: u16 = 0x7002;
    pub const OTA_FINISH: u16 = 0x7003;
    pub const OTA_REBOOT: u16 = 0x7004;
    pub const OTA_CONFIRM: u16 = 0x7005;
    pub const OTA_ABORT: u16 = 0x7006;
    pub const OTA_STATUS: u16 = 0x7007;
    pub const OTA_MANIFEST: u16 = 0x7008;
    /// 可能涉及完整镜像验签、哈希或 NOR 擦写。中止和重启不占用长维护窗口。
    pub const fn long_ota(op: u16) -> bool {
        matches!(op, OTA_BEGIN | OTA_CHUNK | OTA_FINISH | OTA_CONFIRM)
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
#[repr(u16)]
pub enum Status {
    Ok = 0,
    Pending = 1,
    Unsupported = 2,
    Range = 3,
    Busy = 4,
    NoBudget = 5,
    Stale = 6,
    NoRoute = 7,
    Inhibited = 8,
    Fault = 9,
    Uncertain = 10,
    Conflict = 11,
    BadFormat = 12,
}
impl TryFrom<u16> for Status {
    type Error = WireError;
    fn try_from(value: u16) -> Result<Self, Self::Error> {
        use Status::*;
        const ALL: [Status; 13] = [
            Ok,
            Pending,
            Unsupported,
            Range,
            Busy,
            NoBudget,
            Stale,
            NoRoute,
            Inhibited,
            Fault,
            Uncertain,
            Conflict,
            BadFormat,
        ];
        ALL.get(usize::from(value)).copied().ok_or(WireError::Value)
    }
}

/// CRC-32/ISO-HDLC, compatible with a single zlib.crc32 call.
pub fn crc32(bytes: &[u8]) -> u32 {
    let mut crc = Crc32::new();
    crc.update(bytes);
    crc.finish()
}

#[derive(Clone, Copy, Debug)]
pub struct Crc32(u32);
impl Default for Crc32 {
    fn default() -> Self {
        Self::new()
    }
}
impl Crc32 {
    pub const fn new() -> Self {
        Self(!0u32)
    }
    pub fn update(&mut self, bytes: &[u8]) {
        for &v in bytes {
            self.0 ^= u32::from(v);
            for _ in 0..8 {
                self.0 = (self.0 >> 1) ^ (0xedb88320 & 0u32.wrapping_sub(self.0 & 1));
            }
        }
    }
    pub const fn finish(self) -> u32 {
        !self.0
    }
}

fn le16(slice: &[u8]) -> u16 {
    u16::from_le_bytes([slice[0], slice[1]])
}
fn le32(slice: &[u8]) -> u32 {
    u32::from_le_bytes([slice[0], slice[1], slice[2], slice[3]])
}
