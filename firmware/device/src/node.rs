//! A single addressed node. No USB, flash register, GUI or OS types cross this boundary.
use crate::{
    descriptor,
    update::{Error as UpdateError, Storage, Updater},
};
use g1_wire::{
    Frame, Header, Kind, MAX_BODY, Status,
    opcode::*,
    ota::{Manifest, Phase, Progress},
};

const LEASE_MS: u64 = 300;
const TRIAL_MS: u64 = 30_000;
pub use g1_wire::fault::{BOARD_FAULT, CLEARABLE, CLOCK_FAULT, STOPPED, UNHEALTHY, UPDATE_FAULT};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum OtaWork {
    /// 可能占用外部 Flash 或对整份镜像验签。
    Maintenance,
    /// 从已验签的 Ready 进入试运行，故障时禁止。
    StartTrial,
    /// 丢弃候选或退出试运行。不能通过此分支启动候选、确认升级或解除故障。
    Retreat,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Card {
    Core,
    Empty,
    Gpio,
    Light,
}
impl Card {
    pub fn code(self) -> &'static str {
        match self {
            Self::Core => "core",
            Self::Gpio => "gpio",
            Self::Light => "light",
            Self::Empty => "empty",
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Identity {
    addr: u16,
    binding: u32,
    session: u32,
    topology_rev: u32,
    uid: [u8; 16],
}
impl Identity {
    pub fn new(
        addr: u16,
        binding: u32,
        session: u32,
        topology_rev: u32,
        uid: [u8; 16],
    ) -> Result<Self, Status> {
        if !(1..=0xfffd).contains(&addr)
            || binding == 0
            || session == 0
            || topology_rev == 0
            || uid == [0; 16]
            || uid == [0xff; 16]
        {
            return Err(Status::Range);
        }
        Ok(Self {
            addr,
            binding,
            session,
            topology_rev,
            uid,
        })
    }
    pub const fn addr(self) -> u16 {
        self.addr
    }
    pub const fn binding(self) -> u32 {
        self.binding
    }
    pub const fn session(self) -> u32 {
        self.session
    }
    pub const fn topology_rev(self) -> u32 {
        self.topology_rev
    }
    pub const fn uid(&self) -> &[u8; 16] {
        &self.uid
    }
    fn matches(self, h: &Header) -> bool {
        (self.addr, self.binding, self.session, self.topology_rev)
            == (h.dst, h.binding, h.session, h.topology_rev)
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
#[repr(u8)]
pub enum Mode {
    #[default]
    HighZ = 0,
    Input = 1,
    OpenDrain = 2,
}
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Pin {
    pub mode: Mode,
    /// True releases the drain. No mode on this board sources current.
    pub high: bool,
}
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct RailReading {
    pub mv: u16,
    pub microamps: i32,
    pub tick_us: u64,
}
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct PowerReading {
    pub input_mv: u16,
    pub current_ma: u16,
    pub tick_us: u64,
}

#[derive(Clone, Debug)]
pub(crate) struct Reply {
    pub(crate) flags: u8,
    data: [u8; MAX_BODY],
    len: usize,
}
impl Reply {
    pub(crate) fn new(ty: u8, quality: u8) -> Self {
        let mut data = [0; MAX_BODY];
        data[2] = ty;
        data[3] = quality;
        Self {
            flags: 0,
            data,
            len: 4,
        }
    }
    pub(crate) fn push(&mut self, data: &[u8]) -> Result<(), Status> {
        self.data
            .get_mut(self.len..self.len + data.len())
            .ok_or(Status::Range)?
            .copy_from_slice(data);
        self.len += data.len();
        Ok(())
    }
    fn value(ty: u8, quality: u8, payload: &[u8]) -> Result<Self, Status> {
        let mut r = Self::new(ty, quality);
        r.push(payload)?;
        Ok(r)
    }
    fn problem(status: Status) -> Self {
        let mut r = Self::new(0, 0);
        r.data[..2].copy_from_slice(&(status as u16).to_le_bytes());
        r
    }
    fn frame(&self, req: Header, id: Identity) -> Option<Frame> {
        let header = Header {
            kind: Kind::Response,
            src: id.addr(),
            dst: req.src,
            session: id.session(),
            topology_rev: id.topology_rev(),
            binding: id.binding(),
            flags: self.flags,
            hops: 4,
            ..req
        };
        Frame::new(header, &self.data[..self.len]).ok()
    }
}

pub struct Node {
    id: Identity,
    card: Card,
    card_uid: Option<[u8; 16]>,
    slot_uid: Option<[u8; 16]>,
    bench_io: bool,
    host_gate: crate::bench::HostGate,
    caps_rev: u32,
    update: Option<Updater>,
    base_version: u32,
    now: u64,
    fault: u32,
    live: u32,
    identify_until: u64,
    trial_deadline: Option<u64>,
    output_until: Option<u64>,
    pins: [Pin; 8],
    gpio_inputs: Option<(u8, u64)>,
    guide: u64,
    power: Option<PowerReading>,
    rails: [Option<RailReading>; 8],
    source: &'static str,
    directory: Option<crate::network::Directory>,
    light_mlx: u32,
    integration: u16,
    reset_requested: bool,
    seq_floor: u32,
    last: Option<(Frame, Frame)>,
}

impl Node {
    /// Physical builds only publish a base/Core until the board has validated
    /// the card and provided real peripheral drivers. A missing measurement
    /// never appears as zero and an unprovisioned board cannot accept OTA.
    pub fn base(id: Identity, version: u32, update: Option<Updater>, now_ms: u64) -> Self {
        let trial_deadline = update
            .as_ref()
            .filter(|u| u.progress().phase == Phase::Trial)
            .map(|_| now_ms.saturating_add(TRIAL_MS));
        Self {
            id,
            card: if id.addr == 1 {
                Card::Core
            } else {
                Card::Empty
            },
            card_uid: None,
            slot_uid: None,
            bench_io: false,
            host_gate: Default::default(),
            caps_rev: 1,
            update,
            base_version: version,
            now: now_ms,
            fault: 0,
            live: 0,
            identify_until: 0,
            trial_deadline,
            output_until: None,
            pins: [Pin::default(); 8],
            gpio_inputs: None,
            guide: 0,
            power: None,
            rails: [None; 8],
            source: "unknown",
            directory: None,
            light_mlx: 0,
            integration: 20,
            reset_requested: false,
            seq_floor: 0,
            last: None,
        }
    }
    #[cfg(feature = "sim")]
    pub(crate) fn with_fixture(mut self, card: Card) -> Self {
        self.card = card;
        self.source = "simulation";
        self.card_uid = match card {
            Card::Light => Some([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16]),
            Card::Gpio => Some([2, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16]),
            _ => None,
        };
        self.light_mlx = 38420;
        self.power = Some(PowerReading {
            input_mv: match card {
                Card::Core => 20000,
                Card::Light => 18200,
                _ => 19100,
            },
            current_ma: match card {
                Card::Core => 792,
                Card::Light => 150,
                Card::Gpio => 309,
                Card::Empty => 146,
            },
            tick_us: 0,
        });
        self
    }
    #[cfg(feature = "sim")]
    pub(crate) fn sample_fixture(&mut self, now_ms: u64) {
        let us = now_ms.saturating_mul(1000);
        if let Some(power) = self.power.as_mut() {
            power.tick_us = us;
        }
        if self.card == Card::Gpio {
            self.sample_gpio(Some((!self.sink_mask(), us)));
        }
    }
    pub fn with_base_id(mut self, id: crate::identity::BaseId) -> Result<Self, Status> {
        if id.uid() != *self.id.uid() {
            return Err(Status::Conflict);
        }
        self.source = match id {
            crate::identity::BaseId::Silicon(_) => "silicon_fallback",
            crate::identity::BaseId::Eeprom(_) => "bid1",
        };
        Ok(self)
    }
    pub fn set_board_options(&mut self, bench_io: bool, slot: Option<crate::identity::IoCard>) {
        self.bench_io = bench_io;
        self.slot_uid = slot.map(|c| c.uid());
    }
    pub fn discover_usb(&mut self, now_ms: u64, high: bool) {
        self.host_gate.discovered(now_ms, high);
    }
    pub fn sample_dtr(&mut self, now_ms: u64, high: bool) -> bool {
        self.host_gate.sample(now_ms, high)
    }
    pub fn detach_usb(&mut self) {
        self.stop();
    }
    pub fn slot_uid(&self) -> Option<&[u8; 16]> {
        self.slot_uid.as_ref()
    }
    pub fn slot_profile(&self) -> u16 {
        if self.slot_uid.is_some() || self.card == Card::Gpio {
            crate::identity::IoCard::PROFILE
        } else if self.card == Card::Light {
            0x1001
        } else {
            0
        }
    }
    pub fn bench_io(&self) -> bool {
        self.bench_io
    }
    pub fn caps_rev(&self) -> u32 {
        self.caps_rev
    }
    pub fn with_io(mut self, card: crate::identity::IoCard) -> Result<Self, Status> {
        self.enable_io(card)?;
        Ok(self)
    }
    pub fn enable_io(&mut self, card: crate::identity::IoCard) -> Result<(), Status> {
        if self.card != Card::Empty {
            return Err(Status::Conflict);
        }
        if self.slot_uid.is_some_and(|u| u != card.uid()) {
            return Err(Status::Conflict);
        }
        self.caps_rev = self.caps_rev.checked_add(1).ok_or(Status::Range)?;
        self.card = Card::Gpio;
        self.card_uid = Some(card.uid());
        self.slot_uid = self.card_uid;
        Ok(())
    }
    pub fn disable_io(&mut self) {
        self.stop();
        if self.card == Card::Gpio {
            self.card = Card::Empty;
            self.last = None;
            self.caps_rev = self.caps_rev.saturating_add(1);
            self.card_uid = None;
            self.gpio_inputs = None;
        }
    }
    /// 板级事务失败时覆盖重试缓存，不能让重试返回原先的逻辑成功。
    pub fn hardware_error(&mut self, req: &Frame) -> Option<Frame> {
        self.observe_interlocks(true, true, false);
        let reply = Reply::problem(Status::Fault).frame(req.header, self.id)?;
        if let Some((request, answer)) = &mut self.last
            && *request == *req
        {
            *answer = reply.clone();
        }
        Some(reply)
    }
    fn fresh_request(&self, req: &Frame) -> bool {
        let h = req.header;
        h.kind == Kind::Request
            && h.src == 1
            && h.flags == 0
            && self.id.matches(&h)
            && h.seq > self.seq_floor
    }
    /// 旧序号只允许读取去重缓存，不得借重传再次关闭物理链路。
    pub fn ota_work(&self, req: &Frame) -> Option<OtaWork> {
        if !self.fresh_request(req) || req.header.endpoint != 0 {
            return None;
        }
        let op = req.header.opcode;
        if !long_ota(op) && !req.body().is_empty() {
            return None;
        }
        self.update_intent(op)
    }
    fn update_intent(&self, op: u16) -> Option<OtaWork> {
        if long_ota(op) {
            return Some(OtaWork::Maintenance);
        }
        match (op, self.progress()?.phase) {
            (OTA_REBOOT, Phase::Ready) => Some(OtaWork::StartTrial),
            (OTA_REBOOT, Phase::Trial) | (OTA_ABORT, Phase::Receiving | Phase::Ready) => {
                Some(OtaWork::Retreat)
            }
            _ => None,
        }
    }
    pub fn needs_maintenance(&self, req: &Frame) -> bool {
        self.ota_work(req) == Some(OtaWork::Maintenance)
    }
    /// 板级互锁在执行前拒绝的请求也要占用序号。条件改变后重放原请求，
    /// 只能再次得到原拒绝结果，不能突然变成一次新写入。
    pub fn reject_control(&mut self, req: &Frame, reason: Status) -> Option<Frame> {
        if !self.fresh_request(req)
            || !matches!(reason, Status::Busy | Status::Inhibited)
            || !(self.ota_work(req).is_some() || self.can_clear_latch(req))
        {
            return None;
        }
        let reply = Reply::problem(reason).frame(req.header, self.id)?;
        self.seq_floor = req.header.seq;
        self.last = Some((req.clone(), reply.clone()));
        Some(reply)
    }
    pub fn id_source(&self) -> &'static str {
        self.source
    }
    pub fn observe_rail(&mut self, i: usize, p: Option<RailReading>) {
        if let Some(rail) = self.rails.get_mut(i) {
            *rail = p;
        }
    }
    pub fn rail(&self, i: usize) -> Option<RailReading> {
        self.rails.get(i).copied().flatten()
    }
    pub fn power(&self) -> Option<PowerReading> {
        self.power
    }
    pub fn directory(&self) -> Option<&crate::network::Directory> {
        self.directory.as_ref()
    }
    pub fn note_forward(&mut self, addr: u16, seq: u32) {
        if let Some(dir) = self.directory.as_mut() {
            dir.note_write(addr, seq);
        }
    }
    /// 只允许这个物理底板变更当前的地址绑定。先停止所有输出，再切换代次。
    pub fn rebind(&mut self, id: Identity) -> Result<(), Status> {
        if id.uid() != self.id.uid() || (self.id.addr() == 1) != (id.addr() == 1) {
            return Err(Status::Conflict);
        }
        if self.id == id {
            return Ok(());
        }
        if id.session() == self.id.session() && id.topology_rev() < self.id.topology_rev() {
            return Err(Status::Stale);
        }
        self.stop();
        self.id = id;
        self.last = None;
        self.seq_floor = 0;
        self.directory = None;
        Ok(())
    }
    pub fn publish(&mut self, dir: crate::network::Directory) -> Result<(), Status> {
        if dir.root().addr() != 1 || dir.root().topology_rev() <= self.id.topology_rev() {
            return Err(Status::Stale);
        }
        self.rebind(dir.root())?;
        self.directory = Some(dir);
        Ok(())
    }
    pub fn identity(&self) -> Identity {
        self.id
    }
    pub fn card(&self) -> Card {
        self.card
    }
    pub fn card_uid(&self) -> Option<&[u8; 16]> {
        self.card_uid.as_ref()
    }
    pub fn seq_floor(&self) -> u32 {
        self.seq_floor
    }
    pub fn version(&self) -> u32 {
        self.progress().map_or(self.base_version, |s| s.running)
    }
    pub fn supports_update(&self) -> bool {
        self.update.as_ref().is_some_and(|u| !u.faulted())
    }
    pub fn progress(&self) -> Option<Progress> {
        self.update.as_ref().map(Updater::progress)
    }
    pub fn power_available(&self) -> bool {
        self.power.is_some()
    }
    pub fn observe_power(&mut self, power: Option<PowerReading>) {
        self.power = power;
    }
    pub fn identifying(&self) -> bool {
        self.now < self.identify_until
    }
    pub fn pins(&self) -> &[Pin; 8] {
        &self.pins
    }
    pub fn guide(&self) -> u64 {
        self.guide
    }
    pub fn sink_mask(&self) -> u8 {
        if !self.permitted() {
            return 0;
        }
        self.pins.iter().enumerate().fold(0u8, |mask, (i, p)| {
            if p.mode == Mode::OpenDrain && !p.high {
                mask | (1 << i)
            } else {
                mask
            }
        })
    }
    pub fn sample_gpio(&mut self, sample: Option<(u8, u64)>) {
        self.gpio_inputs = sample;
    }
    pub fn reset_requested(&self) -> bool {
        self.reset_requested
    }
    /// 下发硬件清锁前先核对同一会话、实例、单播目标和严格递增序号。
    fn clear_allowed(&self) -> bool {
        self.id.addr == 1
            && self.source == "bid1"
            && self.supports_update()
            && self.progress().is_some_and(|p| p.phase == Phase::Idle)
            && !self.permitted()
            && !self.reset_requested
            && self.fault != 0
            && self.fault & !CLEARABLE == 0
    }
    pub fn can_clear_latch(&self, req: &Frame) -> bool {
        self.fresh_request(req)
            && req.header.endpoint == 1
            && req.header.opcode == CALL
            && req.body() == [3, 0]
            && self.clear_allowed()
    }
    pub fn fault_bits(&self) -> u32 {
        self.fault
    }
    pub fn normal(&self) -> bool {
        !self.reset_requested
            && self.fault == 0
            && self.progress().is_none_or(|p| p.phase == Phase::Idle)
    }
    pub fn permitted(&self) -> bool {
        self.normal()
            && self.card == Card::Gpio
            && self.output_until.is_some_and(|t| self.now < t)
            && self.pins.iter().any(|p| p.mode == Mode::OpenDrain)
    }
    /// An asynchronous fault input is sampled only for reporting. The external
    /// hardware gate must independently remove output enable before this call.
    pub fn observe_interlocks(&mut self, stop_ok: bool, fault_n: bool, health: bool) {
        self.live = if !stop_ok { STOPPED } else { 0 }
            | if !fault_n { BOARD_FAULT } else { 0 }
            | if !health { UNHEALTHY } else { 0 };
        if self.live != 0 {
            self.fault |= self.live;
            self.stop();
        }
    }
    pub fn tick(&mut self, now_ms: u64) {
        if now_ms < self.now {
            self.fault |= CLOCK_FAULT;
            self.stop();
            return;
        }
        self.now = now_ms;
        if self.output_until.is_some_and(|end| now_ms >= end) {
            self.release();
        }
        if self.trial_deadline.is_some_and(|end| now_ms >= end) {
            self.stop();
            self.reset_requested = true;
        }
    }
    fn release(&mut self) {
        self.pins = [Pin::default(); 8];
        self.output_until = None;
    }
    pub fn stop(&mut self) {
        self.host_gate.cancel();
        self.release();
        self.guide = 0;
        self.identify_until = 0;
    }
    fn state(&self) -> u8 {
        if self.fault != 0 {
            4
        } else if self.permitted() {
            3
        } else if self.card == Card::Empty || !self.normal() {
            1
        } else {
            2
        }
    }

    /// Invoke only on a trusted upstream link, after link/route validation.
    /// A malformed, non-host or misaddressed frame gets no reply.
    pub fn exchange<S: Storage>(
        &mut self,
        store: &mut S,
        req: &Frame,
        now_ms: u64,
    ) -> Option<Frame> {
        self.tick(now_ms);
        let h = req.header;
        if h.kind != Kind::Request || h.src != 1 || h.dst != self.id.addr() || h.seq == 0 {
            return None;
        }
        let error = |s: Status, id: Identity| Reply::problem(s).frame(h, id);
        if h.flags != 0 {
            return error(Status::BadFormat, self.id);
        }
        let bootstrap = h.opcode == DISCOVER
            && h.dst == 1
            && h.endpoint == 0
            && (h.session, h.topology_rev, h.binding) == (0, 0, 0);
        if !bootstrap && !self.id.matches(&h) {
            return error(Status::Stale, self.id);
        }
        if h.opcode == STOP {
            if !req.body().is_empty() {
                return error(Status::BadFormat, self.id);
            }
            if !(h.endpoint == 0 || h.endpoint == 1 || self.supports(h.endpoint)) {
                return error(Status::Unsupported, self.id);
            }
            self.stop();
            // STOP is prioritized even when its seq is older than the retry
            // window. Never replay an old command after this barrier.
            self.seq_floor = self.seq_floor.max(h.seq);
            self.last = None;
            return Reply::new(0, 1).frame(h, self.id);
        }
        if self.reset_requested {
            return error(Status::Busy, self.id);
        }
        let write = !matches!(
            h.opcode,
            GET | DISCOVER | DESCRIBE | OTA_STATUS | OTA_MANIFEST
        );
        if write && h.seq <= self.seq_floor {
            if let Some((prev, answer)) = &self.last
                && prev.header.seq == h.seq
            {
                if prev.header.endpoint != h.endpoint
                    || prev.header.opcode != h.opcode
                    || prev.body() != req.body()
                {
                    return error(Status::Conflict, self.id);
                }
                return Some(answer.clone());
            }
            return error(Status::Uncertain, self.id);
        }
        let reply = self
            .dispatch(store, h, req.body())
            .unwrap_or_else(Reply::problem);
        let frame = reply.frame(h, self.id)?;
        if write {
            self.seq_floor = h.seq;
            self.last = Some((req.clone(), frame.clone()));
        }
        Some(frame)
    }
    fn supports(&self, endpoint: u16) -> bool {
        match self.card {
            Card::Gpio => (256..=264).contains(&endpoint),
            Card::Light => endpoint == 256,
            _ => false,
        }
    }
    fn dispatch<S: Storage>(
        &mut self,
        store: &mut S,
        h: Header,
        data: &[u8],
    ) -> Result<Reply, Status> {
        match (h.endpoint, h.opcode) {
            (0, DISCOVER) if self.id.addr == 1 => descriptor::respond(self, data, true),
            (0, DESCRIBE) => descriptor::respond(self, data, false),
            (ep, GET) => self.get(ep, data),
            (ep, SET) => self.set(ep, data),
            (1, CALL) => self.call(data),
            (0, OTA_BEGIN..=OTA_MANIFEST) => self.ota(store, h.opcode, data),
            _ => Err(Status::Unsupported),
        }
    }
    fn get(&self, ep: u16, d: &[u8]) -> Result<Reply, Status> {
        let property = u16::from_le_bytes(d.try_into().map_err(|_| Status::BadFormat)?);
        let now = self.now.saturating_mul(1000);
        let mut tick = now;
        let mut r = match (ep, property) {
            (1, 1) => Reply::value(1, 1, &[self.state()]),
            (1, 2) => Reply::value(3, 1, &self.fault.to_le_bytes()),
            (2..=5, 1..=4) => {
                let i = 2 * (ep - 2) + (property - 1) / 2;
                let r = self.rail(i as usize).ok_or(Status::Unsupported)?;
                tick = r.tick_us.min(now);
                if property % 2 == 1 {
                    Reply::value(2, 4, &r.mv.to_le_bytes())
                } else {
                    Reply::value(5, 4, &r.microamps.to_le_bytes())
                }
            }
            (6, 1 | 2) => {
                let p = self.power.ok_or(Status::Unsupported)?;
                tick = p.tick_us.min(now);
                let value = if property == 1 {
                    p.input_mv
                } else {
                    p.current_ma
                };
                Reply::value(2, 4, &value.to_le_bytes())
            }
            (7, 1) => Reply::value(4, 1, &now.to_le_bytes()),
            (8, 1) => {
                let profile = self.slot_profile();
                Reply::value(2, 1, &profile.to_le_bytes())
            }
            (256, 1) if self.card == Card::Light => {
                Reply::value(3, 4, &self.light_mlx.to_le_bytes())
            }
            (256, 2) if self.card == Card::Light => {
                Reply::value(2, 3, &self.integration.to_le_bytes())
            }
            (256..=263, 1 | 2) if self.card == Card::Gpio => {
                let p = self.pins[(ep - 256) as usize];
                if property == 1 {
                    Reply::value(1, 3, &[p.mode as u8])
                } else {
                    let (value, measured_us) = self.gpio_inputs.ok_or(Status::Fault)?;
                    tick = measured_us.min(now);
                    Reply::value(1, 4, &[(value >> (ep - 256)) & 1])
                }
            }
            (264, 1) if self.card == Card::Gpio => Reply::value(4, 3, &self.guide.to_le_bytes()),
            _ => return Err(Status::Unsupported),
        }?;
        let age = (now - tick).min(u64::from(u32::MAX - 1)) as u32;
        if age > 1_000_000 {
            r.data[3] |= 0x80;
        }
        r.push(&age.to_le_bytes())?;
        r.push(&tick.to_le_bytes())?;
        Ok(r)
    }
    fn set(&mut self, ep: u16, d: &[u8]) -> Result<Reply, Status> {
        if !self.normal() {
            return Err(Status::Inhibited);
        }
        if !self.supports(ep) {
            return Err(Status::Unsupported);
        }
        match (self.card, d) {
            (Card::Light, [2, 0, a, b]) => {
                let value = u16::from_le_bytes([*a, *b]);
                if !(10..=100).contains(&value) || !value.is_multiple_of(10) {
                    return Err(Status::Range);
                }
                self.integration = value;
                Reply::value(2, 3, &d[2..])
            }
            (Card::Gpio, [1, 0, val @ ..]) if ep == 264 => {
                let guide = u64::from_le_bytes(val.try_into().map_err(|_| Status::BadFormat)?);
                if guide >> 60 != 0 {
                    return Err(Status::Range);
                }
                self.guide = guide;
                Reply::value(4, 3, val)
            }
            (Card::Gpio, _) if ep == 264 => Err(Status::BadFormat),
            (Card::Gpio, [1, 0, mode]) => {
                let mode = match mode {
                    0 => Mode::HighZ,
                    1 => Mode::Input,
                    2 => Mode::OpenDrain,
                    _ => return Err(Status::Range),
                };
                self.pins[(ep - 256) as usize] = Pin { mode, high: true };
                if mode == Mode::OpenDrain {
                    self.output_until
                        .get_or_insert(self.now.saturating_add(LEASE_MS));
                } else if self.pins.iter().all(|p| p.mode != Mode::OpenDrain) {
                    self.output_until = None;
                }
                Reply::value(1, 3, &d[2..])
            }
            (Card::Gpio, [2, 0, level]) => {
                if *level > 1 {
                    return Err(Status::Range);
                }
                if !self.permitted() {
                    return Err(Status::Inhibited);
                }
                let p = &mut self.pins[(ep - 256) as usize];
                if p.mode != Mode::OpenDrain {
                    return Err(Status::Inhibited);
                }
                p.high = *level != 0;
                Reply::value(1, 3, &d[2..])
            }
            _ => Err(Status::BadFormat),
        }
    }
    fn call(&mut self, d: &[u8]) -> Result<Reply, Status> {
        match d {
            [1, 0, a, b] => {
                let duration = u16::from_le_bytes([*a, *b]);
                if !(1..=5000).contains(&duration) {
                    return Err(Status::Range);
                }
                self.identify_until = self.now.saturating_add(u64::from(duration));
            }
            [2, 0] if self.permitted() => {
                self.output_until = Some(self.now.saturating_add(LEASE_MS))
            }
            [2, 0] => return Err(Status::Inhibited),
            [3, 0] if self.live == 0 && self.clear_allowed() => {
                self.stop();
                self.fault = 0;
            }
            [3, 0] => return Err(Status::Inhibited),
            [4, 0, target @ ..] if target.len() == 20 => {
                if self.id.addr != 1
                    || !self.bench_io
                    || self.source != "bid1"
                    || !self.normal()
                    || !self.supports_update()
                {
                    return Err(Status::Inhibited);
                }
                let child = self
                    .directory()
                    .and_then(|d| d.find(2))
                    .ok_or(Status::NoRoute)?;
                if child.parent != 1
                    || child.binding.to_le_bytes() != target[..4]
                    || child.uid != target[4..]
                {
                    self.host_gate.cancel();
                    return Err(Status::Stale);
                }
                if !self.host_gate.authorize(self.now) {
                    return Err(Status::Inhibited);
                }
            }
            _ => return Err(Status::BadFormat),
        }
        Ok(Reply::new(0, 1))
    }
    fn ota<S: Storage>(&mut self, store: &mut S, op: u16, d: &[u8]) -> Result<Reply, Status> {
        if !matches!(op, OTA_BEGIN | OTA_CHUNK) && !d.is_empty() {
            return Err(Status::BadFormat);
        }
        let retreat = self.update_intent(op) == Some(OtaWork::Retreat);
        if !matches!(op, OTA_MANIFEST | OTA_STATUS)
            && (self.permitted() || self.fault & UPDATE_FAULT != 0 || self.fault != 0 && !retreat)
        {
            return Err(Status::Inhibited);
        }
        let updater = self.update.as_mut().ok_or(Status::Unsupported)?;
        let result = match op {
            OTA_MANIFEST => {
                return match updater.manifest() {
                    Some(m) => Reply::value(6, 1, &m.encode()),
                    None => Ok(Reply::new(6, 1)),
                };
            }
            OTA_BEGIN => updater.begin(store, Manifest::decode(d).map_err(|_| Status::BadFormat)?),
            OTA_CHUNK => {
                let off = u32::from_le_bytes(
                    d.get(..4)
                        .ok_or(Status::BadFormat)?
                        .try_into()
                        .map_err(|_| Status::BadFormat)?,
                );
                updater.write(store, off, &d[4..])
            }
            OTA_FINISH => updater.finish(store),
            OTA_REBOOT => {
                if !matches!(updater.progress().phase, Phase::Ready | Phase::Trial) {
                    return Err(Status::Inhibited);
                }
                self.reset_requested = true;
                Ok(())
            }
            OTA_ABORT => updater.abort(store),
            OTA_CONFIRM => updater
                .confirm(store)
                .inspect(|_| self.trial_deadline = None),
            OTA_STATUS => Ok(()),
            _ => return Err(Status::Unsupported),
        };
        if let Err(e) = result {
            if e == UpdateError::Interlock {
                self.observe_interlocks(true, true, false);
                return Err(Status::Inhibited);
            }
            if updater.faulted() {
                self.fault |= UPDATE_FAULT;
                self.stop();
                self.reset_requested = true;
            }
            return Err(match e {
                UpdateError::WrongPhase | UpdateError::BootRequired => Status::Inhibited,
                UpdateError::BadBoard
                | UpdateError::Version
                | UpdateError::Offset
                | UpdateError::Size => Status::Range,
                UpdateError::Conflict => Status::Conflict,
                UpdateError::Signature | UpdateError::Hash | UpdateError::BadKey => {
                    Status::Inhibited
                }
                _ => Status::Fault,
            });
        }
        let bytes = updater.progress().encode();
        if matches!(op, OTA_BEGIN | OTA_REBOOT | OTA_ABORT) {
            self.stop();
        }
        Reply::value(7, 1, &bytes)
    }
}
