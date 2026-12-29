//! Power-loss-safe installs. The currently confirmed NOR slot is never erased
//! by a transfer. Two independent *internal* flash pages identify the running
//! slot and version floor. A partial write to the inactive page is ignored.
//!
//! Only the boot image calls `boot`. A reset before the Trial record is
//! durable resumes copying. A reset after that record restores the previous
//! image unless the running application first confirmed itself.
use ed25519_dalek::{Signature, VerifyingKey};
use g1_wire::{
    crc32,
    ota::{BOARD_ID, CHUNK_SIZE, MANIFEST_LEN, MAX_IMAGE, Manifest, Phase, Progress},
};
use sha2::{Digest, Sha256};

pub const PAGE: usize = 256;
pub const SECTOR: usize = 4096;
pub const SLOT_STRIDE: u32 = 0x40000;
pub const APP_START: u32 = 0x10000;
pub const JOURNAL: [u32; 2] = [0x3e000, 0x3f000];

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Error {
    Io,
    Interlock,
    InvalidJournal,
    BadBoard,
    BadKey,
    Signature,
    Hash,
    Size,
    Version,
    Offset,
    Conflict,
    WrongPhase,
    BootRequired,
    BadImage,
    GenerationExhausted,
}
pub type Result<T> = core::result::Result<T, Error>;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(u8)]
pub enum Slot {
    A = 0,
    B = 1,
}
impl Slot {
    pub const fn alternate(self) -> Self {
        match self {
            Self::A => Self::B,
            Self::B => Self::A,
        }
    }
    pub const fn start(self) -> u32 {
        self as u32 * SLOT_STRIDE
    }
}

/// All physical access lives at the board boundary. `replace_page` accepts
/// only the application and journal offsets listed above, never stage zero.
/// SPI writes never cross a NOR page or a 4 KiB sector.
pub trait Storage {
    fn nor_read(&mut self, offset: u32, out: &mut [u8]) -> Result<()>;
    fn nor_erase_sector(&mut self, offset: u32) -> Result<()>;
    fn nor_write(&mut self, offset: u32, data: &[u8]) -> Result<()>;
    fn internal_read(&mut self, offset: u32, out: &mut [u8]) -> Result<()>;
    fn replace_page(&mut self, offset: u32, data: &[u8; PAGE]) -> Result<()>;
    /// 长验签期间物理输入可能改变。只在首次写入升级/确认记录前重采样；
    /// 不把上一阶段的安全检查沿用到提交点，也不阻止撤销和原镜像恢复。
    fn check_promotion(&mut self) -> Result<()>;
    /// Only called after a bounded unit of work completes.
    fn progressed(&mut self) {}
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(u8)]
enum BootPhase {
    Stable = 0,
    Install = 1,
    Trial = 2,
}

#[derive(Clone, Copy)]
struct Record {
    generation: u32,
    active: Slot,
    state: BootPhase,
    confirmed: Manifest,
    pending: Option<Manifest>,
}

impl Record {
    fn encode(self) -> [u8; PAGE] {
        let mut bytes = [0u8; PAGE];
        bytes[..4].copy_from_slice(b"BJ01");
        bytes[4..8].copy_from_slice(&self.generation.to_le_bytes());
        bytes[8] = self.active as u8;
        bytes[9] = self.state as u8;
        bytes[12..12 + MANIFEST_LEN].copy_from_slice(&self.confirmed.encode());
        if let Some(m) = self.pending {
            bytes[124..236].copy_from_slice(&m.encode());
        }
        let crc = crc32(&bytes[..252]);
        bytes[252..].copy_from_slice(&crc.to_le_bytes());
        bytes
    }
    fn decode(bytes: &[u8; PAGE]) -> Option<Self> {
        if &bytes[..4] != b"BJ01"
            || bytes[10..12] != [0; 2]
            || bytes[236..252] != [0; 16]
            || crc32(&bytes[..252]).to_le_bytes() != bytes[252..]
        {
            return None;
        }
        let active = match bytes[8] {
            0 => Slot::A,
            1 => Slot::B,
            _ => return None,
        };
        let state = match bytes[9] {
            0 => BootPhase::Stable,
            1 => BootPhase::Install,
            2 => BootPhase::Trial,
            _ => return None,
        };
        let generation = u32::from_le_bytes(bytes[4..8].try_into().ok()?);
        if generation == 0 {
            return None;
        }
        let confirmed = Manifest::decode(&bytes[12..124]).ok()?;
        let pending = if state == BootPhase::Stable {
            if bytes[124..236] != [0; 112] {
                return None;
            }
            None
        } else {
            let m = Manifest::decode(&bytes[124..236]).ok()?;
            if m.version <= confirmed.version {
                return None;
            }
            Some(m)
        };
        Some(Self {
            generation,
            active,
            state,
            confirmed,
            pending,
        })
    }
    fn load<S: Storage>(store: &mut S) -> Result<Self> {
        let mut bytes = [0u8; PAGE];
        let mut newest = None;
        for (i, &offset) in JOURNAL.iter().enumerate() {
            store.internal_read(offset, &mut bytes)?;
            if let Some(r) = Self::decode(&bytes)
                && r.generation as usize % 2 == i
                && newest.is_none_or(|s: Self| s.generation < r.generation)
            {
                newest = Some(r);
            }
        }
        newest.ok_or(Error::InvalidJournal)
    }
    fn commit<S: Storage>(&mut self, store: &mut S, mut next: Self) -> Result<()> {
        next.generation = self
            .generation
            .checked_add(1)
            .ok_or(Error::GenerationExhausted)?;
        let offset = JOURNAL[next.generation as usize % 2];
        let bytes = next.encode();
        store.replace_page(offset, &bytes)?;
        let mut verify = [0u8; PAGE];
        store.internal_read(offset, &mut verify)?;
        if bytes != verify {
            return Err(Error::Io);
        }
        *self = next;
        Ok(())
    }
    fn stable(self) -> Self {
        Self {
            state: BootPhase::Stable,
            pending: None,
            ..self
        }
    }
}

