//! 双板带电夹具的直连子集。只接受一个实测父口，不执行供电协商或输出动作。
//! 不因 HELLO 就公布地址，依次确认 ADOPT、空子路由、ACTIVATE 后才开放业务。
use crate::{
    network::Directory,
    node::{Identity, Node},
};
use g1_wire::{
    Frame, Header, Kind, Status,
    link::{self, Ack, Adopt, Hello, KeepAlive, Role, Side},
    power::RESULT,
};

const ROUTE: u16 = 4;
const ACTIVATE: u16 = 5;
const CHILD: u16 = 2;
const HELLO_MS: u64 = 50;
const LIVE_MS: u64 = 150;
// 扇区擦除可能越过心跳窗口。只保留控制面，不给额外的驱动时间。
const DROP_MS: u64 = 1200;
/// 仅写入类 OTA 的转发超时。主机使用 10 s；维护窗口 9 s 后强制重建。
pub const OTA_RELAY_MS: u64 = 8000;
const HOLD_MS: u64 = 9000;
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum State {
    Idle,
    Seen,
    Adopting,
    Routing,
    Activating,
    Active,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Hold {
    Free,
    Local { until: u64 },
    // 板内操作已结束，UART 已恢复。连续写本板无需等待下一次对端心跳。
    AwaitHello { until: u64 },
    Peer { until: u64 },
}
impl Hold {
    fn timed_out(self, now: u64, last_rx: u64) -> bool {
        match self {
            Self::Free => now.saturating_sub(last_rx) >= DROP_MS,
            Self::Local { until } | Self::AwaitHello { until } | Self::Peer { until } => {
                now >= until
            }
        }
    }
}

#[derive(Clone, Copy)]
struct Peer {
    uid: [u8; 16],
    boot: u64,
    session: u32,
    rev: u32,
    binding: u32,
}
pub struct Pair {
    boot: u64,
    peer: Option<Peer>,
    state: State,
    side: Option<Side>,
    seq: u32,
    last_rx: u64,
    next_hello: u64,
    deadline: u64,
    wait_seq: u32,
    hold: Hold,
    last_link_seq: u32,
}
impl Pair {
    pub fn new(boot: u64) -> Self {
        Self {
            boot,
            peer: None,
            state: State::Idle,
            side: None,
            seq: 0,
            last_rx: 0,
            next_hello: 0,
            deadline: 0,
            wait_seq: 0,
            hold: Hold::Free,
            last_link_seq: 0,
        }
    }
    pub fn active(&self) -> bool {
        self.state == State::Active
    }
    pub fn side(&self) -> Option<Side> {
        self.side
    }
    pub fn live(&self, now: u64) -> bool {
        self.active()
            && self.hold == Hold::Free
            && now.checked_sub(self.last_rx).is_some_and(|v| v < LIVE_MS)
    }
    /// 只有对端新 HELLO 或重新配对才能结束对端维护。
    /// 本地主机 8 s 超时、一个迟到的业务响应都不等于远端 UART 已恢复。
    pub fn peer_busy(&self) -> bool {
        matches!(self.hold, Hold::Peer { .. })
    }
    fn hold(&mut self, node: &mut Node, now: u64, local: bool) {
        node.stop();
        let until = now.saturating_add(HOLD_MS);
        self.hold = if local {
            Hold::Local { until }
        } else {
            Hold::Peer { until }
        };
        self.next_hello = now;
    }
    /// 长操作之前一端发给另一端。重传或旧绑定不能取得延时，期间禁止驱动。
    pub fn maintenance_notice(&mut self, node: &mut Node, now: u64) -> Result<Frame, Status> {
        if matches!(self.hold, Hold::Local { .. } | Hold::Peer { .. }) {
            return Err(Status::Busy);
        }
        if !self.active() || node.permitted() || node.fault_bits() != 0 {
            return Err(Status::Inhibited);
        }
        if now < self.last_rx || self.hold.timed_out(now, self.last_rx) {
            return Err(Status::Stale);
        }
        let h = self.header(node.identity())?;
        let k = KeepAlive {
            boot: self.boot,
            state: link::MAINTENANCE,
            fault: 0,
        };
        self.hold(node, now, true);
        link::local(h, link::KEEPALIVE, &k.encode()).map_err(|_| Status::BadFormat)
    }
    /// 不伪造最后一次心跳。恢复普通 1.2 s 断连条件，并要求收到新 HELLO。
    pub fn after_maintenance(&mut self, now: u64) -> Result<(), Status> {
        let Hold::Local { until } = self.hold else {
            return Err(Status::Stale);
        };
        if now >= until {
            return Err(Status::Stale);
        }
        self.hold = Hold::AwaitHello {
            until: until.min(now.saturating_add(DROP_MS)),
        };
        self.next_hello = now;
        Ok(())
    }
    pub fn disconnect(&mut self, node: &mut Node) -> Result<(), Status> {
        self.state = State::Idle;
        self.peer = None;
        self.side = None;
        self.next_hello = 0;
        self.hold = Hold::Free;
        self.last_link_seq = 0;
        node.stop();
        let id = node.identity();
        if id.addr() == 1 && node.directory().is_some() {
            let next = Identity::new(
                1,
                id.binding(),
                id.session(),
                id.topology_rev().checked_add(1).ok_or(Status::Range)?,
                *id.uid(),
            )?;
            node.rebind(next)?;
        }
        Ok(())
    }
    fn header(&mut self, id: Identity) -> Result<Header, Status> {
        self.seq = self.seq.checked_add(1).ok_or(Status::Range)?;
        Ok(Header {
            kind: Kind::Link,
            hops: 1,
            flags: 0,
            src: id.addr(),
            dst: link::PEER,
            session: id.session(),
            topology_rev: id.topology_rev(),
            binding: id.binding(),
            seq: self.seq,
            endpoint: 0,
            opcode: link::HELLO,
        })
    }
    /// 只有在硬件确认唯一在位、根角色、父口选择及两端已上电的夹具条件下传 Some。
    pub fn tick(
        &mut self,
        node: &mut Node,
        side: Option<Side>,
        now: u64,
    ) -> Result<Option<Frame>, Status> {
        if self.boot == 0 {
            return Err(Status::Fault);
        }
        let timed = if self.active() {
            now < self.last_rx || self.hold.timed_out(now, self.last_rx)
        } else {
            self.peer.is_some() && now >= self.deadline
        };
        if self.side != side || timed {
            self.disconnect(node)?;
            self.side = side;
        }
        if self.active() && !self.live(now) {
            node.stop();
        }
        let Some(side) = side else {
            return Ok(None);
        };
        if matches!(self.hold, Hold::Local { .. }) || now < self.next_hello {
            return Ok(None);
        }
        self.next_hello = now.saturating_add(HELLO_MS);
        let id = node.identity();
        let root = id.addr() == 1;
        let mut h = self.header(id)?;
        let root_uid = if root {
            *id.uid()
        } else if self.active() {
            self.peer.ok_or(Status::Fault)?.uid
        } else {
            h.src = 0;
            h.binding = 0;
            h.session = 0;
            h.topology_rev = 0;
            [0; 16]
        };
        let hello = Hello {
            uid: *id.uid(),
            boot: self.boot,
            port: side,
            parent: if root { None } else { Some(side) },
            root: root_uid,
            versions: 1,
            rates: 1,
            role: if !self.active() {
                Role::Listen
            } else if root {
                Role::Child
            } else {
                Role::Parent
            },
        };
        Ok(Some(
            link::local(h, link::HELLO, &hello.encode()).map_err(|_| Status::BadFormat)?,
        ))
    }
    pub fn receive(
        &mut self,
        node: &mut Node,
        side: Side,
        now: u64,
        f: &Frame,
    ) -> Result<Option<Frame>, Status> {
        if self.side != Some(side) {
            return Err(Status::NoRoute);
        }
        let h = f.header;
        if h.hops != 1
            || h.flags != 0
            || h.seq == 0
            || h.endpoint != 0
            || !matches!(h.kind, Kind::Link | Kind::Mgmt)
            || (h.kind == Kind::Link && h.dst != link::PEER)
        {
            return Err(Status::BadFormat);
        }
        // 板内 Flash 操作不能被旧队列中的 HELLO 或对端通知提前解锁。
        if matches!(self.hold, Hold::Local { .. })
            || self.peer_busy() && h.kind == Kind::Link && h.opcode == link::KEEPALIVE
        {
            return Err(Status::Busy);
        }
        let outcome = self.incoming(node, side, now, h, f.body());
        if outcome.is_err() {
            self.disconnect(node)?;
        }
        outcome
    }
    fn incoming(
        &mut self,
        node: &mut Node,
        side: Side,
        now: u64,
        h: Header,
        d: &[u8],
    ) -> Result<Option<Frame>, Status> {
        let id = node.identity();
        let root = id.addr() == 1;
        if self.active() && h.kind == Kind::Link && h.opcode == link::KEEPALIVE {
            let k = KeepAlive::decode(d).map_err(|_| Status::BadFormat)?;
            let peer = self.peer.ok_or(Status::Stale)?;
            if k.boot != peer.boot
                || h.seq <= self.last_link_seq
                || (h.session, h.topology_rev, h.binding)
                    != (id.session(), id.topology_rev(), peer.binding)
                || h.src != if root { CHILD } else { 1 }
            {
                return Err(Status::Stale);
            }
            if k.state != link::MAINTENANCE || k.fault != 0 {
                return Err(Status::Inhibited);
            }
            self.last_link_seq = h.seq;
            self.hold(node, now, false);
            return Ok(None);
        }
        if h.kind == Kind::Link && h.opcode == link::HELLO {
            let peer = Hello::decode(d).map_err(|_| Status::BadFormat)?;
            if peer.port != side.opposite()
                || peer.uid == *id.uid()
                || (root && peer.parent != Some(peer.port))
                || (!root
                    && (peer.parent.is_some()
                        || peer.root != peer.uid
                        || h.src != 1
                        || h.session == 0
                        || h.topology_rev == 0
                        || h.binding == 0))
            {
                return Err(Status::Conflict);
            }
            if let Some(old) = self.peer
                && (old.uid != peer.uid || old.boot != peer.boot)
            {
                return Err(Status::Stale);
            }
            if self.active() {
                let p = self.peer.ok_or(Status::Fault)?;
                if (h.session, h.topology_rev) != (id.session(), id.topology_rev())
                    || (root
                        && (h.src != CHILD || h.binding != p.binding || peer.root != *id.uid()))
                    || (!root && (h.binding != p.binding || h.src != 1))
                {
                    return Err(Status::Stale);
                }
                if h.seq <= self.last_link_seq {
                    return Err(Status::Stale);
                }
                self.last_link_seq = h.seq;
                self.hold = Hold::Free;
                self.last_rx = now;
                return Ok(None);
            }
            if self.state != State::Idle {
                return Ok(None);
            }
            self.deadline = now.saturating_add(600);
            if !root {
                self.peer = Some(Peer {
                    uid: peer.uid,
                    boot: peer.boot,
                    session: h.session,
                    rev: h.topology_rev,
                    binding: h.binding,
                });
                self.state = State::Seen;
                return Ok(None);
            }
            if h.src != 0
                || h.session != 0
                || h.binding != 0
                || h.topology_rev != 0
                || peer.root != [0; 16]
            {
                return Err(Status::Conflict);
            }
            let reply = self.header(id)?;
            self.wait_seq = reply.seq;
            let binding = reply.seq;
            self.peer = Some(Peer {
                uid: peer.uid,
                boot: peer.boot,
                session: id.session(),
                rev: id.topology_rev(),
                binding,
            });
            let a = Adopt {
                uid: peer.uid,
                boot: peer.boot,
                addr: CHILD,
                binding,
                parent_addr: 1,
                parent_port: side,
                child_port: peer.port,
            };
            self.state = State::Adopting;
            return Ok(Some(
                link::local(reply, link::ADOPT, &a.encode()).map_err(|_| Status::BadFormat)?,
            ));
        }
        let p = self.peer.ok_or(Status::Stale)?;
        let next = p.rev.checked_add(1).ok_or(Status::Range)?;
        if h.session != p.session {
            return Err(Status::Stale);
        }
        if root {
            if h.src != CHILD || h.seq != self.wait_seq || h.binding != p.binding {
                return Err(Status::Stale);
            }
            let ack = Ack::decode(d).map_err(|_| Status::BadFormat)?;
            if ack.status != Status::Ok {
                return Err(ack.status);
            }
            let (op, body_len) = match (
                self.state,
                h.kind,
                h.opcode,
                ack.operation,
                h.dst,
                h.topology_rev,
            ) {
                (State::Adopting, Kind::Link, link::ACK, link::ADOPT, link::PEER, r)
                    if r == p.rev =>
                {
                    (ROUTE, 5)
                }
                (State::Routing, Kind::Mgmt, RESULT, ROUTE, 1, r) if r == p.rev => (ACTIVATE, 4),
                (State::Activating, Kind::Mgmt, RESULT, ACTIVATE, 1, r) if r == next => {
                    let new_id = Identity::new(1, id.binding(), p.session, next, *id.uid())?;
                    let mut dir = Directory::new(new_id)?;
                    dir.attach(1, side, CHILD, p.binding, p.uid)?;
                    node.publish(dir)?;
                    self.state = State::Active;
                    self.last_rx = now;
                    self.next_hello = now;
                    return Ok(None);
                }
                _ => return Err(Status::Stale),
            };
            let mut d = [0; 5];
            d[..4].copy_from_slice(&next.to_le_bytes());
            let reply = Header {
                kind: Kind::Mgmt,
                opcode: op,
                dst: CHILD,
                binding: p.binding,
                ..self.header(id)?
            };
            self.wait_seq = reply.seq;
            self.state = if op == ROUTE {
                State::Routing
            } else {
                State::Activating
            };
            return Ok(Some(
                Frame::new(reply, &d[..body_len]).map_err(|_| Status::BadFormat)?,
            ));
        }
        if h.src != 1 || h.topology_rev != p.rev {
            return Err(Status::Stale);
        }
        let mut reply = match (self.state, h.kind, h.opcode) {
            (State::Seen, Kind::Link, link::ADOPT) if h.binding == p.binding => {
                let a = Adopt::decode(d).map_err(|_| Status::BadFormat)?;
                if a.uid != *id.uid()
                    || a.boot != self.boot
                    || a.addr != CHILD
                    || a.parent_addr != 1
                    || a.child_port != side
                {
                    return Err(Status::Conflict);
                }
                node.rebind(Identity::new(
                    CHILD,
                    a.binding,
                    p.session,
                    p.rev,
                    *id.uid(),
                )?)?;
                self.state = State::Routing;
                Header {
                    kind: Kind::Link,
                    opcode: link::ACK,
                    dst: link::PEER,
                    ..self.header(node.identity())?
                }
            }
            (State::Routing, Kind::Mgmt, ROUTE)
                if h.dst == CHILD
                    && h.binding == id.binding()
                    && d.len() == 5
                    && d[..4] == next.to_le_bytes()
                    && d[4] == 0 =>
            {
                self.state = State::Activating;
                Header {
                    kind: Kind::Mgmt,
                    opcode: RESULT,
                    dst: 1,
                    ..self.header(id)?
                }
            }
            (State::Activating, Kind::Mgmt, ACTIVATE)
                if h.dst == CHILD && h.binding == id.binding() && d == next.to_le_bytes() =>
            {
                node.rebind(Identity::new(
                    CHILD,
                    id.binding(),
                    p.session,
                    next,
                    *id.uid(),
                )?)?;
                self.state = State::Active;
                self.next_hello = now.saturating_add(HELLO_MS);
                self.last_rx = now;
                Header {
                    kind: Kind::Mgmt,
                    opcode: RESULT,
                    dst: 1,
                    ..self.header(node.identity())?
                }
            }
            _ => return Err(Status::Stale),
        };
        reply.seq = h.seq;
        let ack = Ack {
            operation: h.opcode,
            status: Status::Ok,
            detail: 0,
        };
        Ok(Some(
            Frame::new(reply, &ack.encode()).map_err(|_| Status::BadFormat)?,
        ))
    }
}
