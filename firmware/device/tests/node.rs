#![cfg(feature = "sim")]
use ed25519_dalek::SigningKey;
use g1_device::{
    guard::{self, Plan},
    identity::{BaseId, IoCard},
    node::{BOARD_FAULT, CLOCK_FAULT, Identity, Mode, Node},
    sim::{Memory, SimNode},
};
use g1_wire::{Frame, Header, Kind, LAST, MORE, Status, crc32, opcode::*};
fn simulated(addr: u16) -> SimNode {
    let mut seed = [0; 32];
    getrandom::fill(&mut seed).unwrap();
    SimNode::new(
        addr,
        3,
        1,
        2,
        SigningKey::from_bytes(&seed).verifying_key().to_bytes(),
    )
}
fn request(addr: u16, ep: u16, op: u16, seq: u32, data: &[u8]) -> Frame {
    Frame::new(
        Header {
            kind: Kind::Request,
            flags: 0,
            hops: 4,
            src: 1,
            dst: addr,
            session: 1,
            topology_rev: 2,
            binding: 3,
            seq,
            endpoint: ep,
            opcode: op,
        },
        data,
    )
    .unwrap()
}
fn assert_status(f: &Frame, s: Status) {
    assert_eq!(&f.body()[..2], &(s as u16).to_le_bytes());
}
#[test]
fn spec_example_and_live_pages() {
    let mut light = simulated(4);
    let r = light
        .exchange(&request(4, 1, GET, 0x7d7e, &[1, 0]), 5)
        .unwrap();
    let mut data = [0; 292];
    let len = r.encode_raw(&mut data).unwrap();
    assert_eq!(len, 53);
    assert_eq!(&data[len - 4..len], &0xe52bd3dau32.to_le_bytes());
    for addr in 1..=4 {
        let mut device = simulated(addr);
        let mut bytes = Vec::new();
        let mut revision = 0u32;
        loop {
            let mut query = revision.to_le_bytes().to_vec();
            query.extend_from_slice(&(bytes.len() as u32).to_le_bytes());
            query.extend_from_slice(&193u16.to_le_bytes());
            let r = device
                .exchange(&request(addr, 0, DESCRIBE, 10, &query), 2000)
                .unwrap();
            assert_status(&r, Status::Ok);
            let b = r.body();
            assert_eq!(&b[2..4], &[6, 1]);
            let get = |i| u32::from_le_bytes(b[i..i + 4].try_into().unwrap());
            revision = get(4);
            assert_eq!(get(8) as usize, bytes.len());
            bytes.extend_from_slice(&b[20..]);
            if r.header.flags == LAST {
                assert_eq!(get(12) as usize, bytes.len());
                assert_eq!(get(16), crc32(&bytes));
                break;
            }
            assert_eq!(r.header.flags, MORE);
        }
        let profile: serde_json::Value = serde_json::from_slice(&bytes).unwrap();
        assert_eq!(profile["addr"], addr);
        assert_eq!(profile["ota"], true);
        assert_eq!(profile["id_source"], "simulation");
        if addr == 2 {
            assert_eq!(profile["endpoints"][17]["id"], 264);
        }
        let p = device
            .exchange(&request(addr, 6, GET, 12, &[1, 0]), 3000)
            .unwrap();
        assert_eq!(p.body()[3], 4);
    }
}
#[test]
fn bootstrap_semantics_and_old_bindings() {
    let mut core = simulated(1);
    let mut discover = request(1, 0, DISCOVER, 8, &[0, 0, 0, 0, 0, 0, 0, 0, 236, 0]);
    discover.header.session = 0;
    discover.header.topology_rev = 0;
    discover.header.binding = 0;
    let res = core.exchange(&discover, 1).unwrap();
    assert_status(&res, Status::Ok);
    let body: serde_json::Value = serde_json::from_slice(&res.body()[20..]).unwrap();
    assert_eq!(body["session"], 1);
    assert_eq!(body["nodes"][0]["binding"], 3);
    let mut req = request(1, 1, CALL, 1, &[1, 0, 100, 0]);
    for h in [
        Header {
            session: 2,
            ..req.header
        },
        Header {
            topology_rev: 1,
            ..req.header
        },
        Header {
            binding: 4,
            ..req.header
        },
    ] {
        let f = Frame::new(h, req.body()).unwrap();
        assert_status(&core.exchange(&f, 2).unwrap(), Status::Stale);
    }
    assert_eq!(core.seq_floor(), 0);
    assert!(!core.node().identifying());
    core.power_cycle();
    assert_status(&core.exchange(&req, 3).unwrap(), Status::Stale);
    req.header.binding = core.binding();
    req.header.src = 4;
    assert_eq!(core.exchange(&req, 4), None);
    req.header.src = 1;
    req.header.dst = 0xffff;
    assert_eq!(core.exchange(&req, 5), None);
}
#[test]
fn lease_dedup_stop_and_open_drain() {
    let mut sim = simulated(2);
    let arm = request(2, 256, SET, 1, &[1, 0, 2]);
    let res = sim.exchange(&arm, 10).unwrap();
    assert_status(&res, Status::Ok);
    assert!(sim.node().permitted());
    assert_eq!(sim.node().sink_mask(), 0);
    let pull = request(2, 256, SET, 2, &[2, 0, 0]);
    let pull_result = sim.exchange(&pull, 11).unwrap();
    assert_status(&pull_result, Status::Ok);
    assert_eq!(sim.node().sink_mask(), 1);
    let sample = sim
        .exchange(&request(2, 256, GET, 22, &[2, 0]), 12)
        .unwrap();
    assert_eq!(&sample.body()[2..5], &[1, 4, 0]);
    assert_eq!(sim.exchange(&pull, 290).unwrap(), pull_result);
    assert_status(
        &sim.exchange(&request(2, 256, SET, 2, &[2, 0, 1]), 291)
            .unwrap(),
        Status::Conflict,
    );
    assert_status(
        &sim.exchange(&request(2, 257, SET, 3, &[1, 0, 2]), 300)
            .unwrap(),
        Status::Ok,
    );
    assert_status(&sim.exchange(&arm, 301).unwrap(), Status::Uncertain);
    sim.tick(310);
    assert!(!sim.node().permitted());
    assert_eq!(sim.node().sink_mask(), 0);
    let mut arm = arm;
    arm.header.seq = 4;
    sim.exchange(&arm, 311);
    sim.exchange(&request(2, 1, CALL, 5, &[2, 0]), 600);
    sim.tick(899);
    assert!(sim.node().permitted());
    sim.exchange(&request(2, 0, STOP, 1, &[]), 899);
    assert!(sim.node().pins().iter().all(|p| p.mode == Mode::HighZ));
    assert_status(&sim.exchange(&arm, 899).unwrap(), Status::Uncertain);
    assert!(!sim.node().permitted());
}
#[test]
fn guide_is_separate_from_drive_lease() {
    let mut sim = simulated(2);
    for (seq, mask, status) in [(1, 1 << 60, Status::Range), (2, 1u64 << 59, Status::Ok)] {
        let mut d = vec![1, 0];
        d.extend_from_slice(&mask.to_le_bytes());
        assert_status(
            &sim.exchange(&request(2, 264, SET, seq, &d), 11).unwrap(),
            status,
        );
    }
    for malformed in [&[2, 0, 1][..], &[1, 0, 1][..], &[2, 0][..]] {
        let req = request(2, 264, SET, sim.seq_floor() + 1, malformed);
        assert_status(&sim.exchange(&req, 15).unwrap(), Status::BadFormat);
    }
    sim.exchange(&request(2, 256, SET, 10, &[1, 0, 2]), 20);
    sim.tick(500);
    assert_eq!(sim.node().guide(), 1 << 59);
    sim.exchange(&request(2, 264, STOP, 11, &[]), 501);
    assert_eq!(sim.node().guide(), 0);
}
#[test]
fn real_inputs_latch_and_require_deliberate_clear() {
    let id = Identity::new(2, 3, 1, 2, [2; 16]).unwrap();
    let mut n = Node::base(id, 1, None, 0)
        .with_io(IoCard::new([7; 16]).unwrap())
        .unwrap();
    let mut mem = Memory {
        nor: vec![],
        internal: vec![],
        writes: 0,
        cut: None,
        promotion_allowed: false,
    };
    let mut send = |n: &mut Node, seq, ep, op, data: &[u8]| {
        n.exchange(&mut mem, &request(2, ep, op, seq, data), seq as u64)
            .unwrap()
    };
    assert_status(&send(&mut n, 1, 256, GET, &[2, 0]), Status::Fault);
    assert_status(&send(&mut n, 2, 6, GET, &[1, 0]), Status::Unsupported);
    assert_status(&send(&mut n, 3, 0, OTA_STATUS, &[]), Status::Unsupported);
    assert_status(&send(&mut n, 4, 256, SET, &[1, 0, 2]), Status::Ok);
    n.observe_interlocks(true, false, true);
    assert_eq!(n.fault_bits(), BOARD_FAULT);
    assert!(!n.permitted());
    assert_status(&send(&mut n, 5, 1, CALL, &[3, 0]), Status::Inhibited);
    n.observe_interlocks(true, true, true);
    assert_eq!(n.fault_bits(), BOARD_FAULT);
    // 物理子板没有本地维护授权，恢复输入不能解除已经锁存的故障。
    assert_status(&send(&mut n, 6, 1, CALL, &[3, 0]), Status::Inhibited);
    assert_eq!(n.fault_bits(), BOARD_FAULT);
    assert!(!n.permitted());
    n.tick(5);
    assert_eq!(n.fault_bits(), CLOCK_FAULT | BOARD_FAULT);
    assert_status(&send(&mut n, 7, 1, CALL, &[3, 0]), Status::Inhibited);
}
#[test]
fn identity_whitelist_and_board_fallback() {
    let uid = std::array::from_fn(|i| i as u8 + 1);
    let card = IoCard::new(uid).unwrap();
    let raw = card.record();
    assert_eq!(IoCard::parse(&raw), Ok(card));
    for i in 0..64 {
        let mut bad = raw;
        bad[i] ^= 1;
        assert_eq!(IoCard::parse(&bad), Err(Status::BadFormat));
    }
    for i in [
        0, 4, 8, 10, 12, 14, 32, 34, 36, 38, 40, 42, 44, 48, 50, 51, 52, 59,
    ] {
        let mut bad = raw;
        bad[i] ^= 1;
        bad[60..64].fill(0);
        let crc = crc32(&bad);
        bad[60..64].copy_from_slice(&crc.to_le_bytes());
        assert_eq!(IoCard::parse(&bad), Err(Status::Unsupported));
    }
    let mut bid = BaseId::record(uid).unwrap();
    assert_eq!(BaseId::read(Some(&bid), [0; 12]), Ok(BaseId::Eeprom(uid)));
    bid[4] ^= 1;
    assert!(matches!(
        BaseId::read(Some(&bid), [1; 12]),
        Ok(BaseId::Silicon(_))
    ));
    assert_eq!(BaseId::read(None, [255; 12]), Err(Status::Fault));
}
#[test]
fn guard_interlock_crc_prior_sequence_and_direction_invariants() {
    assert_eq!(guard::checksum(b"123456789"), 0xf4);
    assert!(
        Plan {
            main_in: 1,
            main_out: 1,
            aux_out: 1,
            tree: 1,
            listen: 1,
            ..Plan::default()
        }
        .encode(1)
        .is_err()
    );
    assert!(
        Plan {
            main_in: 3,
            ..Plan::default()
        }
        .encode(1)
        .is_err()
    );
    assert!(
        Plan {
            permit: true,
            ..Plan::default()
        }
        .encode(1)
        .is_err()
    );
    assert!(
        Plan {
            clear: true,
            run: true,
            ..Plan::default()
        }
        .encode(1)
        .is_err()
    );
    let mut link = guard::Link::default();
    let mut rx = [0x5a, 0xc5, 0, 15, 15, 0, 1, 0];
    rx[7] = guard::checksum(&rx[..7]);
    assert_eq!(link.exchange(Plan::default(), |_| Ok([0; 8])), Ok(None));
    let value = link
        .exchange(Plan::default(), |tx| {
            assert_eq!(tx[..7], [0xa5, 0, 0, 0, 0, 2, !2]);
            Ok(rx)
        })
        .unwrap()
        .unwrap();
    assert!(value.safe(true));
    assert!(!value.may_drive(true));
    assert_eq!(
        link.exchange(Plan::default(), |_| Ok(rx)),
        Err(Status::Stale)
    );
    assert_eq!(
        link.exchange(
            Plan {
                f3v3: true,
                ..Plan::default()
            },
            |_| unreachable!()
        ),
        Err(Status::Inhibited)
    );
}