/// Initial page for factory installation at `JOURNAL[1]`. Slot A must
/// contain the exact signed bytes. The bootloader verifies both before use.
pub fn factory_record(manifest: Manifest) -> [u8; PAGE] {
    Record {
        generation: 1,
        active: Slot::A,
        state: BootPhase::Stable,
        confirmed: manifest,
        pending: None,
    }
    .encode()
}

#[derive(Clone)]
pub struct Trust {
    key: VerifyingKey,
    #[cfg(feature = "sim")]
    sim_factory: bool,
}
impl Trust {
    pub fn new(key: [u8; 32]) -> Result<Self> {
        let key = VerifyingKey::from_bytes(&key).map_err(|_| Error::BadKey)?;
        if key.is_weak() {
            return Err(Error::BadKey);
        }
        Ok(Self {
            key,
            #[cfg(feature = "sim")]
            sim_factory: false,
        })
    }
    // The simulator starts with an immutable synthetic v1 image supplied
    // by the emulator, not a test signing key. No embedded build enables it.
    #[cfg(feature = "sim")]
    pub(crate) fn simulator(key: [u8; 32]) -> Result<Self> {
        let mut t = Self::new(key)?;
        t.sim_factory = true;
        Ok(t)
    }
    pub fn verify(&self, m: &Manifest) -> Result<()> {
        if m.board_id != BOARD_ID {
            return Err(Error::BadBoard);
        }
        if m.version == 0 {
            return Err(Error::Version);
        }
        if m.image_len == 0 || m.image_len as usize > MAX_IMAGE {
            return Err(Error::Size);
        }
        #[cfg(feature = "sim")]
        if self.sim_factory && *m == crate::sim::factory() {
            return Ok(());
        }
        self.key
            .verify_strict(&m.signing_bytes(), &Signature::from_bytes(&m.signature))
            .map_err(|_| Error::Signature)
    }
}
fn digest<S: Storage>(store: &mut S, slot: Option<Slot>, len: u32) -> Result<[u8; 32]> {
    if len == 0 || len as usize > MAX_IMAGE {
        return Err(Error::Size);
    }
    let mut hasher = Sha256::new();
    let mut page = [0u8; PAGE];
    for offset in (0..len).step_by(PAGE) {
        let payload = &mut page[..PAGE.min((len - offset) as usize)];
        if let Some(s) = slot {
            store.nor_read(s.start() + offset, payload)?;
        } else {
            store.internal_read(APP_START + offset, payload)?;
        }
        hasher.update(payload);
        store.progressed();
    }
    Ok(hasher.finalize().into())
}

