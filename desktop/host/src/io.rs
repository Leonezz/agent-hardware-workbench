//! One transaction at a time. No replay of an action after an uncertain result.
use crate::{Error, Result};
use g1_domain::{Address, Target, Topology};
use g1_wire::{Decoder, Frame, Header, Kind, MAX_WIRE, Status, opcode};
use serde::Serialize;
use std::sync::{
    Arc,
    atomic::{AtomicBool, Ordering},
};
use std::{
    collections::VecDeque,
    io,
    time::{Duration, Instant},
};

/// Requested CDC line state, not a measurement of any physical power or GPIO.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Default)]
pub enum RunSignal {
    Emulated,
    #[default]
    Unavailable,
    Withdrawn,
    Requested,
}
impl RunSignal {
    pub fn allows_ota(self) -> bool {
        matches!(self, Self::Emulated | Self::Withdrawn)
    }
    pub fn allows_io(self) -> bool {
        matches!(self, Self::Emulated | Self::Requested)
    }
}

/// A bounded byte channel. The channel owns no device state and has no knowledge
/// of retries, opcodes or GUI controls. Zero-length reads mean end of stream.
pub trait Transport: Send {
    fn run_signal(&self) -> RunSignal {
        RunSignal::Unavailable
    }
    fn set_run(&mut self, _request: bool) -> io::Result<()> {
        Err(io::ErrorKind::Unsupported.into())
    }
    fn send(&mut self, bytes: &[u8], timeout: Duration) -> io::Result<()>;
    fn receive(&mut self, bytes: &mut [u8], timeout: Duration) -> io::Result<usize>;
}
impl<T: Transport + ?Sized> Transport for Box<T> {
    fn run_signal(&self) -> RunSignal {
        (**self).run_signal()
    }
    fn set_run(&mut self, request: bool) -> io::Result<()> {
        (**self).set_run(request)
    }
    fn send(&mut self, bytes: &[u8], timeout: Duration) -> io::Result<()> {
        (**self).send(bytes, timeout)
    }
    fn receive(&mut self, bytes: &mut [u8], timeout: Duration) -> io::Result<usize> {
        (**self).receive(bytes, timeout)
    }
}

#[derive(Default, Debug, Clone, Copy, Serialize)]
pub struct Counters {
    pub tx_frames: u64,
    pub rx_frames: u64,
    pub tx_bytes: u64,
    pub rx_bytes: u64,
    pub invalid: u64,
    pub discarded: u64,
    pub events_lost: u64,
    pub last_roundtrip_us: u64,
}

#[derive(Clone, Debug, Serialize)]
pub struct Event {
    pub source: Target,
    pub endpoint: u16,
    pub event: u16,
    pub sequence: u32,
    pub tick_us: u64,
    pub count: u32,
    pub lost: u32,
    pub payload: Vec<u8>,
}

pub(crate) struct Port<T> {
    pub io: T,
    decoder: Decoder,
    seq: u32,
    timeout: Duration,
    pub stats: Counters,
    pub events: VecDeque<Event>,
    pub topology: Option<Topology>,
    pub interrupt: Option<Arc<AtomicBool>>,
    pub closing: Option<Arc<AtomicBool>>,
}

pub(crate) struct Reply {
    pub header: Header,
    pub ty: u8,
    pub quality: u8,
    pub value: Vec<u8>,
}

