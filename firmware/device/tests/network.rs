use g1_device::{
    guard::{Feedback, checksum},
    network::{Directory, Route, Router},
    node::Identity,
    power::{Lease, Probe, ProbeStage},
    stream::{Config, State, Stream},
};
use g1_wire::{
    Frame, GAP, Header, Kind, LAST, Status,
    link::{
        Ack, Adopt, Hello, Role,
        Side::{self, *},
    },
    power::{Phase, Rail, Record, Renewal},
};
fn id(addr: u16) -> Identity {
    Identity::new(addr, addr as u32 + 100, 7, 2, [addr as u8; 16]).unwrap()
}
fn header() -> Header {
    Header {
        kind: Kind::Request,
        hops: 4,
        flags: 0,
        src: 1,
        dst: 4,
        session: 7,
        topology_rev: 2,
        binding: 104,
        seq: 3,
        endpoint: 256,
        opcode: 3,
    }
}
fn safe() -> Feedback {
    let mut raw = [0x5a, 0xc5, 15, 15, 15, 0, 7, 0];
    raw[7] = checksum(&raw[..7]);
    Feedback::decode(raw, 7).unwrap()
}
#[test]
fn ring_has_one_spare_edge_and_unicast_is_not_flooded() {
    let mut net = Directory::new(id(1)).unwrap();
    net.attach(1, East, 2, 102, [2; 16]).unwrap();
    net.attach(1, South, 3, 103, [3; 16]).unwrap();
    net.attach(2, South, 4, 104, [4; 16]).unwrap();
    net.standby(3, East, 4).unwrap();
    assert_eq!(net.extras().count(), 1);
    assert_eq!(net.attach(3, East, 5, 105, [5; 16]), Err(Status::Conflict));
    assert_eq!(net.attach(2, East, 5, 105, [4; 16]), Err(Status::Conflict));
    let mut req = Frame::new(header(), &[1, 0]).unwrap();
    assert_eq!(net.downstream(&req), Ok(East));
    req.header.binding += 1;
    assert_eq!(net.downstream(&req), Err(Status::Stale));
    req.header.binding -= 1;
    req.header.hops = 1;
    assert_eq!(net.downstream(&req), Err(Status::NoRoute));
    req.header.hops = 4;
    req.header.dst = 15;
    assert_eq!(net.downstream(&req), Err(Status::NoRoute));
    req.header = Header {
        kind: Kind::Response,
        src: 4,
        dst: 1,
        ..header()
    };
    assert_eq!(net.upstream(South, &req), Err(Status::NoRoute));
    assert_eq!(net.upstream(East, &req), Ok(()));
    for n in 5..=6 {
        net.attach(n - 1, South, n, 100 + n as u32, [n as u8; 16])
            .unwrap();
    }
    assert_eq!(net.attach(6, South, 7, 107, [7; 16]), Err(Status::Range));
}
#[test]
fn atomic_routes_fail_closed_on_wrong_ingress_and_ttl() {
    let mut route = Router::new(id(2), West, South.bit()).unwrap();
    assert_eq!(
        route.stage(&[3, 0, 0, 0, 1, 4, 0, West as u8]),
        Err(Status::Conflict)
    );
    route.stage(&[3, 0, 0, 0, 1, 4, 0, South as u8]).unwrap();
    let mut f = Frame::new(header(), &[1, 0]).unwrap();
    assert_eq!(route.handle(West, &mut f), Err(Status::Busy));
    assert_eq!(route.activate(2), Err(Status::Stale));
    route.activate(3).unwrap();
    assert_eq!(route.handle(West, &mut f), Err(Status::Stale));
    f.header.topology_rev = 3;
    assert_eq!(route.handle(West, &mut f), Ok(Route::Forward(South)));
    assert_eq!(f.header.hops, 3);
    f.header.hops = 1;
    assert_eq!(route.handle(West, &mut f), Err(Status::NoRoute));
    f.header.dst = 2;
    f.header.binding = 102;
    assert_eq!(route.handle(West, &mut f), Ok(Route::Local));
    f.header = Header {
        kind: Kind::Response,
        topology_rev: 3,
        src: 4,
        dst: 1,
        ..header()
    };
    assert_eq!(route.handle(North, &mut f), Err(Status::NoRoute));
    assert_eq!(route.handle(South, &mut f), Ok(Route::Forward(West)));
    let mut notice = Frame::new(
        Header {
            kind: Kind::Notify,
            binding: 0,
            topology_rev: 3,
            dst: 0xffff,
            opcode: 1,
            endpoint: 0,
            ..header()
        },
        &4u32.to_le_bytes(),
    )
    .unwrap();
    assert_eq!(
        route.handle(West, &mut notice),
        Ok(Route::Notify(South.bit()))
    );
    assert_eq!(route.handle(West, &mut notice), Ok(Route::Duplicate));
    notice.header.opcode = 4;
    notice.header.seq += 1;
    assert_eq!(route.handle(West, &mut notice), Err(Status::BadFormat));
}
#[test]
fn hello_and_adopt_validate_roles_ports_and_lengths() {
    for port in Side::ALL {
        let hello = Hello {
            uid: [1; 16],
            root: [9; 16],
            boot: 7,
            port,
            parent: Some(West),
            versions: 1,
            rates: 1,
            role: Role::Listen,
        };
        let raw = hello.encode();
        assert_eq!(Hello::decode(&raw), Ok(hello));
        for n in 0..raw.len() {
            assert!(Hello::decode(&raw[..n]).is_err());
        }
        let mut invalid = raw;
        invalid[47] = 6;
        assert!(Hello::decode(&invalid).is_err());
        let adopt = Adopt {
            uid: [1; 16],
            boot: 7,
            addr: 4,
            binding: 103,
            parent_addr: 1,
            parent_port: port,
            child_port: port.opposite(),
        };
        assert_eq!(Adopt::decode(&adopt.encode()), Ok(adopt));
        let mut invalid = adopt.encode();
        invalid[33] = port as u8;
        assert!(Adopt::decode(&invalid).is_err());
    }
    let a = Ack {
        operation: 2,
        status: Status::NoBudget,
        detail: 77,
    };
    assert_eq!(Ack::decode(&a.encode()), Ok(a));
}
#[test]
fn probe_does_not_repeatedly_pulse_an_unresponsive_or_live_port() {
    let mut p = Probe::new(East);
    let mut s = safe();
    p.observe(0, s);
    p.observe(20, s);
    assert_eq!(p.start(169, s, 400), Err(Status::Busy));
    assert_eq!(p.start(170, s, 300), Err(Status::NoBudget));
    p.start(171, s, 400).unwrap();
    assert_eq!(p.stage(), ProbeStage::Aux);
    p.observe(671, s);
    assert_eq!(p.stage(), ProbeStage::Blocked);
    assert_eq!(p.start(800, s, 400), Err(Status::Busy));
    s.present = 0;
    p.observe(802, s);
    s.present = East.bit();
    p.observe(803, s);
    p.observe(823, s);
    s.aux_dry = 0;
    assert_eq!(p.start(1000, s, 400), Err(Status::Inhibited));
}
fn offer() -> Record {
    Record {
        id: 9,
        rail: Rail::Main,
        phase: Phase::Prepare,
        parent: 1,
        parent_port: East,
        child_port: West,
        child: 2,
        binding: 102,
        continuous_ma: 300,
        peak_ma: 500,
        peak_ms: 50,
        min_mv: 16_000,
        ramp_ms: 80,
        ttl_ms: 300,
        measured_mv: 65535,
        measured_ma: 65535,
    }
}
#[test]
fn g1_applies_per_rail_limits_even_when_the_caller_has_more_budget() {
    let device = id(2);
    for (rail, limit, low, high) in [
        (Rail::Main, 700, 16_000, 21_000),
        (Rail::Aux, 400, 4_000, 5_200),
    ] {
        let ready = Record {
            rail,
            peak_ma: limit,
            min_mv: low,
            ..offer()
        };
        for bad in [
            Record {
                peak_ma: limit + 1,
                ..ready
            },
            Record {
                min_mv: low - 1,
                ..ready
            },
            Record {
                min_mv: high + 1,
                ..ready
            },
            Record {
                peak_ms: 0,
                ..ready
            },
        ] {
            assert!(matches!(
                Lease::offer(device, bad, 0, u16::MAX),
                Err(Status::NoBudget)
            ));
        }
        for (mv, ma, allowed) in [
            (low, limit, true),
            (high, 100, true),
            (high + 1, 100, false),
            (low - 1, 100, false),
            (low, limit + 1, false),
            (u16::MAX, 0, false),
        ] {
            let mut l = Lease::offer(device, ready, 0, u16::MAX).unwrap();
            l.advance(
                device,
                1,
                Record {
                    phase: Phase::Source,
                    ..ready
                },
            )
            .unwrap();
            let good = Record {
                phase: Phase::Good,
                measured_mv: mv,
                measured_ma: ma,
                ..ready
            };
            assert_eq!(l.advance(device, 2, good).is_ok(), allowed);
            assert_eq!(l.energized(device, 3), allowed);
            if !allowed {
                assert_eq!(l.phase(), Phase::Revoked);
            }
        }
    }
}

