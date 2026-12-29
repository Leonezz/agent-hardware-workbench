//! 用本地白名单解释 F24 身份。EEPROM 仅描述器件，不是可信的指令源。
//! CRC 用来发现损坏；无法认证接入者，也不能替代外部限流和独立互锁。
use g1_wire::{Status, crc32};
fn valid(uid: &[u8; 16]) -> bool {
    *uid != [0; 16] && *uid != [255; 16]
}
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct IoCard {
    uid: [u8; 16],
}
impl IoCard {
    pub const PROFILE: u16 = 0x1101;
    pub const MAX_MA: u16 = 240;
    pub const STEADY_MA: u16 = 180;
    pub const PEAK_MS: u16 = 20;
    pub fn uid(self) -> [u8; 16] {
        self.uid
    }
    pub fn new(uid: [u8; 16]) -> Result<Self, Status> {
        if valid(&uid) {
            Ok(Self { uid })
        } else {
            Err(Status::Range)
        }
    }
    pub fn record(self) -> [u8; 64] {
        let mut raw = [0; 64];
        raw[..4].copy_from_slice(b"FID1");
        raw[4..8].copy_from_slice(&[1, 64, 1, 1]);
        for (word, n) in
            raw[8..16]
                .as_chunks_mut::<2>()
                .0
                .iter_mut()
                .zip([0x0104u16, 0x0021, 1, Self::PROFILE])
        {
            *word = n.to_le_bytes();
        }
        raw[16..32].copy_from_slice(&self.uid);
        for (word, n) in raw[32..44].as_chunks_mut::<2>().0.iter_mut().zip([
            3u16,
            Self::STEADY_MA,
            Self::MAX_MA,
            0,
            0,
            Self::PEAK_MS,
        ]) {
            *word = n.to_le_bytes();
        }
        raw[44..48].copy_from_slice(&0x47u32.to_le_bytes());
        raw[48..52].copy_from_slice(&[1, 0, 1, 0]);
        let checksum = crc32(&raw);
        raw[60..64].copy_from_slice(&checksum.to_le_bytes());
        raw
    }
    pub fn parse(raw: &[u8; 64]) -> Result<Self, Status> {
        let mut data = *raw;
        data[60..64].fill(0);
        if raw[60..64] != crc32(&data).to_le_bytes() {
            return Err(Status::BadFormat);
        }
        let mut uid = [0; 16];
        uid.copy_from_slice(&raw[16..32]);
        let card = Self::new(uid)?;
        if card.record() != *raw {
            return Err(Status::Unsupported);
        }
        Ok(card)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BaseId {
    Eeprom([u8; 16]),
    Silicon([u8; 16]),
}
impl BaseId {
    pub fn read(record: Option<&[u8; 32]>, silicon: [u8; 12]) -> Result<Self, Status> {
        if let Some(raw) = record {
            let mut uid = [0; 16];
            uid.copy_from_slice(&raw[4..20]);
            if &raw[..4] == b"BID1"
                && valid(&uid)
                && raw[20..28] == [1, 0, 0, 0, 0, 0, 0, 0]
                && crc32(&raw[..28]).to_le_bytes() == raw[28..32]
            {
                return Ok(Self::Eeprom(uid));
            }
        }
        if silicon == [0; 12] || silicon == [255; 12] {
            return Err(Status::Fault);
        }
        let mut uid = [0; 16];
        uid[..4].copy_from_slice(b"CH32");
        uid[4..].copy_from_slice(&silicon);
        Ok(Self::Silicon(uid))
    }
    pub fn uid(self) -> [u8; 16] {
        match self {
            Self::Silicon(v) | Self::Eeprom(v) => v,
        }
    }
    pub fn record(uid: [u8; 16]) -> Result<[u8; 32], Status> {
        if !valid(&uid) {
            return Err(Status::Range);
        }
        let mut raw = [0; 32];
        raw[..4].copy_from_slice(b"BID1");
        raw[4..20].copy_from_slice(&uid);
        raw[20] = 1;
        let crc = crc32(&raw[..28]);
        raw[28..].copy_from_slice(&crc.to_le_bytes());
        Ok(raw)
    }
}
