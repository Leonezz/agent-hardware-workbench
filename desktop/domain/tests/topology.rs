use g1_domain::*;

fn addr(n: u16) -> Address {
    n.try_into().unwrap()
}
fn row(n: u16) -> FoundNode {
    FoundNode {
        addr: addr(n),
        base_uid: Uid::try_from(format!("{n:032x}")).unwrap(),
        binding: Binding::new(u32::from(n)).unwrap(),
        seq_floor: 0,
    }
}
fn link(a: u16, b: u16, side: Side, active: bool) -> Link {
    Link {
        a: addr(a),
        b: addr(b),
        side,
        active,
    }
}
fn ring() -> Discovery {
    Discovery {
        schema: [1, 0],
        generation: Generation {
            session: Session::new(1).unwrap(),
            topology_rev: TopologyRev::new(2).unwrap(),
        },
        nodes: (1..=4).map(row).collect(),
        links: vec![
            link(1, 2, Side::E, true),
            link(1, 3, Side::S, true),
            link(2, 4, Side::S, true),
            link(3, 4, Side::E, false),
        ],
    }
}

#[test]
fn physical_loop_has_a_unique_electrical_parent() {
    let top = Topology::try_from(ring()).unwrap();
    assert_eq!(top.node(addr(4)).unwrap().cell, Cell { x: 1, y: 1 });
    assert_eq!(top.route(addr(4)).unwrap(), [addr(1), addr(2), addr(4)]);
    assert_eq!(
        top.adjacent(addr(4), Side::W),
        Some((addr(3), PortRole::Spare))
    );
    assert_eq!(
        top.adjacent(addr(4), Side::N),
        Some((addr(2), PortRole::Parent))
    );
}
#[test]
fn rejects_broadcast_duplicate_ambiguous_and_stale_targets() {
    for reserved in [0, 0xfffe, 0xffff] {
        assert!(Address::try_from(reserved).is_err());
    }
    let mut info = ring();
    let original = Topology::try_from(info.clone())
        .unwrap()
        .node(addr(2))
        .unwrap()
        .target;
    info.nodes[1].binding = Binding::new(22).unwrap();
    assert!(
        !Topology::try_from(info.clone())
            .unwrap()
            .is_current(original)
    );
    info.nodes[1].base_uid = info.nodes[0].base_uid;
    assert_eq!(
        Topology::try_from(info).unwrap_err(),
        TopologyError::Duplicate
    );
    let mut info = ring();
    info.links[3].active = true;
    assert_eq!(
        Topology::try_from(info).unwrap_err(),
        TopologyError::NotTree
    );
    let mut info = ring();
    info.links[3].side = Side::W;
    assert_eq!(
        Topology::try_from(info).unwrap_err(),
        TopologyError::Geometry
    );
    let mut info = ring();
    info.links.clear();
    assert_eq!(
        Topology::try_from(info).unwrap_err(),
        TopologyError::NotTree
    );
}
#[test]
fn rejects_long_routes_and_side_reuse() {
    let mut info = ring();
    info.links[3].side = Side::N;
    assert_eq!(Topology::try_from(info).unwrap_err(), TopologyError::Edge);
    let mut info = ring();
    info.nodes = (1..=6).map(row).collect();
    info.links = (1..=5).map(|i| link(i, i + 1, Side::E, true)).collect();
    assert_eq!(Topology::try_from(info).unwrap_err(), TopologyError::Depth);
}
#[test]
fn rejects_invalid_units_and_aliases() {
    assert!(IntegrationMs::try_from(23).is_err());
    assert!(IntegrationMs::try_from(100).is_ok());
    assert!(IdentifyMs::try_from(0).is_err());
    assert!(IdentifyMs::try_from(5001).is_err());
    assert!(Pin::try_from(8).is_err());
    assert_eq!(Pin::try_from(7).unwrap().endpoint(), 263);
    for bad in [
        "0",
        "00000000000000000000000000000000",
        "ffffffffffffffffffffffffffffffff",
        "+0000000000000000000000000000001",
    ] {
        assert!(Uid::try_from(bad.to_string()).is_err())
    }
    let mut bad = serde_json::to_value(ring()).unwrap();
    bad["session"] = serde_json::json!(0);
    assert!(serde_json::from_value::<Discovery>(bad).is_err());
}
