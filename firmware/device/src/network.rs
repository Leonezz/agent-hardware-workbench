//! 管理面与转发面都不依赖介质。安装新一代路由时保留整张影子表，
//! 不接受未登记子树的上行报文，也不为未知目标做试探性泛洪。
use crate::node::Identity;
use g1_wire::{
    Frame, Kind, Status,
    link::{ALL, PEER, Side},
};

pub const MAX_CHILDREN: usize = 15;
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Entry {
    pub addr: u16,
    pub binding: u32,
    pub uid: [u8; 16],
    pub parent: u16,
    pub side: Side,
    pub seq_floor: u32,
    depth: u8,
    x: i8,
    y: i8,
    first: Side,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Spare {
    pub from: u16,
    pub side: Side,
    pub to: u16,
}
#[derive(Clone, Copy, Debug)]
pub struct Directory {
    root: Identity,
    children: [Option<Entry>; MAX_CHILDREN],
    extras: [Option<Spare>; MAX_CHILDREN],
}
impl Directory {
    pub fn new(root: Identity) -> Result<Self, Status> {
        if root.addr() != 1 {
            return Err(Status::Range);
        }
        Ok(Self {
            root,
            children: [None; MAX_CHILDREN],
            extras: [None; MAX_CHILDREN],
        })
    }
    pub fn root(&self) -> Identity {
        self.root
    }
    pub fn children(&self) -> impl Iterator<Item = &Entry> {
        self.children.iter().flatten()
    }
    pub fn extras(&self) -> impl Iterator<Item = &Spare> {
        self.extras.iter().flatten()
    }
    pub fn find(&self, addr: u16) -> Option<&Entry> {
        self.children().find(|e| e.addr == addr)
    }
    fn cell(&self, addr: u16) -> Result<(i8, i8, u8), Status> {
        if addr == 1 {
            return Ok((0, 0, 0));
        }
        self.find(addr)
            .map(|e| (e.x, e.y, e.depth))
            .ok_or(Status::NoRoute)
    }
    fn adjacent(&self, addr: u16, side: Side) -> Result<(i8, i8, u8), Status> {
        let (x, y, d) = self.cell(addr)?;
        let (dx, dy) = match side {
            Side::North => (0, -1),
            Side::East => (1, 0),
            Side::South => (0, 1),
            Side::West => (-1, 0),
        };
        Ok((x + dx, y + dy, d + 1))
    }
    pub fn attach(
        &mut self,
        parent: u16,
        side: Side,
        addr: u16,
        binding: u32,
        uid: [u8; 16],
    ) -> Result<(), Status> {
        if !(2..PEER).contains(&addr) || binding == 0 || uid == [0; 16] || uid == [255; 16] {
            return Err(Status::Range);
        }
        let (x, y, depth) = self.adjacent(parent, side)?;
        if depth > 4 {
            return Err(Status::Range);
        }
        if *self.root.uid() == uid
            || (x, y) == (0, 0)
            || self
                .children()
                .any(|e| e.uid == uid || e.addr == addr || (e.x, e.y) == (x, y))
        {
            return Err(Status::Conflict);
        }
        let first = self.find(parent).map_or(side, |p| p.first);
        let slot = self
            .children
            .iter_mut()
            .find(|e| e.is_none())
            .ok_or(Status::NoBudget)?;
        *slot = Some(Entry {
            addr,
            binding,
            uid,
            parent,
            side,
            depth,
            x,
            y,
            first,
            seq_floor: 0,
        });
        Ok(())
    }
    pub fn standby(&mut self, from: u16, side: Side, to: u16) -> Result<(), Status> {
        let (x, y, _) = self.adjacent(from, side)?;
        let (tx, ty, _) = self.cell(to)?;
        let conflict = |a, b| (a, b) == (from, to) || (a, b) == (to, from);
        if (x, y) != (tx, ty)
            || self.children().any(|e| conflict(e.parent, e.addr))
            || self.extras().any(|e| conflict(e.from, e.to))
        {
            return Err(Status::Conflict);
        }
        *self
            .extras
            .iter_mut()
            .find(|e| e.is_none())
            .ok_or(Status::NoBudget)? = Some(Spare { from, side, to });
        Ok(())
    }
    pub fn note_write(&mut self, addr: u16, seq: u32) {
        if let Some(e) = self.children.iter_mut().flatten().find(|e| e.addr == addr) {
            e.seq_floor = e.seq_floor.max(seq);
        }
    }
    /// USB 进入根节点本身不耗 E28 跳数。第一个管理边由根发出。
    pub fn downstream(&self, f: &Frame) -> Result<Side, Status> {
        let h = f.header;
        if !matches!(h.kind, Kind::Request | Kind::Credit)
            || h.src != 1
            || h.flags != 0
            || h.seq == 0
        {
            return Err(Status::BadFormat);
        }
        let child = self.find(h.dst).ok_or(Status::NoRoute)?;
        if (h.session, h.topology_rev, h.binding)
            != (self.root.session(), self.root.topology_rev(), child.binding)
        {
            return Err(Status::Stale);
        }
        if h.hops < child.depth {
            return Err(Status::NoRoute);
        }
        Ok(child.first)
    }
    pub fn upstream(&self, via: Side, f: &Frame) -> Result<(), Status> {
        let h = f.header;
        if !matches!(h.kind, Kind::Response | Kind::Data | Kind::Event) || h.dst != 1 || h.seq == 0
        {
            return Err(Status::BadFormat);
        }
        let e = self.find(h.src).ok_or(Status::NoRoute)?;
        if via != e.first {
            return Err(Status::NoRoute);
        }
        if (h.session, h.topology_rev, h.binding)
            != (self.root.session(), self.root.topology_rev(), e.binding)
        {
            return Err(Status::Stale);
        }
        Ok(())
    }
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Route {
    Local,
    Forward(Side),
    Notify(u8),
    Duplicate,
}
#[derive(Clone, Copy, Debug)]
struct Table {
    rev: u32,
    rows: [Option<(u16, Side)>; MAX_CHILDREN],
}
impl Table {
    fn next(&self, addr: u16) -> Result<Side, Status> {
        self.rows
            .iter()
            .flatten()
            .find(|e| e.0 == addr)
            .map(|e| e.1)
            .ok_or(Status::NoRoute)
    }
}
pub struct Router {
    parent: Side,
    id: Identity,
    children: u8,
    active: Table,
    pending: Option<Table>,
    last_notice: u32,
}
impl Router {
    pub fn new(id: Identity, parent: Side, children: u8) -> Result<Self, Status> {
        if id.addr() == 1 || children & 0xf0 != 0 || children & parent.bit() != 0 {
            return Err(Status::Conflict);
        }
        Ok(Self {
            parent,
            id,
            children,
            active: Table {
                rev: id.topology_rev(),
                rows: [None; MAX_CHILDREN],
            },
            pending: None,
            last_notice: 0,
        })
    }
    pub fn stage(&mut self, d: &[u8]) -> Result<(), Status> {
        if d.len() < 5 || d[4] as usize > MAX_CHILDREN || d.len() != 5 + 3 * d[4] as usize {
            return Err(Status::BadFormat);
        }
        let rev = u32::from_le_bytes(d[..4].try_into().unwrap());
        if rev <= self.active.rev {
            return Err(Status::Stale);
        }
        let mut table = Table {
            rev,
            rows: [None; MAX_CHILDREN],
        };
        let mut mask = 0;
        for (i, triple) in d[5..].as_chunks::<3>().0.iter().enumerate() {
            let addr = u16::from_le_bytes([triple[0], triple[1]]);
            let side = Side::try_from(triple[2]).map_err(|_| Status::Range)?;
            if !(2..PEER).contains(&addr)
                || addr == self.id.addr()
                || self.children & side.bit() == 0
                || table.next(addr).is_ok()
            {
                return Err(Status::Conflict);
            }
            table.rows[i] = Some((addr, side));
            mask |= side.bit();
        }
        if mask != self.children {
            return Err(Status::NoRoute);
        }
        if let Some(old) = self.pending
            && (old.rev != rev || old.rows != table.rows)
        {
            return Err(Status::Conflict);
        }
        self.pending = Some(table);
        Ok(())
    }
    pub fn activate(&mut self, next: u32) -> Result<Identity, Status> {
        if self.active.rev == next && self.pending.is_none() {
            return Ok(self.id);
        }
        let table = self
            .pending
            .filter(|s| s.rev == next)
            .ok_or(Status::Stale)?;
        self.id = Identity::new(
            self.id.addr(),
            self.id.binding(),
            self.id.session(),
            next,
            *self.id.uid(),
        )?;
        self.pending = None;
        self.active = table;
        self.last_notice = 0;
        Ok(self.id)
    }
    pub fn handle(&mut self, incoming: Side, f: &mut Frame) -> Result<Route, Status> {
        let h = f.header;
        if self.pending.is_some() {
            return Err(Status::Busy);
        }
        if h.seq == 0 || (h.session, h.topology_rev) != (self.id.session(), self.active.rev) {
            return Err(Status::Stale);
        }
        if h.kind == Kind::Notify {
            if incoming != self.parent
                || h.src != 1
                || h.dst != ALL
                || h.endpoint != 0
                || h.binding != 0
                || h.flags != 0
                || !matches!(h.opcode, 1 | 2)
                || f.body().len() != 4
            {
                return Err(Status::BadFormat);
            }
            if h.seq <= self.last_notice {
                return Ok(Route::Duplicate);
            }
            self.last_notice = h.seq;
            if h.hops == 1 || self.children == 0 {
                return Ok(Route::Notify(0));
            }
            f.header.hops -= 1;
            return Ok(Route::Notify(self.children));
        }
        let via = if incoming == self.parent {
            if h.src != 1
                || !matches!(h.kind, Kind::Request | Kind::Credit)
                || h.flags != 0
                || h.binding == 0
            {
                return Err(Status::NoRoute);
            }
            if h.dst == self.id.addr() {
                return if h.binding == self.id.binding() {
                    Ok(Route::Local)
                } else {
                    Err(Status::Stale)
                };
            }
            self.active.next(h.dst)?
        } else {
            if h.dst != 1
                || !matches!(h.kind, Kind::Response | Kind::Data | Kind::Event)
                || h.binding == 0
                || self.active.next(h.src)? != incoming
            {
                return Err(Status::NoRoute);
            }
            self.parent
        };
        if h.hops <= 1 {
            return Err(Status::NoRoute);
        }
        f.header.hops -= 1;
        Ok(Route::Forward(via))
    }
}
