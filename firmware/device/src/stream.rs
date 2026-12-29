//! 单条上行流。样本来自本地采样器；不生成虚构样本补齐缺口。
//! 一个流实例只对应一个 CREDIT 累计窗口，暂停后也不把累计额度清零。
use crate::node::Identity;
use g1_wire::{Frame, GAP, Header, Kind, LAST, MAX_BODY, Status};
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Config {
    pub endpoint: u16,
    pub stream: u16,
    pub format: u16,
    pub rate_hz: u32,
    pub stride: u8,
}
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum State {
    Open,
    Running,
    Paused,
    Closed,
}
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct Totals {
    pub next_index: u64,
    pub sent_bytes: u64,
    pub lost: u64,
}
pub struct Stream {
    id: Identity,
    config: Config,
    state: State,
    limit: u64,
    seq: u32,
    stats: Totals,
    gap: u64,
    last_tick: Option<u64>,
    credit_seq: u32,
}
impl Stream {
    pub fn open(id: Identity, config: Config, byte_budget: u32) -> Result<Self, Status> {
        if config.stream == 0
            || config.format == 0
            || config.rate_hz == 0
            || config.stride == 0
            || config.stride > 232
        {
            return Err(Status::Range);
        }
        if config
            .rate_hz
            .checked_mul(u32::from(config.stride))
            .is_none_or(|n| n > byte_budget)
        {
            return Err(Status::NoBudget);
        }
        Ok(Self {
            id,
            config,
            state: State::Open,
            limit: 0,
            seq: 0,
            stats: Totals::default(),
            gap: 0,
            last_tick: None,
            credit_seq: 0,
        })
    }
    pub fn state(&self) -> State {
        self.state
    }
    pub fn totals(&self) -> Totals {
        self.stats
    }
    pub fn available(&self) -> u64 {
        self.limit - self.stats.sent_bytes
    }
    pub fn config(&self) -> Config {
        self.config
    }
    pub fn credit(&mut self, f: &Frame) -> Result<(), Status> {
        let h = f.header;
        if h.kind != Kind::Credit
            || h.flags != 0
            || h.src != 1
            || h.seq == 0
            || self.state == State::Closed
            || h.dst != self.id.addr()
            || h.binding != self.id.binding()
            || h.session != self.id.session()
            || h.topology_rev != self.id.topology_rev()
            || h.endpoint != self.config.endpoint
            || h.opcode != self.config.stream
        {
            return Err(Status::Stale);
        }
        let limit = u64::from_le_bytes(f.body().try_into().map_err(|_| Status::BadFormat)?);
        if h.seq > self.credit_seq {
            self.limit = self.limit.max(limit);
            self.credit_seq = h.seq;
        }
        Ok(())
    }
    pub fn start(&mut self) -> Result<(), Status> {
        if !matches!(self.state, State::Open | State::Paused) {
            return Err(Status::Inhibited);
        }
        self.state = State::Running;
        Ok(())
    }
    pub fn pause(&mut self) -> Result<(), Status> {
        if self.state != State::Running {
            return Err(Status::Inhibited);
        }
        self.state = State::Paused;
        Ok(())
    }
    pub fn close(&mut self) -> Totals {
        self.state = State::Closed;
        self.stats
    }
    pub fn dropped(&mut self, count: u32) -> Result<(), Status> {
        if self.state != State::Running {
            return Err(Status::Inhibited);
        }
        let n = u64::from(count);
        self.stats.next_index = self.stats.next_index.checked_add(n).ok_or(Status::Range)?;
        self.stats.lost += n;
        self.gap += n;
        Ok(())
    }
    pub fn data(&mut self, tick_us: u64, samples: &[u8], last: bool) -> Result<Frame, Status> {
        if self.state != State::Running {
            return Err(Status::Inhibited);
        }
        let stride = self.config.stride as usize;
        if samples.is_empty()
            || !samples.len().is_multiple_of(stride)
            || samples.len() > MAX_BODY - 24
        {
            return Err(Status::Range);
        }
        if self.available() < samples.len() as u64 {
            return Err(Status::Busy);
        }
        if self.last_tick.is_some_and(|t| tick_us < t) {
            return Err(Status::Stale);
        }
        let seq = self.seq.checked_add(1).ok_or(Status::Range)?;
        let count = (samples.len() / stride) as u16;
        let next = self
            .stats
            .next_index
            .checked_add(u64::from(count))
            .ok_or(Status::Range)?;
        let lost = u32::try_from(self.gap).unwrap_or(u32::MAX);
        let mut b = [0; MAX_BODY];
        b[..8].copy_from_slice(&self.stats.next_index.to_le_bytes());
        b[8..16].copy_from_slice(&tick_us.to_le_bytes());
        b[16..18].copy_from_slice(&count.to_le_bytes());
        b[18..20].copy_from_slice(&self.config.format.to_le_bytes());
        b[20..24].copy_from_slice(&lost.to_le_bytes());
        b[24..24 + samples.len()].copy_from_slice(samples);
        let h = Header {
            kind: Kind::Data,
            flags: if last { LAST } else { 0 } | if lost != 0 { GAP } else { 0 },
            hops: 4,
            src: self.id.addr(),
            dst: 1,
            session: self.id.session(),
            topology_rev: self.id.topology_rev(),
            binding: self.id.binding(),
            seq,
            endpoint: self.config.endpoint,
            opcode: self.config.stream,
        };
        let f = Frame::new(h, &b[..24 + samples.len()]).map_err(|_| Status::Range)?;
        self.last_tick = Some(tick_us);
        self.seq = seq;
        self.stats.next_index = next;
        self.stats.sent_bytes += samples.len() as u64;
        self.gap = 0;
        if last {
            self.close();
        }
        Ok(f)
    }
}
