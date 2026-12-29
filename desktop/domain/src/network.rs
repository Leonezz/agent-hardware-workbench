use crate::{Address, Binding, Generation, Target, Uid};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use thiserror::Error;

pub const MAX_NODES: usize = 16;
pub const MAX_HOPS: u8 = 4;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize, Hash)]
pub enum Side {
    N,
    E,
    S,
    W,
}
impl Side {
    pub const ALL: [Self; 4] = [Self::N, Self::E, Self::S, Self::W];
    pub fn opposite(self) -> Self {
        match self {
            Self::N => Self::S,
            Self::S => Self::N,
            Self::E => Self::W,
            Self::W => Self::E,
        }
    }
    pub fn label(self) -> &'static str {
        match self {
            Self::N => "北",
            Self::E => "东",
            Self::S => "南",
            Self::W => "西",
        }
    }
    fn delta(self) -> (i8, i8) {
        match self {
            Self::N => (0, -1),
            Self::E => (1, 0),
            Self::S => (0, 1),
            Self::W => (-1, 0),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Default)]
pub struct Cell {
    pub x: i8,
    pub y: i8,
}
impl Cell {
    fn adjacent(self, edge: Side) -> Self {
        let (dx, dy) = edge.delta();
        Self {
            x: self.x + dx,
            y: self.y + dy,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FoundNode {
    pub addr: Address,
    pub binding: Binding,
    pub base_uid: Uid,
    #[serde(default)]
    pub seq_floor: u32,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize)]
pub struct Link {
    /// On an active edge only, A is the parent and B the child.
    pub a: Address,
    pub side: Side,
    pub b: Address,
    pub active: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Discovery {
    pub schema: [u16; 2],
    #[serde(flatten)]
    pub generation: Generation,
    pub nodes: Vec<FoundNode>,
    pub links: Vec<Link>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Error)]
pub enum TopologyError {
    #[error("不支持的枚举协议主版本 {0}")]
    Schema(u16),
    #[error("需要一个 Core 和 0 到 15 个普通节点")]
    Size,
    #[error("短址或物理身份重复")]
    Duplicate,
    #[error("无效的连接端点或同一边重复使用")]
    Edge,
    #[error("供电需要一棵单根树，不能多父、孤立或闭环")]
    NotTree,
    #[error("路径超过四跳")]
    Depth,
    #[error("坐标重叠或备用边位置不一致")]
    Geometry,
}

#[derive(Debug, Clone, Copy, Serialize)]
pub struct Node {
    #[serde(flatten)]
    pub target: Target,
    pub cell: Cell,
    pub hops: u8,
    pub parent: Option<Address>,
}

#[derive(Debug, Clone, Serialize)]
pub struct Topology {
    generation: Generation,
    nodes: BTreeMap<Address, Node>,
    links: Vec<Link>,
    seq_floor: u32,
}

impl TryFrom<Discovery> for Topology {
    type Error = TopologyError;
    fn try_from(inventory: Discovery) -> Result<Self, Self::Error> {
        use TopologyError as E;
        if inventory.schema[0] != 1 {
            return Err(E::Schema(inventory.schema[0]));
        }
        if inventory.nodes.is_empty()
            || inventory.nodes.len() > MAX_NODES
            || inventory.links.len() > 2 * MAX_NODES
        {
            return Err(E::Size);
        }
        let mut members = BTreeMap::new();
        let mut uids = BTreeSet::new();
        let mut seq_floor = 0;
        for n in inventory.nodes {
            seq_floor = seq_floor.max(n.seq_floor);
            if !uids.insert(n.base_uid) || members.insert(n.addr, n).is_some() {
                return Err(E::Duplicate);
            }
        }
        if !members.contains_key(&Address::ROOT) {
            return Err(E::Size);
        }
        let mut edges = BTreeSet::new();
        let mut children = BTreeSet::new();
        for l in &inventory.links {
            if l.a == l.b
                || !members.contains_key(&l.a)
                || !members.contains_key(&l.b)
                || !edges.insert((l.a, l.side))
                || !edges.insert((l.b, l.side.opposite()))
            {
                return Err(E::Edge);
            }
            if l.active && (l.b == Address::ROOT || !children.insert(l.b)) {
                return Err(E::NotTree);
            }
        }
        let mut frontier = VecDeque::from([(Address::ROOT, Cell::default(), 0, None)]);
        let mut cells = BTreeSet::new();
        let mut nodes = BTreeMap::new();
        while let Some((addr, cell, hops, parent)) = frontier.pop_front() {
            if !cells.insert(cell) {
                return Err(E::Geometry);
            }
            if hops > MAX_HOPS {
                return Err(E::Depth);
            }
            let n = &members[&addr];
            let target = Target {
                generation: inventory.generation,
                addr,
                binding: n.binding,
                uid: n.base_uid,
            };
            nodes.insert(
                addr,
                Node {
                    target,
                    cell,
                    hops,
                    parent,
                },
            );
            for l in inventory.links.iter().filter(|l| l.active && l.a == addr) {
                frontier.push_back((l.b, cell.adjacent(l.side), hops + 1, Some(addr)));
            }
        }
        if nodes.len() != members.len() {
            return Err(E::NotTree);
        }
        for l in &inventory.links {
            if nodes[&l.a].cell.adjacent(l.side) != nodes[&l.b].cell {
                return Err(E::Geometry);
            }
        }
        Ok(Self {
            generation: inventory.generation,
            nodes,
            links: inventory.links,
            seq_floor,
        })
    }
}

impl Topology {
    pub fn generation(&self) -> Generation {
        self.generation
    }
    pub fn nodes(&self) -> impl ExactSizeIterator<Item = &Node> {
        self.nodes.values()
    }
    pub fn links(&self) -> &[Link] {
        &self.links
    }
    pub fn node(&self, addr: Address) -> Option<&Node> {
        self.nodes.get(&addr)
    }
    pub fn by_uid(&self, uid: Uid) -> Option<Target> {
        self.nodes().find(|n| n.target.uid == uid).map(|n| n.target)
    }
    pub fn seq_floor(&self) -> u32 {
        self.seq_floor
    }
    pub fn is_current(&self, t: Target) -> bool {
        self.node(t.addr).is_some_and(|n| n.target == t)
    }
    pub fn adjacent(&self, addr: Address, side: Side) -> Option<(Address, PortRole)> {
        self.links.iter().find_map(|l| {
            if l.a == addr && l.side == side {
                Some((
                    l.b,
                    if l.active {
                        PortRole::Child
                    } else {
                        PortRole::Spare
                    },
                ))
            } else if l.b == addr && l.side.opposite() == side {
                Some((
                    l.a,
                    if l.active {
                        PortRole::Parent
                    } else {
                        PortRole::Spare
                    },
                ))
            } else {
                None
            }
        })
    }
    pub fn route(&self, dest: Address) -> Option<Vec<Address>> {
        let mut node = self.node(dest)?;
        let mut path = vec![node.target.addr];
        while let Some(parent) = node.parent {
            path.push(parent);
            node = self.node(parent)?;
        }
        path.reverse();
        Some(path)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub enum PortRole {
    Parent,
    Child,
    Spare,
}