pub(crate) fn u16_at(data: &[u8], n: usize) -> Result<u16> {
    Ok(u16::from_le_bytes(bytes(data, n)?))
}
pub(crate) fn u32_at(data: &[u8], n: usize) -> Result<u32> {
    Ok(u32::from_le_bytes(bytes(data, n)?))
}
pub(crate) fn u64_at(data: &[u8], n: usize) -> Result<u64> {
    Ok(u64::from_le_bytes(bytes(data, n)?))
}
fn bytes<const N: usize>(data: &[u8], n: usize) -> Result<[u8; N]> {
    data.get(n..n + N)
        .and_then(|b| b.try_into().ok())
        .ok_or(Error::Malformed("数值字段不完整"))
}
impl<T: Transport> Port<T> {
    pub fn new(io: T, timeout: Duration) -> Self {
        Self {
            io,
            decoder: Decoder::new(),
            seq: 0,
            timeout,
            stats: Default::default(),
            events: Default::default(),
            topology: None,
            interrupt: None,
            closing: None,
        }
    }
    pub fn closing(&self) -> bool {
        self.closing
            .as_ref()
            .is_some_and(|f| f.load(Ordering::Acquire))
    }
    pub fn interrupted(&self) -> bool {
        self.interrupt
            .as_ref()
            .is_some_and(|f| f.load(Ordering::Acquire))
    }
    pub fn replace(&mut self, io: T) {
        self.io = io;
        self.decoder = Decoder::new();
        self.topology = None;
        self.events.clear();
    }
    pub fn install(&mut self, topology: Topology) {
        self.seq = self.seq.max(topology.seq_floor());
        self.topology = Some(topology);
    }
    fn notify(&mut self, frame: &Frame) {
        let h = frame.header;
        let Some(topology) = &self.topology else {
            self.stats.discarded += 1;
            return;
        };
        let Some(source) = Address::try_from(h.src)
            .ok()
            .and_then(|a| topology.node(a))
            .map(|n| n.target)
        else {
            self.stats.discarded += 1;
            return;
        };
        if h.session != source.generation.session.get() {
            self.stats.discarded += 1;
            return;
        }
        if h.kind == Kind::Notify
            && h.src == 1
            && matches!(h.dst, 1 | 0xffff)
            && h.topology_rev >= source.generation.topology_rev.get()
        {
            self.topology = None;
            self.events.clear();
            return;
        }
        if h.kind != Kind::Event
            || h.dst != 1
            || h.binding != source.binding.get()
            || h.topology_rev != source.generation.topology_rev.get()
        {
            self.stats.discarded += 1;
            return;
        }
        let b = frame.body();
        if let (Ok(tick_us), Ok(count), Ok(lost)) = (u64_at(b, 0), u32_at(b, 8), u32_at(b, 12)) {
            if self.events.len() == 128 {
                self.events.pop_front();
                self.stats.events_lost += 1;
            }
            self.events.push_back(Event {
                source,
                endpoint: h.endpoint,
                event: h.opcode,
                sequence: h.seq,
                tick_us,
                count,
                lost,
                payload: b[16..].to_vec(),
            });
        } else {
            self.stats.invalid += 1;
        }
    }
    fn transact(&mut self, frame: &Frame) -> Result<Frame> {
        let mut data = [0u8; MAX_WIRE];
        let count = frame.encode(&mut data)?;
        let started = Instant::now();
        let timeout = match frame.header.opcode {
            // The native app grants a short grace period to its shutdown hook.
            opcode::STOP if self.closing() => self.timeout.min(Duration::from_millis(100)),
            // The gateway permits up to 8 s for flash maintenance. Data
            // chunks can cross an erase boundary. Confirmation writes a record.
            opcode::OTA_BEGIN
            | opcode::OTA_CHUNK
            | opcode::OTA_FINISH
            | opcode::OTA_ABORT
            | opcode::OTA_REBOOT
            | opcode::OTA_CONFIRM => self.timeout.max(Duration::from_secs(10)),
            _ => self.timeout,
        };
        // With RUN asserted a blocked CDC read must not delay withdrawal for
        // the full forwarded request timeout. A partial write is never retried.
        let interruptible =
            self.io.run_signal() == RunSignal::Requested && self.interrupt.is_some();
        self.io.send(
            &data[..count],
            if interruptible {
                timeout.min(Duration::from_millis(80))
            } else {
                timeout
            },
        )?;
        self.stats.tx_frames += 1;
        self.stats.tx_bytes += count as u64;
        let mut reply = None;
        while reply.is_none() {
            let left = timeout
                .checked_sub(started.elapsed())
                .filter(|v| !v.is_zero())
                .ok_or(Error::Timeout)?;
            let slice = if interruptible {
                if self.interrupted() || self.closing() && frame.header.opcode != opcode::STOP {
                    return Err(Error::Cancelled);
                }
                left.min(Duration::from_millis(25))
            } else {
                left
            };
            let n = match self.io.receive(&mut data, slice) {
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(e)
                    if matches!(
                        e.kind(),
                        io::ErrorKind::TimedOut | io::ErrorKind::WouldBlock
                    ) =>
                {
                    if slice < left {
                        continue;
                    }
                    return Err(Error::Timeout);
                }
                Err(e) => return Err(e.into()),
                Ok(0) => return Err(io::Error::from(io::ErrorKind::UnexpectedEof).into()),
                Ok(n) if n <= data.len() => n,
                Ok(_) => return Err(Error::Malformed("传输长度异常")),
            };
            self.stats.rx_bytes += n as u64;
            // Consume the entire burst so events glued behind the matching reply survive.
            for &b in &data[..n] {
                let rx = match self.decoder.push(b) {
                    Ok(Some(rx)) => rx,
                    Ok(None) => continue,
                    Err(_) => {
                        self.stats.invalid += 1;
                        continue;
                    }
                };
                self.stats.rx_frames += 1;
                let h = rx.header;
                let expected = frame.header;
                if h.kind == Kind::Event || h.kind == Kind::Notify {
                    self.notify(&rx);
                    continue;
                }
                if h.kind != Kind::Response
                    || h.src != expected.dst
                    || h.dst != expected.src
                    || h.seq != expected.seq
                    || h.endpoint != expected.endpoint
                    || h.opcode != expected.opcode
                    || reply.is_some()
                {
                    self.stats.discarded += 1;
                    continue;
                }
                if expected.opcode != opcode::DISCOVER
                    && (h.session != expected.session
                        || h.topology_rev != expected.topology_rev
                        || h.binding != expected.binding)
                {
                    self.topology = None;
                    return Err(Error::Stale);
                }
                reply = Some(rx);
            }
        }
        self.stats.last_roundtrip_us = started.elapsed().as_micros() as u64;
        if frame.header.opcode != opcode::DISCOVER && self.topology.is_none() {
            return Err(Error::Stale);
        }
        Ok(reply.expect("transaction returned a frame"))
    }
    pub(crate) fn request(
        &mut self,
        target: Option<Target>,
        ep: u16,
        op: u16,
        body: &[u8],
    ) -> Result<Reply> {
        let signal = self.io.run_signal();
        if !matches!(
            op,
            opcode::DISCOVER
                | opcode::DESCRIBE
                | opcode::GET
                | opcode::OTA_STATUS
                | opcode::OTA_MANIFEST
                | opcode::STOP
        ) {
            if signal == RunSignal::Unavailable {
                return Err(Error::Fixture("平台不支持 DTR 控制，仅允许诊断和停止"));
            }
            if op == opcode::SET && !signal.allows_io() {
                return Err(Error::Fixture("需要显式申请 RUN"));
            }
            if op >= opcode::OTA_BEGIN && !signal.allows_ota() {
                return Err(Error::Fixture("升级前请先撤销 RUN"));
            }
        }
        let result = self.request_inner(target, ep, op, body);
        let rescan = matches!(op, opcode::DISCOVER | opcode::DESCRIBE)
            && matches!(&result, Err(Error::Rejected(Status::Stale)));
        // Graceful quit has to retain the route long enough for the child
        // STOP. Emergency cancellation and transport faults revoke immediately.
        let quitting =
            matches!(result, Err(Error::Cancelled)) && self.closing() && !self.interrupted();
        if result.is_err() && signal == RunSignal::Requested && !rescan && !quitting {
            if self.io.set_run(false).is_err() {
                self.topology = None;
                return Err(Error::Fixture("未能撤销 DTR，请核对台架硬件停止状态"));
            }
            // A queued STOP can still use the known addresses on interruption.
            if !matches!(result, Err(Error::Cancelled)) {
                self.topology = None;
            }
        }
        result
    }
    fn request_inner(
        &mut self,
        target: Option<Target>,
        ep: u16,
        op: u16,
        body: &[u8],
    ) -> Result<Reply> {
        if op != opcode::STOP && (self.interrupted() || self.closing()) {
            return Err(Error::Cancelled);
        }
        let (dst, session, rev, binding) = match target {
            None if op == opcode::DISCOVER => (1, 0, 0, 0),
            Some(t) if self.topology.as_ref().is_some_and(|g| g.is_current(t)) => (
                t.addr.get(),
                t.generation.session.get(),
                t.generation.topology_rev.get(),
                t.binding.get(),
            ),
            _ => return Err(Error::Stale),
        };
        self.seq = self.seq.checked_add(1).ok_or(Error::SequenceExhausted)?;
        let frame = Frame::new(
            Header {
                kind: Kind::Request,
                flags: 0,
                hops: 4,
                src: 1,
                dst,
                session,
                topology_rev: rev,
                binding,
                seq: self.seq,
                endpoint: ep,
                opcode: op,
            },
            body,
        )?;
        let result = self.transact(&frame);
        if result.is_err() {
            let _ = self.decoder.timeout();
        }
        let response = result?;
        let b = response.body();
        if b.len() < 4 {
            return Err(Error::Malformed("缺少结果头"));
        }
        let status = Status::try_from(u16_at(b, 0)?)?;
        if status != Status::Ok {
            if status == Status::Stale || status == Status::NoRoute {
                self.topology = None;
            }
            return Err(Error::Rejected(status));
        }
        if response.header.flags != 0 && !matches!(op, opcode::DISCOVER | opcode::DESCRIBE) {
            return Err(Error::Malformed("普通响应不能分片"));
        }
        Ok(Reply {
            header: response.header,
            ty: b[2],
            quality: b[3],
            value: b[4..].to_vec(),
        })
    }
}
