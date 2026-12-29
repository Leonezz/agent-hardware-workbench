//! Host-only fixtures. There is no signing key in the simulator. It starts
//! with a pinned synthetic v1 image and runs the same updater as the target.
use crate::{
    node::{Card, Identity, Node},
    update::{
        self, APP_START, Error, JOURNAL, PAGE, Result, SECTOR, SLOT_STRIDE, Storage, Trust, Updater,
    },
};
use g1_wire::{
    Frame,
    ota::{BOARD_ID, MAX_IMAGE, Manifest},
};
use sha2::{Digest, Sha256};
use std::{vec, vec::Vec};

const FIXTURE: &[u8] = b"virtual G1 / bootstrapped immutable factory image / 1";
pub(crate) fn factory() -> Manifest {
    Manifest::new(
        BOARD_ID,
        1,
        FIXTURE.len() as u32,
        Sha256::digest(FIXTURE).into(),
        [0; 64],
    )
}

/// NOR and internal flash with geometry checks, one-way NOR programming,
/// and an optional power cut partway through a modifying operation.
#[derive(Clone)]
pub struct Memory {
    pub nor: Vec<u8>,
    pub internal: Vec<u8>,
    pub writes: usize,
    pub cut: Option<usize>,
    pub promotion_allowed: bool,
}
impl Memory {
    pub fn with_factory(m: Manifest, image: &[u8]) -> Self {
        assert_eq!(image.len(), m.image_len as usize);
        assert!(image.len() <= MAX_IMAGE);
        let mut nor = vec![0xff; 2 * SLOT_STRIDE as usize];
        let mut internal = vec![0xff; 256 * 1024];
        nor[..image.len()].copy_from_slice(image);
        let start = APP_START as usize;
        internal[start..start + image.len()].copy_from_slice(image);
        let offset = JOURNAL[1] as usize;
        internal[offset..offset + PAGE].copy_from_slice(&update::factory_record(m));
        Self {
            nor,
            internal,
            writes: 0,
            cut: None,
            promotion_allowed: true,
        }
    }
    fn interrupted(&mut self) -> bool {
        let interrupted = self.cut == Some(self.writes);
        self.writes += 1;
        interrupted
    }
    fn range(offset: u32, len: usize) -> Result<core::ops::Range<usize>> {
        let from = offset as usize;
        Ok(from..from.checked_add(len).ok_or(Error::Io)?)
    }
}
impl Storage for Memory {
    fn check_promotion(&mut self) -> Result<()> {
        self.promotion_allowed.then_some(()).ok_or(Error::Interlock)
    }
    fn nor_read(&mut self, offset: u32, out: &mut [u8]) -> Result<()> {
        out.copy_from_slice(
            self.nor
                .get(Self::range(offset, out.len())?)
                .ok_or(Error::Io)?,
        );
        Ok(())
    }
    fn nor_erase_sector(&mut self, offset: u32) -> Result<()> {
        if !(offset as usize).is_multiple_of(SECTOR) {
            return Err(Error::Io);
        }
        let failed = self.interrupted();
        let n = if failed { SECTOR / 2 } else { SECTOR };
        self.nor
            .get_mut(Self::range(offset, n)?)
            .ok_or(Error::Io)?
            .fill(0xff);
        if failed { Err(Error::Io) } else { Ok(()) }
    }
    fn nor_write(&mut self, offset: u32, data: &[u8]) -> Result<()> {
        if data.is_empty() || offset as usize % PAGE + data.len() > PAGE {
            return Err(Error::Io);
        }
        let failed = self.interrupted();
        let n = if failed { data.len() / 2 } else { data.len() };
        let write = self.nor.get_mut(Self::range(offset, n)?).ok_or(Error::Io)?;
        for (old, &v) in write.iter_mut().zip(data) {
            if *old & v != v {
                return Err(Error::Io);
            }
            *old = v;
        }
        if failed { Err(Error::Io) } else { Ok(()) }
    }
    fn internal_read(&mut self, offset: u32, out: &mut [u8]) -> Result<()> {
        out.copy_from_slice(
            self.internal
                .get(Self::range(offset, out.len())?)
                .ok_or(Error::Io)?,
        );
        Ok(())
    }
    fn replace_page(&mut self, offset: u32, data: &[u8; PAGE]) -> Result<()> {
        if !(offset as usize).is_multiple_of(PAGE)
            || (!JOURNAL.contains(&offset)
                && !(APP_START..APP_START + MAX_IMAGE as u32).contains(&offset))
        {
            return Err(Error::Io);
        }
        let failed = self.interrupted();
        let page = self
            .internal
            .get_mut(Self::range(offset, PAGE)?)
            .ok_or(Error::Io)?;
        page.fill(0xff);
        let n = if failed { PAGE / 2 } else { PAGE };
        page[..n].copy_from_slice(&data[..n]);
        if failed { Err(Error::Io) } else { Ok(()) }
    }
}

pub struct SimNode {
    node: Node,
    store: Memory,
    key: [u8; 32],
    now: u64,
}
impl SimNode {
    pub fn new(
        addr: u16,
        binding: u32,
        session: u32,
        topology_rev: u32,
        public_key: [u8; 32],
    ) -> Self {
        let mut uid = [0; 16];
        uid[0] = 0x10;
        uid[14..].copy_from_slice(&addr.to_be_bytes());
        let id = Identity::new(addr, binding, session, topology_rev, uid)
            .expect("valid simulated network identity");
        let mut store = Memory::with_factory(factory(), FIXTURE);
        let node = Self::start(id, &mut store, public_key, 0);
        Self {
            node,
            store,
            key: public_key,
            now: 0,
        }
    }
    fn start(id: Identity, store: &mut Memory, key: [u8; 32], now: u64) -> Node {
        let trust = Trust::simulator(key);
        let provisioned = trust.is_ok();
        let updater = trust
            .and_then(|t| {
                update::boot(store, &t)?;
                Updater::load(store, t)
            })
            .ok();
        let failed = provisioned && updater.is_none();
        let card = match id.addr() {
            1 => Card::Core,
            2 => Card::Gpio,
            4 => Card::Light,
            _ => Card::Empty,
        };
        let mut node = Node::base(id, 1, updater, now).with_fixture(card);
        if failed {
            node.observe_interlocks(true, false, false);
        }
        node
    }
    pub fn node(&self) -> &Node {
        &self.node
    }
    pub fn binding(&self) -> u32 {
        self.node.identity().binding()
    }
    pub fn seq_floor(&self) -> u32 {
        self.node.seq_floor()
    }
    pub fn power_cycle(&mut self) {
        let old = self.node.identity();
        let id = Identity::new(
            old.addr(),
            old.binding()
                .checked_add(1)
                .expect("simulation needs a new session"),
            old.session(),
            old.topology_rev(),
            *old.uid(),
        )
        .expect("valid simulated reboot");
        self.node = Self::start(id, &mut self.store, self.key, self.now);
    }
    pub fn tick(&mut self, now_ms: u64) {
        self.now = now_ms;
        self.node.tick(now_ms);
        self.node.sample_fixture(now_ms);
        if self.node.reset_requested() {
            self.power_cycle();
        }
    }
    pub fn exchange(&mut self, req: &Frame, now_ms: u64) -> Option<Frame> {
        self.tick(now_ms);
        let answer = self.node.exchange(&mut self.store, req, now_ms);
        if self.node.reset_requested() {
            self.power_cycle();
        }
        answer
    }
}
