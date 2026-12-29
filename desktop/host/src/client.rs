use crate::{
    Error, Fixture, Result, RunSignal, Transport,
    io::{Counters, Event, Port, Reply, u16_at, u32_at, u64_at},
};
use g1_domain::{
    Action, Address, BoardState, Card, Discovery, Guides, IdentitySource, IntegrationMs, Level,
    MicroAmps, MilliAmps, MilliLux, MilliVolts, Mode, Pin, Profile, Reading, Source, Target,
    Telemetry, Topology,
};
use g1_wire::{LAST, MORE, crc32, fault, opcode, ota::BOARD_ID};
use serde::Serialize;
use std::{collections::BTreeMap, time::Duration};

const MAX_OBJECT: usize = 64 * 1024;
const PAGE_SIZE: u16 = 236;
const MAX_PAGES: usize = 512;

/// A single writer owns the serial stream. A new topology is published
/// atomically, only after all pages and device identities have been checked.
pub struct Bench<T> {
    pub(crate) port: Port<T>,
    pub(crate) granted: Option<Fixture>,
    profiles: BTreeMap<Address, Profile>,
}

#[derive(Clone, Debug, Serialize)]
pub struct Applied {
    pub source: Source,
    pub value: Vec<u8>,
    pub stale: bool,
}

#[derive(Clone, Copy, Debug, Serialize)]
pub struct FaultClear {
    pub target: Target,
    pub previous_fault_bits: u32,
    pub fault_bits: u32,
    pub state: BoardState,
}

