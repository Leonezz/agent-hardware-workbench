//! Four modules in a square. Only the Core's network inventory is synthesized
//! here. Per-board descriptors, telemetry, I/O, watchdogs, flash writes, boot and
//! OTA all pass through the production device reducer in g1-device.
use g1_device::sim::SimNode;
use g1_domain::{
    Address, Binding, Discovery, FoundNode, Generation, Link, Session, Side, TopologyRev, Uid,
};
use g1_host::Transport;
use g1_wire::{Decoder, Frame, Header, Kind, LAST, MAX_WIRE, MORE, crc32, opcode};
use std::{
    collections::VecDeque,
    io,
    time::{Duration, Instant},
};

const SESSION: u32 = 1;
const TOPOLOGY: u32 = 2;
const EDGES: [(u16, Side, u16, bool); 4] = [
    (1, Side::E, 2, true),
    (1, Side::S, 3, true),
    (2, Side::S, 4, true),
    (3, Side::E, 4, false),
];

/// Deterministic gateway side of a duplex byte stream. Exposed to enable
/// hardware-independent integration with pseudo-terminals and fault injectors.
pub struct SimBridge {
    decoder: Decoder,
    boards: Vec<SimNode>,
    inventory: Vec<u8>,
}
impl SimBridge {
    pub fn new(public_key: [u8; 32]) -> Self {
        Self {
            decoder: Decoder::new(),
            boards: (1..=4)
                .map(|addr| SimNode::new(addr, addr as u32, SESSION, TOPOLOGY, public_key))
                .collect(),
            inventory: Vec::new(),
        }
    }
    pub fn power_cycle(&mut self, addr: Address) -> bool {
        if let Some(board) = self.boards.get_mut(addr.get() as usize - 1) {
            board.power_cycle();
            true
        } else {
            false
        }
    }
    fn inventory(&self) -> Vec<u8> {
        let addr = |a| Address::try_from(a).expect("fixed fixture address");
        let inventory = Discovery {
            schema: [1, 0],
            generation: Generation {
                session: Session::new(SESSION).unwrap(),
                topology_rev: TopologyRev::new(TOPOLOGY).unwrap(),
            },
            nodes: self
                .boards
                .iter()
                .enumerate()
                .map(|(i, b)| FoundNode {
                    addr: addr(i as u16 + 1),
                    binding: Binding::new(b.binding()).unwrap(),
                    seq_floor: b.seq_floor(),
                    base_uid: Uid::try_from(format!("1000000000000000000000000000{:04x}", i + 1))
                        .unwrap(),
                })
                .collect(),
            links: EDGES
                .iter()
                .map(|&(a, side, b, active)| Link {
                    a: addr(a),
                    side,
                    b: addr(b),
                    active,
                })
                .collect(),
        };
        serde_json::to_vec(&inventory).expect("fixture inventory is representable")
    }
    fn discover(&mut self, req: &Frame) -> Option<Frame> {
        let h = req.header;
        let b = req.body();
        if (
            h.flags,
            h.src,
            h.dst,
            h.endpoint,
            h.session,
            h.topology_rev,
            h.binding,
        ) != (0, 1, 1, 0, 0, 0, 0)
            || b.len() != 10
        {
            return None;
        }
        let rev = u32::from_le_bytes(b[0..4].try_into().ok()?);
        let offset = u32::from_le_bytes(b[4..8].try_into().ok()?) as usize;
        let limit = u16::from_le_bytes(b[8..].try_into().ok()?) as usize;
        if !(1..=236).contains(&limit) {
            return None;
        }
        if (rev, offset) == (0, 0) {
            self.inventory = self.inventory();
        } else if rev != TOPOLOGY {
            return None;
        }
        let total = self.inventory.len();
        if offset >= total {
            return None;
        }
        let end = (offset + limit).min(total);
        let mut body = Vec::with_capacity(20 + limit);
        body.extend_from_slice(&[0, 0, 6, 1]);
        for word in [
            TOPOLOGY,
            offset as u32,
            total as u32,
            crc32(&self.inventory),
        ] {
            body.extend_from_slice(&word.to_le_bytes());
        }
        body.extend_from_slice(&self.inventory[offset..end]);
        Frame::new(
            Header {
                kind: Kind::Response,
                flags: if end == total { LAST } else { MORE },
                session: SESSION,
                topology_rev: TOPOLOGY,
                binding: self.boards[0].binding(),
                ..h
            },
            &body,
        )
        .ok()
    }
    pub fn exchange(&mut self, mut req: Frame, now_ms: u64) -> Option<Frame> {
        for board in &mut self.boards {
            board.tick(now_ms);
        }
        let h = req.header;
        if h.kind != Kind::Request || h.src != 1 || h.seq == 0 {
            return None;
        }
        if h.opcode == opcode::DISCOVER {
            return self.discover(&req);
        }
        let hops = match h.dst {
            1 => 0,
            2 | 3 => 1,
            4 => 2,
            _ => return None,
        };
        req.header.hops = h.hops.checked_sub(hops)?;
        self.boards
            .get_mut(h.dst as usize - 1)?
            .exchange(&req, now_ms)
    }
    pub fn feed(&mut self, bytes: &[u8], now_ms: u64, mut reply: impl FnMut(&[u8])) {
        let mut buf = [0; MAX_WIRE];
        for &b in bytes {
            let Ok(Some(req)) = self.decoder.push(b) else {
                continue;
            };
            if let Some(frame) = self.exchange(req, now_ms)
                && let Ok(n) = frame.encode(&mut buf)
            {
                reply(&buf[..n]);
            }
        }
    }
}

pub struct Loopback {
    gateway: SimBridge,
    queue: VecDeque<u8>,
    origin: Instant,
    fragment: usize,
}
impl Loopback {
    pub fn new(public_key: [u8; 32]) -> Self {
        Self {
            gateway: SimBridge::new(public_key),
            queue: VecDeque::new(),
            origin: Instant::now(),
            fragment: 0,
        }
    }
}
impl Transport for Loopback {
    fn run_signal(&self) -> g1_host::RunSignal {
        g1_host::RunSignal::Emulated
    }
    fn send(&mut self, bytes: &[u8], _: Duration) -> io::Result<()> {
        if !self.queue.is_empty() {
            return Err(io::ErrorKind::WouldBlock.into());
        }
        self.gateway
            .feed(bytes, self.origin.elapsed().as_millis() as u64, |out| {
                self.queue.extend(out)
            });
        Ok(())
    }
    fn receive(&mut self, bytes: &mut [u8], _: Duration) -> io::Result<usize> {
        if self.queue.is_empty() {
            return Err(io::ErrorKind::TimedOut.into());
        }
        // Include splits inside escaped octets, headers, length words and CRCs.
        let sizes = [1, 17, 63, 5, 192, 22];
        let n = sizes[self.fragment].min(self.queue.len()).min(bytes.len());
        self.fragment = (self.fragment + 1) % sizes.len();
        for (slot, value) in bytes.iter_mut().zip(self.queue.drain(..n)) {
            *slot = value;
        }
        Ok(n)
    }
}