/// 喂狗只跨过已完成的工作边界。单次签名验证、单次内部 Flash 操作若
/// 超过外部看门狗期限，应由硬件复位并走原有的恢复路径。
fn authenticate<S: Storage>(store: &mut S, trust: &Trust, m: &Manifest) -> Result<()> {
    store.progressed();
    trust.verify(m)?;
    store.progressed();
    Ok(())
}
fn verified_slot<S: Storage>(store: &mut S, trust: &Trust, slot: Slot, m: &Manifest) -> Result<()> {
    authenticate(store, trust, m)?;
    if digest(store, Some(slot), m.image_len)? != m.sha256 {
        return Err(Error::Hash);
    }
    Ok(())
}
fn install<S: Storage>(store: &mut S, slot: Slot, m: &Manifest) -> Result<()> {
    let mut old = [0u8; PAGE];
    for off in (0..MAX_IMAGE as u32).step_by(PAGE) {
        let mut new = [0xff; PAGE];
        let n = PAGE.min(m.image_len.saturating_sub(off) as usize);
        if n > 0 {
            store.nor_read(slot.start() + off, &mut new[..n])?;
        }
        store.internal_read(APP_START + off, &mut old)?;
        if new != old {
            store.replace_page(APP_START + off, &new)?;
            store.internal_read(APP_START + off, &mut old)?;
            if old != new {
                return Err(Error::BadImage);
            }
        }
        store.progressed();
    }
    if digest(store, None, m.image_len)? != m.sha256 {
        return Err(Error::BadImage);
    }
    Ok(())
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Boot {
    Confirmed(u32),
    Trial(u32),
    Reverted(u32),
}

/// Must run before jumping to the application. On any error, keep the
/// output gate off and remain in recovery. Never execute unverified flash.
pub fn boot<S: Storage>(store: &mut S, trust: &Trust) -> Result<Boot> {
    let mut record = Record::load(store)?;
    authenticate(store, trust, &record.confirmed)?;
    if record.state == BootPhase::Install {
        // If the backup was lost we cannot safely start a trial.
        verified_slot(store, trust, record.active, &record.confirmed)?;
        let pending = record.pending.ok_or(Error::InvalidJournal)?;
        let next = record.active.alternate();
        match verified_slot(store, trust, next, &pending) {
            Ok(()) => {
                install(store, next, &pending)?;
                let trial = Record {
                    state: BootPhase::Trial,
                    ..record
                };
                record.commit(store, trial)?;
                return Ok(Boot::Trial(pending.version));
            }
            Err(Error::Io) => return Err(Error::Io),
            Err(_) => {} // Revert below, including a partially copied image.
        }
    }
    if record.state != BootPhase::Stable
        || digest(store, None, record.confirmed.image_len)? != record.confirmed.sha256
    {
        verified_slot(store, trust, record.active, &record.confirmed)?;
        install(store, record.active, &record.confirmed)?;
    }
    if record.state != BootPhase::Stable {
        let stable = record.stable();
        record.commit(store, stable)?;
        return Ok(Boot::Reverted(record.confirmed.version));
    }
    Ok(Boot::Confirmed(record.confirmed.version))
}

/// Volatile transfer cursor. Interrupted, unsealed writes can never be
/// selected by the bootloader. Resume requires matching the whole manifest.
pub struct Updater {
    record: Record,
    trust: Trust,
    transfer: Option<(Manifest, u32)>,
    faulted: bool,
}

impl Updater {
    pub fn load<S: Storage>(store: &mut S, trust: Trust) -> Result<Self> {
        let record = Record::load(store)?;
        authenticate(store, &trust, &record.confirmed)?;
        if let Some(m) = record.pending {
            authenticate(store, &trust, &m)?;
        }
        let updater = Self {
            record,
            trust,
            transfer: None,
            faulted: false,
        };
        let running = updater.running()?;
        if digest(store, None, running.image_len)? != running.sha256 {
            return Err(Error::BootRequired);
        }
        Ok(updater)
    }
    fn running(&self) -> Result<Manifest> {
        if self.record.state == BootPhase::Trial {
            self.record.pending.ok_or(Error::InvalidJournal)
        } else {
            Ok(self.record.confirmed)
        }
    }
    pub fn progress(&self) -> Progress {
        let confirmed = self.record.confirmed.version;
        let phase = match self.record.state {
            BootPhase::Stable if self.transfer.is_some() => Phase::Receiving,
            BootPhase::Stable => Phase::Idle,
            BootPhase::Install => Phase::Ready,
            BootPhase::Trial => Phase::Trial,
        };
        let next_offset = self.transfer.map_or_else(
            || self.record.pending.map_or(0, |m| m.image_len),
            |(_, n)| n,
        );
        let candidate = self.manifest().map_or(0, |m| m.version);
        Progress {
            phase,
            next_offset,
            running: if phase == Phase::Trial {
                candidate
            } else {
                confirmed
            },
            confirmed,
            candidate,
        }
    }
    pub fn manifest(&self) -> Option<Manifest> {
        self.transfer.map(|(m, _)| m).or(self.record.pending)
    }
    pub fn faulted(&self) -> bool {
        self.faulted
    }
    fn healthy(&self) -> Result<()> {
        if self.faulted {
            Err(Error::BootRequired)
        } else {
            Ok(())
        }
    }
    pub fn begin<S: Storage>(&mut self, store: &mut S, m: Manifest) -> Result<()> {
        self.healthy()?;
        if self.record.state != BootPhase::Stable {
            return Err(Error::WrongPhase);
        }
        if let Some((current, _)) = self.transfer {
            return if current == m {
                Ok(())
            } else {
                Err(Error::Conflict)
            };
        }
        authenticate(store, &self.trust, &m)?;
        if m.version <= self.record.confirmed.version {
            return Err(Error::Version);
        }
        // Check the rollback copy while the device is healthy. No erase
        // happens on a malformed, stale, or incorrectly signed BEGIN.
        verified_slot(
            store,
            &self.trust,
            self.record.active,
            &self.record.confirmed,
        )?;
        self.transfer = Some((m, 0));
        Ok(())
    }
    pub fn write<S: Storage>(&mut self, store: &mut S, offset: u32, data: &[u8]) -> Result<()> {
        self.healthy()?;
        let (manifest, cursor) = self.transfer.ok_or(Error::WrongPhase)?;
        if data.is_empty() || data.len() > CHUNK_SIZE {
            return Err(Error::Size);
        }
        let end = offset.checked_add(data.len() as u32).ok_or(Error::Offset)?;
        if offset > cursor || end > manifest.image_len || (offset < cursor && end > cursor) {
            return Err(Error::Offset);
        }
        let base = self.record.active.alternate().start();
        let mut check = [0; CHUNK_SIZE];
        if offset < cursor {
            store.nor_read(base + offset, &mut check[..data.len()])?;
            return if &check[..data.len()] == data {
                Ok(())
            } else {
                Err(Error::Conflict)
            };
        }
        let mut i = 0;
        while i < data.len() {
            let pos = offset as usize + i;
            let n = (PAGE - pos % PAGE).min(data.len() - i);
            if pos.is_multiple_of(SECTOR) {
                store.nor_erase_sector(base + pos as u32)?;
            }
            store.nor_write(base + pos as u32, &data[i..i + n])?;
            store.progressed();
            i += n;
        }
        store.nor_read(base + offset, &mut check[..data.len()])?;
        if &check[..data.len()] != data {
            return Err(Error::Io);
        }
        self.transfer = Some((manifest, end));
        Ok(())
    }
    fn persist<S: Storage>(&mut self, store: &mut S, record: Record) -> Result<()> {
        // A failed readback may have happened after the write was durable.
        // Do not issue any further mutation against an ambiguous journal.
        self.faulted = true;
        self.record.commit(store, record)?;
        self.faulted = false;
        Ok(())
    }
    pub fn finish<S: Storage>(&mut self, store: &mut S) -> Result<()> {
        self.healthy()?;
        let (m, cursor) = self.transfer.ok_or(Error::WrongPhase)?;
        if cursor != m.image_len {
            return Err(Error::Size);
        }
        verified_slot(store, &self.trust, self.record.active.alternate(), &m)?;
        let next = Record {
            state: BootPhase::Install,
            pending: Some(m),
            ..self.record
        };
        store.check_promotion()?;
        self.persist(store, next)?;
        self.transfer = None;
        Ok(())
    }
    pub fn abort<S: Storage>(&mut self, store: &mut S) -> Result<()> {
        self.healthy()?;
        if self.record.state == BootPhase::Trial {
            return Err(Error::BootRequired);
        }
        if self.record.state == BootPhase::Install {
            self.persist(store, self.record.stable())?;
        }
        self.transfer = None;
        Ok(())
    }
    pub fn confirm<S: Storage>(&mut self, store: &mut S) -> Result<()> {
        self.healthy()?;
        if self.record.state != BootPhase::Trial {
            return Err(Error::WrongPhase);
        }
        let m = self.record.pending.ok_or(Error::InvalidJournal)?;
        let next = self.record.active.alternate();
        verified_slot(store, &self.trust, next, &m)?;
        if digest(store, None, m.image_len)? != m.sha256 {
            return Err(Error::BadImage);
        }
        store.check_promotion()?;
        self.persist(
            store,
            Record {
                confirmed: m,
                active: next,
                ..self.record.stable()
            },
        )?;
        // 确认成功应答前将已提高的版本下限同步到另一页，避免随后单页损坏
        // 让启动器再次读到旧的试运行记录。第二次写入掉电仍保有第一份确认。
        self.persist(store, self.record)
    }
}