#[test]
fn power_requires_two_distinct_acks_and_strictly_fresh_renewals() {
    let r = offer();
    assert_eq!(Record::decode(&r.encode()), Ok(r));
    let device = id(2);
    assert!(matches!(
        Lease::offer(device, r, 0, 499),
        Err(Status::NoBudget)
    ));
    let mut l = Lease::offer(device, r, 10, 500).unwrap();
    let good = Record {
        phase: Phase::Good,
        measured_mv: 18_700,
        measured_ma: 250,
        ..r
    };
    assert_eq!(l.advance(device, 11, good), Err(Status::Inhibited));
    assert_eq!(l.phase(), Phase::Revoked);
    let mut l = Lease::offer(device, r, 10, 500).unwrap();
    l.advance(
        device,
        12,
        Record {
            phase: Phase::Source,
            ..r
        },
    )
    .unwrap();
    assert!(!l.energized(device, 20));
    l.advance(device, 60, good).unwrap();
    assert!(l.energized(device, 60));
    let renew = Renewal {
        id: 9,
        remaining_ms: 300,
        seq: 1,
    };
    assert_eq!(Renewal::decode(&renew.encode()), Ok(renew));
    assert!(renew.forward(0, None).is_err());
    assert!(renew.forward(299, Some(1)).is_err());
    let reduced = renew.forward(3, Some(7)).unwrap();
    l.renew(device, 110, reduced).unwrap();
    assert_eq!(l.renew(device, 240, reduced), Err(Status::Stale));
    assert!(l.energized(device, 399));
    assert!(!l.energized(device, 400));
    assert!(!l.energized(device, 200));
}
#[test]
fn cumulative_credit_detects_gaps_and_cannot_double_spend() {
    let cfg = Config {
        endpoint: 256,
        stream: 7,
        format: 1,
        rate_hz: 1000,
        stride: 2,
    };
    assert!(matches!(
        Stream::open(id(4), cfg, 1999),
        Err(Status::NoBudget)
    ));
    let mut s = Stream::open(id(4), cfg, 2000).unwrap();
    s.start().unwrap();
    assert_eq!(s.data(0, &[0, 0], false), Err(Status::Busy));
    let grant = Frame::new(
        Header {
            kind: Kind::Credit,
            opcode: 7,
            ..header()
        },
        &8u64.to_le_bytes(),
    )
    .unwrap();
    s.credit(&grant).unwrap();
    let f = s.data(10, &[1, 0, 2, 0], false).unwrap();
    assert_eq!(f.header.flags, 0);
    s.credit(&grant).unwrap();
    assert_eq!(s.available(), 4);
    s.pause().unwrap();
    assert_eq!(s.data(13, &[0, 0], false), Err(Status::Inhibited));
    s.start().unwrap();
    s.dropped(4).unwrap();
    let last = s.data(7000, &[9, 8, 7, 6], true).unwrap();
    assert_eq!(last.header.flags, LAST | GAP);
    assert_eq!(last.body()[..8], 6u64.to_le_bytes());
    assert_eq!(last.body()[20..24], 4u32.to_le_bytes());
    assert_eq!(s.state(), State::Closed);
    assert_eq!(s.totals().lost, 4);
    assert_eq!(s.totals().sent_bytes, 8);
    assert_eq!(s.credit(&grant), Err(Status::Stale));
    assert_eq!(s.available(), 0);
}