impl<T: Transport> Bench<T> {
    pub fn new(channel: T) -> Self {
        Self::with_timeout(channel, Duration::from_millis(450))
    }
    pub fn with_timeout(channel: T, timeout: Duration) -> Self {
        Self {
            port: Port::new(channel, timeout),
            granted: None,
            profiles: Default::default(),
        }
    }
    pub fn into_inner(self) -> T {
        self.port.io
    }
    /// Break long paginated or multi-call operations between frames. An
    /// already-transmitted command cannot be withdrawn by the host.
    pub fn set_interrupt(&mut self, flag: std::sync::Arc<std::sync::atomic::AtomicBool>) {
        self.port.interrupt = Some(flag);
    }
    /// Separate from the emergency barrier. On a normal quit the child STOP
    /// must be delivered before withdrawing its parent's RUN request.
    pub fn set_closing(&mut self, flag: std::sync::Arc<std::sync::atomic::AtomicBool>) {
        self.port.closing = Some(flag);
    }
    pub fn replace_channel(&mut self, channel: T) {
        self.granted = None;
        self.profiles.clear();
        self.port.replace(channel);
    }
    pub fn topology(&self) -> Result<&Topology> {
        self.port.topology.as_ref().ok_or(Error::Stale)
    }
    pub fn profile(&self, t: Target) -> Result<&Profile> {
        if !self.topology()?.is_current(t) {
            return Err(Error::Stale);
        }
        self.profiles
            .get(&t.addr)
            .filter(|p| p.matches(t))
            .ok_or(Error::Stale)
    }
    pub fn stats(&self) -> Counters {
        self.port.stats
    }
    pub fn events(&mut self) -> impl Iterator<Item = Event> + '_ {
        self.port.events.drain(..)
    }
    pub fn discover(&mut self) -> Result<&Topology> {
        self.finish_fixture()?;
        self.discover_inner()
    }
    pub(crate) fn discover_inner(&mut self) -> Result<&Topology> {
        // A card can finish initialization between descriptor pages. Restart
        // the whole read-only enumeration once, never individual writes.
        match self.read_inventory() {
            Err(Error::Rejected(g1_wire::Status::Stale)) => self.read_inventory()?,
            result => result?,
        }
        self.topology()
    }
    fn read_inventory(&mut self) -> Result<()> {
        self.port.topology = None;
        self.profiles.clear();
        let (bytes, stamp) = self.object(None, opcode::DISCOVER)?;
        let top = Topology::try_from(serde_json::from_slice::<Discovery>(&bytes)?)?;
        if stamp.0 != 0 && stamp.0 != top.generation().session.get()
            || stamp.1 != 0 && stamp.1 != top.generation().topology_rev.get()
            || stamp.2 != 0
                && Some(stamp.2) != top.node(Address::ROOT).map(|n| n.target.binding.get())
        {
            return Err(Error::Stale);
        }
        let todo: Vec<_> = top.nodes().map(|n| n.target).collect();
        self.port.install(top);
        for t in todo {
            let p = match self.describe(t) {
                Ok(p) => p,
                Err(e) => {
                    self.port.topology = None;
                    self.profiles.clear();
                    return Err(e);
                }
            };
            self.profiles.insert(t.addr, p);
        }
        Ok(())
    }
    fn describe(&mut self, t: Target) -> Result<Profile> {
        let (bytes, _) = self.object(Some(t), opcode::DESCRIBE)?;
        let p: Profile = serde_json::from_slice(&bytes)?;
        if !p.matches(t) {
            return Err(Error::Stale);
        }
        if !p.unique_endpoints() {
            return Err(Error::Malformed("端点、属性或命令重复"));
        }
        Ok(p)
    }
    fn object(&mut self, t: Option<Target>, op: u16) -> Result<(Vec<u8>, (u32, u32, u32))> {
        let mut object = Vec::new();
        let mut revision = 0u32;
        let mut fingerprint = None;
        for _ in 0..MAX_PAGES {
            let mut body = [0; 10];
            body[..4].copy_from_slice(&revision.to_le_bytes());
            body[4..8].copy_from_slice(&(object.len() as u32).to_le_bytes());
            body[8..].copy_from_slice(&PAGE_SIZE.to_le_bytes());
            let r = self.port.request(t, 0, op, &body)?;
            if r.ty != 6
                || r.quality != 1
                || r.value.len() <= 16
                || r.value.len() > 16 + usize::from(PAGE_SIZE)
            {
                return Err(Error::Malformed("描述页长度、质量或类型错误"));
            }
            let data = &r.value;
            let rev = u32_at(data, 0)?;
            let offset = u32_at(data, 4)? as usize;
            let total = u32_at(data, 8)? as usize;
            let crc = u32_at(data, 12)?;
            let stamp = (r.header.session, r.header.topology_rev, r.header.binding);
            let key = (rev, total, crc, stamp);
            if rev == 0
                || offset != object.len()
                || total > MAX_OBJECT
                || offset + data.len() - 16 > total
            {
                return Err(Error::Malformed("描述页越界或乱序"));
            }
            if *fingerprint.get_or_insert(key) != key {
                return Err(Error::Stale);
            }
            revision = rev;
            object.extend_from_slice(&data[16..]);
            if object.len() == total {
                if r.header.flags != LAST || crc32(&object) != crc {
                    return Err(Error::Malformed("末页标识或对象 CRC 错误"));
                }
                return Ok((object, stamp));
            }
            if r.header.flags != MORE {
                return Err(Error::Malformed("缺少后续页标记"));
            }
        }
        Err(Error::Malformed("描述分页数量超限"))
    }

    fn get<V: FromValue>(&mut self, t: Target, ep: u16, prop: u16) -> Result<Option<Reading<V>>> {
        if !self.profile(t)?.readable(ep, prop, V::NAME) {
            return Ok(None);
        }
        let r = self
            .port
            .request(Some(t), ep, opcode::GET, &prop.to_le_bytes())?;
        V::reading(r).map(Some)
    }
    pub(crate) fn status(&mut self, t: Target) -> Result<Telemetry> {
        let state = self.get::<u8>(t, 1, 1)?.map(|s| s.map(BoardState::from));
        let faults = self.get::<u32>(t, 1, 2)?;
        Ok(Telemetry {
            state,
            faults,
            ..Default::default()
        })
    }
    fn controller_status(&mut self, t: Target) -> Result<(BoardState, u32)> {
        let status = self.status(t)?;
        let state = status
            .state
            .filter(|s| !s.stale && s.source == Source::Controller);
        let faults = status
            .faults
            .filter(|f| !f.stale && f.source == Source::Controller);
        match (state, faults) {
            (Some(s), Some(f)) => Ok((s.value, f.value)),
            _ => Err(Error::Maintenance("缺少新鲜的控制器状态或故障位")),
        }
    }
    /// Separate maintenance operation, never part of STOP, discovery, RUN or
    /// update recovery. The physical interlock and ARM feedback are checked
    /// on the board. Under no circumstances may CALL3 be replayed here.
    pub fn clear_root_fault(&mut self, root: Target) -> Result<FaultClear> {
        if root.addr != Address::ROOT
            || self.run_signal() != RunSignal::Withdrawn
            || self.granted.is_some()
        {
            return Err(Error::Maintenance("仅允许 DTR 已撤回的物理根板"));
        }
        let p = self.profile(root)?;
        if !p.compatible()
            || p.card != Card::Core
            || p.id_source != IdentitySource::Bid1
            || p.board_id != BOARD_ID
            || !p.endpoint(1).is_some_and(|ep| {
                ep.class == "base"
                    && ep.name == "board"
                    && ep.commands.iter().any(|cmd| {
                        cmd.id == 3 && cmd.name == "clear_fault" && cmd.required.is_empty()
                    })
            })
        {
            return Err(Error::Unsupported);
        }
        let targets: Vec<_> = self.topology()?.nodes().map(|n| n.target).collect();
        for t in targets {
            if self.ota_status(t)?.phase != crate::ota::DevicePhase::Idle {
                return Err(Error::Maintenance("存在未完成的固件升级，请先核对升级阶段"));
            }
            if t != root {
                self.healthy(t)?;
            }
        }
        let (state, previous_fault_bits) = self.controller_status(root)?;
        if state != BoardState::Fault || previous_fault_bits == 0 {
            return Err(Error::Maintenance("根板未报告已锁存故障"));
        }
        if previous_fault_bits & fault::STOPPED != 0 {
            return Err(Error::Maintenance("物理 STOP 已锁存，须现场核查并断电复位"));
        }
        if previous_fault_bits & !fault::CLEARABLE != 0 || self.run_signal() != RunSignal::Withdrawn
        {
            return Err(Error::Inhibited);
        }
        let ack = self
            .port
            .request(Some(root), 1, opcode::CALL, &[3, 0])
            .and_then(|reply| Self::command_ack(&reply));
        match ack {
            Ok(()) => {}
            Err(Error::Timeout | Error::Io(_) | Error::Malformed(_) | Error::Wire(_)) => {
                let note = match self.controller_status(root) {
                    Ok((BoardState::Ready | BoardState::Management, 0)) => {
                        "未收到有效回执，随后只读核对故障位为零。请勿重发"
                    }
                    _ => "回执不完整，未核实清除结果。请只读检查根板，勿重发",
                };
                return Err(Error::Maintenance(note));
            }
            Err(e) => return Err(e),
        }
        let (state, fault_bits) = self.controller_status(root)?;
        if fault_bits != 0
            || !matches!(state, BoardState::Ready | BoardState::Management)
            || self.run_signal() != RunSignal::Withdrawn
        {
            return Err(Error::Maintenance(
                "回读未确认已清除故障且输出关闭，请核查现场",
            ));
        }
        Ok(FaultClear {
            target: root,
            previous_fault_bits,
            fault_bits,
            state,
        })
    }

    pub fn telemetry(&mut self, t: Target) -> Result<Telemetry> {
        let mut info = self.status(t)?;
        let fault = info.state.is_some_and(|v| v.value == BoardState::Fault)
            || info.faults.is_some_and(|f| f.value != 0);
        if fault {
            self.withdraw_fixture()?;
        }
        info.voltage_mv = self.get::<u16>(t, 6, 1)?.map(|v| v.map(MilliVolts));
        info.current_ma = self.get::<u16>(t, 6, 2)?.map(|v| v.map(MilliAmps));
        for (index, rail) in info.rails.iter_mut().enumerate() {
            let ep = index as u16 + 2;
            rail.main_mv = self.get::<u16>(t, ep, 1)?.map(|r| r.map(MilliVolts));
            rail.main_ua = self.get::<i32>(t, ep, 2)?.map(|r| r.map(MicroAmps));
            rail.aux_mv = self.get::<u16>(t, ep, 3)?.map(|r| r.map(MilliVolts));
            rail.aux_ua = self.get::<i32>(t, ep, 4)?.map(|r| r.map(MicroAmps));
        }
        if fault {
            return Ok(info);
        }
        match self.profile(t)?.card {
            g1_domain::Card::Light => {
                info.illuminance_mlx = self.get::<u32>(t, 256, 1)?.map(|v| v.map(MilliLux));
                if let Some(timing) = self.get::<u16>(t, 256, 2)? {
                    let value = IntegrationMs::try_from(timing.value)
                        .map_err(|_| Error::Malformed("设备返回了非法积分时长"))?;
                    info.exposure_ms = Some(timing.map(|_| value));
                }
            }
            g1_domain::Card::Gpio => {
                for pin in Pin::all() {
                    let p = &mut info.pins[usize::from(pin.get())];
                    if let Some(mode) = self.get::<u8>(t, pin.endpoint(), 1)? {
                        let value = match mode.value {
                            0 => Mode::HighImpedance,
                            1 => Mode::Input,
                            2 => Mode::OpenDrain,
                            _ => return Err(Error::Malformed("GPIO 模式未知")),
                        };
                        p.mode = Some(mode.map(|_| value));
                    }
                    if let Some(level) = self.get::<u8>(t, pin.endpoint(), 2)? {
                        let value = Level::try_from(level.value)
                            .map_err(|_| Error::Malformed("电平读回非法"))?;
                        p.level = Some(level.map(|_| value));
                    }
                }
                if let Some(mask) = self.get::<u64>(t, 264, 1)? {
                    let value = Guides::try_from(mask.value)
                        .map_err(|_| Error::Malformed("引导灯掩码超出 60 位"))?;
                    info.guides = Some(mask.map(|_| value));
                }
            }
            _ => {}
        }
        Ok(info)
    }

    pub fn execute(&mut self, t: Target, action: Action) -> Result<Applied> {
        if !self.profile(t)?.supports(action) {
            return Err(Error::Unsupported);
        }
        if action == Action::Stop {
            self.withdraw_fixture()?;
        }
        if self.run_signal() == RunSignal::Requested
            && !matches!(action, Action::Identify(_))
            && self.granted.is_none_or(|permit| permit.peer() != t)
        {
            return Err(Error::Inhibited);
        }
        if matches!(
            action,
            Action::SetIntegration(_)
                | Action::SetMode(_, Mode::OpenDrain)
                | Action::SetDrive(_, _)
                | Action::SetGuides(_)
        ) && !self.status(t)?.permits_control()
        {
            return Err(Error::Inhibited);
        }
        let (ep, op, body) = match action {
            Action::Stop => (0, opcode::STOP, vec![]),
            Action::Identify(ms) => (
                1,
                opcode::CALL,
                [1u16.to_le_bytes(), ms.get().to_le_bytes()].concat(),
            ),
            Action::SetIntegration(ms) => (
                256,
                opcode::SET,
                [2u16.to_le_bytes(), ms.get().to_le_bytes()].concat(),
            ),
            Action::SetMode(pin, m) => (pin.endpoint(), opcode::SET, vec![1, 0, m as u8]),
            Action::SetDrive(pin, drive) => (pin.endpoint(), opcode::SET, vec![2, 0, drive as u8]),
            Action::SetGuides(mask) => (
                264,
                opcode::SET,
                [&[1, 0][..], &mask.get().to_le_bytes()].concat(),
            ),
        };
        let r = self.port.request(Some(t), ep, op, &body)?;
        if op == opcode::SET
            && (r.value != body[2..]
                || r.quality != 3
                || !matches!((r.ty, body.len() - 2), (1, 1) | (2, 2) | (4, 8)))
        {
            return Err(Error::Malformed("SET 未返回实际采用值"));
        }
        if matches!(op, opcode::CALL | opcode::STOP) {
            Self::command_ack(&r)?;
        }
        Ok(Applied {
            source: Source::from_code(r.quality),
            stale: r.quality & 128 != 0,
            value: r.value,
        })
    }

    pub(crate) fn command_ack(r: &Reply) -> Result<()> {
        if r.ty != 0 || r.quality != 1 || !r.value.is_empty() {
            return Err(Error::Malformed("未收到控制器的标准命令确认"));
        }
        Ok(())
    }

    /// A STOP targets each device (leaves before root). One failing node must
    /// not prevent attempts on its siblings. It never claims a physical cutoff.
    pub fn stop_all(&mut self) -> Result<Vec<(Target, Result<Applied>)>> {
        // DTR deassertion does not depend on the routing table still being valid.
        let signal = self.withdraw_fixture();
        let mut nodes: Vec<_> = self.topology()?.nodes().copied().collect();
        nodes.sort_by_key(|n| std::cmp::Reverse(n.hops));
        let stopped = nodes
            .into_iter()
            .map(|n| (n.target, self.execute(n.target, Action::Stop)))
            .collect();
        signal?;
        Ok(stopped)
    }
}

trait FromValue: Sized {
    const NAME: &'static str;
    const TY: u8;
    fn parse(b: &[u8]) -> Result<Self>;
    fn reading(r: Reply) -> Result<Reading<Self>> {
        let n = size_of::<Self>();
        if r.ty != Self::TY || r.value.len() != n + 12 {
            return Err(Error::Malformed("读回类型或长度不符合描述"));
        }
        let age = u32_at(&r.value, n)?;
        let tick = u64_at(&r.value, n + 4)?;
        Ok(Reading {
            value: Self::parse(&r.value)?,
            source: Source::from_code(r.quality),
            stale: r.quality & 128 != 0,
            age_us: (age != u32::MAX).then_some(age),
            tick_us: (tick != u64::MAX).then_some(tick),
        })
    }
}
impl FromValue for u8 {
    const NAME: &'static str = "u8";
    const TY: u8 = 1;
    fn parse(b: &[u8]) -> Result<Self> {
        Ok(b[0])
    }
}
impl FromValue for u16 {
    const NAME: &'static str = "u16";
    const TY: u8 = 2;
    fn parse(b: &[u8]) -> Result<Self> {
        u16_at(b, 0)
    }
}
impl FromValue for u32 {
    const NAME: &'static str = "u32";
    const TY: u8 = 3;
    fn parse(b: &[u8]) -> Result<Self> {
        u32_at(b, 0)
    }
}
impl FromValue for u64 {
    const NAME: &'static str = "u64";
    const TY: u8 = 4;
    fn parse(b: &[u8]) -> Result<Self> {
        u64_at(b, 0)
    }
}
impl FromValue for i32 {
    const NAME: &'static str = "i32";
    const TY: u8 = 5;
    fn parse(b: &[u8]) -> Result<Self> {
        Ok(u32_at(b, 0)? as i32)
    }
}
