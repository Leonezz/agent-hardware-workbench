#![cfg(feature = "sim")]
use ed25519_dalek::{Signer, SigningKey};
use g1_device::{
    bench::Conditions,
    guard::{Feedback, Plan, checksum},
    identity::{BaseId, IoCard},
    node::{Identity, Node},
    pair::Pair,
    sim::Memory,
    update::{Trust, Updater},
};
use g1_wire::{
    Decoder, Frame, Header, Kind, MAX_WIRE, Status,
    link::Side::{East, North, West},
    opcode::{GET, SET},
    ota::{BOARD_ID, Manifest},
};
use sha2::{Digest, Sha256};

fn node(core: bool) -> (Node, Memory) {
    let mut seed = [0; 32];
    getrandom::fill(&mut seed).unwrap();
    let key = SigningKey::from_bytes(&seed);
    let bytes = b"fixture application";
    let mut m = Manifest::new(
        BOARD_ID,
        1,
        bytes.len() as u32,
        Sha256::digest(bytes).into(),
        [0; 64],
    );
    m.signature = key.sign(&m.signing_bytes()).to_bytes();
    let mut store = Memory::with_factory(m, bytes);
    let updater = Updater::load(
        &mut store,
        Trust::new(key.verifying_key().to_bytes()).unwrap(),
    )
    .unwrap();
    let uid = [if core { 1 } else { 2 }; 16];
    let id = Identity::new(
        if core { 1 } else { 0xfffd },
        123,
        if core { 11 } else { 22 },
        1,
        uid,
    )
    .unwrap();
    let node = Node::base(id, 1, Some(updater), 0)
        .with_base_id(BaseId::Eeprom(uid))
        .unwrap();
    (node, store)
}
fn wire(f: Frame) -> Frame {
    let mut d = Decoder::new();
    let mut raw = [0; MAX_WIRE];
    let n = f.encode(&mut raw).unwrap();
    raw[..n].iter().find_map(|&b| d.push(b).unwrap()).unwrap()
}
fn connect(root: &mut Node, child: &mut Node, a: &mut Pair, b: &mut Pair) {
    let hello_a = wire(a.tick(root, Some(East), 1).unwrap().unwrap());
    let hello_b = wire(b.tick(child, Some(West), 2).unwrap().unwrap());
    assert!(b.receive(child, West, 2, &hello_a).unwrap().is_none());
    let adopt = wire(a.receive(root, East, 3, &hello_b).unwrap().unwrap());
    let ack = wire(b.receive(child, West, 4, &adopt).unwrap().unwrap());
    let stage = wire(a.receive(root, East, 5, &ack).unwrap().unwrap());
    assert!(root.directory().is_none() && !a.active() && !b.active());
    let route_result = wire(b.receive(child, West, 6, &stage).unwrap().unwrap());
    let activate = wire(a.receive(root, East, 7, &route_result).unwrap().unwrap());
    let final_result = wire(b.receive(child, West, 8, &activate).unwrap().unwrap());
    assert!(a.receive(root, East, 9, &final_result).unwrap().is_none());
    assert!(root.directory().is_some() && a.live(9) && b.live(9));
    assert_eq!(root.identity().session(), child.identity().session());
    assert_eq!(
        root.identity().topology_rev(),
        child.identity().topology_rev()
    );
}
fn request(child: &Node, ep: u16, op: u16, seq: u32, b: &[u8]) -> Frame {
    let id = child.identity();
    wire(
        Frame::new(
            Header {
                kind: Kind::Request,
                hops: 4,
                flags: 0,
                src: 1,
                dst: id.addr(),
                session: id.session(),
                topology_rev: id.topology_rev(),
                binding: id.binding(),
                seq,
                endpoint: ep,
                opcode: op,
            },
            b,
        )
        .unwrap(),
    )
}
#[test]
fn adoption_shadow_route_then_activate_and_forget_failed_peer() {
    let (mut root, _) = node(true);
    let (mut child, mut store) = node(false);
    let mut a = Pair::new(77);
    let mut b = Pair::new(88);
    connect(&mut root, &mut child, &mut a, &mut b);
    let req = request(&child, 1, GET, 1, &[1, 0]);
    let dir = root.directory().unwrap();
    assert_eq!(dir.downstream(&req), Ok(East));
    let res = wire(child.exchange(&mut store, &req, 20).unwrap());
    assert_eq!(dir.upstream(East, &res), Ok(()));
    assert_eq!(dir.upstream(North, &res), Err(Status::NoRoute));
    let ping = wire(a.tick(&mut root, Some(East), 60).unwrap().unwrap());
    b.receive(&mut child, West, 61, &ping).unwrap();
    assert!(b.live(210));
    assert!(!b.live(211));
    let old_generation = root.identity().topology_rev();
    a.tick(&mut root, None, 210).unwrap();
    assert!(root.directory().is_none());
    assert!(root.identity().topology_rev() > old_generation);
    assert!(!a.live(212));
    assert!(!b.active() || !b.live(212));
}
#[test]
fn new_boot_nonce_invalidates_old_attachment() {
    let (mut root, _) = node(true);
    let (mut child, _) = node(false);
    let mut a = Pair::new(1);
    let mut b = Pair::new(2);
    connect(&mut root, &mut child, &mut a, &mut b);
    let mut stale = Pair::new(3);
    let hello = wire(stale.tick(&mut child, Some(West), 80).unwrap().unwrap());
    assert_eq!(a.receive(&mut root, East, 81, &hello), Err(Status::Stale));
    assert!(root.directory().is_none() && !a.active());
}
fn fb(root: bool) -> Feedback {
    let mut d = if root {
        [0x5a, 0xc5, 2, 15, 15, 0, 1, 0]
    } else {
        [0x5a, 0xad, 0x88, 15, 15, 0x80, 1, 0]
    };
    d[7] = checksum(&d[..7]);
    Feedback::decode(d, 1).unwrap()
}
#[test]
fn stop_requires_actual_parent_run_low_and_released_card_before_rearming() {
    let mut c = Conditions {
        root: false,
        live: Some(West),
        host: false,
        pins_ok: true,
        feedback: fb(false),
    };
    assert!(!c.observed_off());
    c.feedback.running = false;
    c.feedback.card_healthy = false;
    assert!(!c.observed_off());
    c.feedback.run_in = 0;
    assert!(c.observed_off());
    assert!(!Conditions { live: None, ..c }.observed_off());
    c.feedback.permitted = true;
    assert!(!c.observed_off());
    c.feedback.permitted = false;
    c.feedback.leased = false;
    assert!(!c.observed_off());
}
#[test]
fn local_bench_never_sources_a_neighbor_and_all_enables_fail_closed() {
    let (mut root, _) = node(true);
    let (mut child, mut store) = node(false);
    let mut a = Pair::new(1);
    let mut b = Pair::new(2);
    connect(&mut root, &mut child, &mut a, &mut b);
    child.enable_io(IoCard::new([3; 16]).unwrap()).unwrap();
    let arm = request(&child, 256, SET, 1, &[1, 0, 2]);
    child.exchange(&mut store, &arm, 10).unwrap();
    let slot = Plan {
        f3v3: true,
        release: true,
        main_out: 15,
        aux_out: 15,
        main_in: 15,
        ..Plan::default()
    };
    let root_conditions = Conditions {
        root: true,
        live: Some(East),
        host: true,
        pins_ok: true,
        feedback: fb(true),
    };
    let c = Conditions {
        root: false,
        live: Some(West),
        host: false,
        pins_ok: true,
        feedback: fb(false),
    };
    let plan = c.plan(&child, true, slot, true);
    assert!(plan.permit && plan.f3v3 && plan.run && plan.release);
    assert_eq!(plan.main_out | plan.aux_out | plan.main_in, 0);
    let root_plan = root_conditions.plan(&root, true, slot, true);
    assert!(root_plan.run && !root_plan.f3v3 && !root_plan.permit);
    assert!(
        !Conditions {
            host: false,
            ..root_conditions
        }
        .plan(&root, true, slot, true)
        .run
    );
    assert!(!c.plan(&child, false, slot, true).permit);
    assert!(!c.plan(&child, true, slot, false).permit);
    for feedback in [
        Feedback {
            leased: false,
            ..c.feedback
        },
        Feedback {
            card_healthy: false,
            ..c.feedback
        },
        Feedback {
            root: true,
            ..c.feedback
        },
        Feedback {
            run_in: 0,
            ..c.feedback
        },
        Feedback {
            present: 0,
            ..c.feedback
        },
        Feedback {
            stop_ok: false,
            ..c.feedback
        },
        Feedback {
            aux_fault: 8,
            ..c.feedback
        },
        Feedback {
            main_out: 1,
            ..c.feedback
        },
        Feedback {
            fault: true,
            ..c.feedback
        },
        Feedback {
            main_good: false,
            ..c.feedback
        },
        Feedback {
            parent: 0,
            ..c.feedback
        },
    ] {
        assert!(
            !Conditions { feedback, ..c }
                .plan(&child, true, slot, true)
                .permit
        );
    }
    assert!(
        !Conditions {
            pins_ok: false,
            ..c
        }
        .plan(&child, true, slot, true)
        .permit
    );
    assert!(
        !Conditions { live: None, ..c }
            .plan(&child, true, slot, true)
            .permit
    );
    child.tick(310);
    assert!(!c.plan(&child, true, slot, true).permit);
    child.hardware_error(&arm).unwrap();
    let retry = child.exchange(&mut store, &arm, 311).unwrap();
    assert_eq!(&retry.body()[..2], &(Status::Fault as u16).to_le_bytes());
}

#[test]
fn arm_request_is_bound_to_both_boards_and_cannot_be_replayed_on_reopen() {
    use g1_wire::opcode::CALL;
    let (mut root, mut store) = node(true);
    root.set_board_options(true, None);
    let (mut child, _) = node(false);
    connect(&mut root, &mut child, &mut Pair::new(1), &mut Pair::new(2));
    let mut args = vec![4, 0];
    args.extend_from_slice(&child.identity().binding().to_le_bytes());
    args.extend_from_slice(child.identity().uid());
    let send = |root: &mut Node, store: &mut Memory, args: &[u8], seq, now, expected: Status| {
        let req = request(root, 1, CALL, seq, args);
        let r = root.exchange(store, &req, now).unwrap();
        assert_eq!(&r.body()[..2], &(expected as u16).to_le_bytes());
    };
    root.discover_usb(10, false);
    send(&mut root, &mut store, &args, 1, 11, Status::Inhibited);
    for i in [2, 6] {
        root.discover_usb(15, false);
        assert!(!root.sample_dtr(16, true));
        args[i] ^= 1;
        send(&mut root, &mut store, &args, i as u32, 17, Status::Stale);
        args[i] ^= 1;
        assert!(!root.sample_dtr(18, true));
    }
    root.discover_usb(20, false);
    assert!(!root.sample_dtr(21, true));
    send(&mut root, &mut store, &args, 10, 22, Status::Ok);
    assert!(!root.sample_dtr(171, true));
    assert!(root.sample_dtr(172, true));
    root.detach_usb();
    root.discover_usb(173, false);
    assert!(!root.sample_dtr(174, true));
    // Duplicate ack may be replayed, but it must never replay the effect.
    send(&mut root, &mut store, &args, 10, 175, Status::Ok);
    assert!(!root.sample_dtr(400, true));
}

#[test]
fn ordinary_lease_and_high_z_release_keep_the_leds_card_and_capabilities() {
    use g1_device::bench::{OutputChange, output_change};
    for timeout in [true, false] {
        let (mut child, mut store) = node(false);
        let (mut root, _) = node(true);
        connect(&mut root, &mut child, &mut Pair::new(1), &mut Pair::new(2));
        child.enable_io(IoCard::new([3; 16]).unwrap()).unwrap();
        let rev = child.caps_rev();
        child
            .exchange(
                &mut store,
                &request(&child, 264, SET, 1, &[1, 0, 5, 0, 0, 0, 0, 0, 0, 0]),
                10,
            )
            .unwrap();
        child
            .exchange(&mut store, &request(&child, 256, SET, 2, &[1, 0, 2]), 10)
            .unwrap();
        child
            .exchange(&mut store, &request(&child, 256, SET, 3, &[2, 0, 0]), 11)
            .unwrap();
        assert!(child.permitted());
        assert_eq!(child.sink_mask(), 1);
        if timeout {
            child.tick(310);
        } else {
            child
                .exchange(&mut store, &request(&child, 256, SET, 4, &[1, 0, 0]), 20)
                .unwrap();
        }
        assert_eq!(
            output_change(true, &child, true, false),
            OutputChange::Release
        );
        assert_eq!(child.guide(), 5);
        assert_eq!(child.caps_rev(), rev);
        assert_eq!(child.sink_mask(), 0);
        assert!(child.card_uid().is_some());
        assert_eq!(
            output_change(true, &child, true, true),
            OutputChange::Shutdown
        );
        assert_eq!(
            output_change(true, &child, false, false),
            OutputChange::Shutdown
        );
    }
}

#[test]
fn ota_holds_only_the_route_for_a_slow_peer_and_requires_a_fresh_hello() {
    use g1_wire::{
        link::{KeepAlive, MAINTENANCE},
        opcode::*,
    };
    let (mut root, _) = node(true);
    let (mut child, _) = node(false);
    let mut a = Pair::new(1);
    let mut b = Pair::new(2);
    connect(&mut root, &mut child, &mut a, &mut b);
    let previous = child.identity();
    for op in [OTA_BEGIN, OTA_CHUNK, OTA_FINISH, OTA_CONFIRM] {
        let mut req = request(&child, 0, op, 1, &[]);
        assert!(child.needs_maintenance(&req));
        req.header.binding = req.header.binding.wrapping_add(1);
        assert!(!child.needs_maintenance(&req));
    }
    for op in [GET, OTA_STATUS, OTA_MANIFEST, OTA_REBOOT, OTA_ABORT] {
        assert!(!child.needs_maintenance(&request(&child, 0, op, 1, &[])));
    }
    let notice = wire(b.maintenance_notice(&mut child, 20).unwrap());
    assert_eq!(
        KeepAlive::decode(notice.body()).unwrap(),
        KeepAlive {
            boot: 2,
            state: MAINTENANCE,
            fault: 0
        }
    );
    assert!(a.receive(&mut root, East, 21, &notice).unwrap().is_none());
    // CPU 忙于验签和 NOR，超过 300 ms FPGA 租期及 1200 ms 普通 DROP。
    for t in [22, 170, 321, 1250, 7400] {
        a.tick(&mut root, Some(East), t).unwrap();
        assert!(a.active() && !a.live(t) && !b.live(t));
        assert_eq!(
            root.directory().unwrap().find(2).unwrap().binding,
            previous.binding()
        );
    }
    b.after_maintenance(7410).unwrap();
    let child_hello = wire(b.tick(&mut child, Some(West), 7411).unwrap().unwrap());
    a.receive(&mut root, East, 7412, &child_hello).unwrap();
    assert!(a.live(7412));
    assert!(!b.live(7412));
    let root_hello = wire(a.tick(&mut root, Some(East), 7460).unwrap().unwrap());
    b.receive(&mut child, West, 7461, &root_hello).unwrap();
    assert!(b.live(7610));
    assert!(!b.live(7611));
    assert_eq!(child.identity(), previous);
    assert_eq!(
        a.receive(&mut root, East, 7612, &notice),
        Err(Status::Stale)
    );
    assert!(!a.active());
}

#[test]
fn maintenance_expires_and_disconnect_or_changed_nonce_always_wins() {
    let (mut root, _) = node(true);
    let (mut child, _) = node(false);
    let mut a = Pair::new(1);
    let mut b = Pair::new(2);
    connect(&mut root, &mut child, &mut a, &mut b);
    let n = wire(a.maintenance_notice(&mut root, 50).unwrap());
    b.receive(&mut child, West, 51, &n).unwrap();
    assert!(!b.live(51) && b.active());
    b.tick(&mut child, None, 52).unwrap();
    assert!(!b.active());
    assert_eq!(a.after_maintenance(9050), Err(Status::Stale));
    a.tick(&mut root, Some(East), 9050).unwrap();
    assert!(root.directory().is_none());
    let (mut root, _) = node(true);
    let (mut child, _) = node(false);
    let mut a = Pair::new(3);
    let mut b = Pair::new(4);
    connect(&mut root, &mut child, &mut a, &mut b);
    let n = wire(a.maintenance_notice(&mut root, 50).unwrap());
    let mut data = n.body().to_vec();
    data[0] ^= 1;
    let changed = wire(Frame::new(n.header, &data).unwrap());
    assert_eq!(
        b.receive(&mut child, West, 52, &changed),
        Err(Status::Stale)
    );
    assert!(!b.active());
}

#[test]
fn peer_maintenance_survives_bridge_timeout_and_never_starts_a_second_quiet() {
    use g1_device::pair::OTA_RELAY_MS;
    let (mut root, _) = node(true);
    let (mut child, _) = node(false);
    let mut a = Pair::new(11);
    let mut b = Pair::new(22);
    connect(&mut root, &mut child, &mut a, &mut b);
    let n = wire(b.maintenance_notice(&mut child, 20).unwrap());
    assert_eq!(b.maintenance_notice(&mut child, 21), Err(Status::Busy));
    a.receive(&mut root, East, 21, &n).unwrap();
    let old_id = root.identity();
    for now in [22, 21 + OTA_RELAY_MS, 9_020] {
        a.tick(&mut root, Some(East), now).unwrap();
        assert!(a.peer_busy() && !a.live(now));
        assert_eq!(a.after_maintenance(now), Err(Status::Stale));
        assert_eq!(a.maintenance_notice(&mut root, now), Err(Status::Busy));
        assert!(a.active() && a.peer_busy());
        assert_eq!(root.identity(), old_id);
    }
    a.tick(&mut root, Some(East), 9021).unwrap();
    assert!(!a.active() && !a.peer_busy() && root.directory().is_none());
}

#[test]
fn consecutive_local_chunks_need_no_peer_hello_but_other_board_waits_for_release() {
    let (mut root, _) = node(true);
    let (mut child, _) = node(false);
    let mut a = Pair::new(11);
    let mut b = Pair::new(22);
    connect(&mut root, &mut child, &mut a, &mut b);
    for start in [20, 30, 40, 50] {
        let n = wire(b.maintenance_notice(&mut child, start).unwrap());
        a.receive(&mut root, East, start + 1, &n).unwrap();
        assert_eq!(
            a.maintenance_notice(&mut root, start + 2),
            Err(Status::Busy)
        );
        assert!(!b.live(start + 2));
        assert!(b.tick(&mut child, Some(West), start + 2).unwrap().is_none());
        b.after_maintenance(start + 3).unwrap();
        // 本端 END 由专门的新 HELLO 表示，业务应答本身绝不能解除对端保护。
        assert!(a.peer_busy());
        let end = wire(b.tick(&mut child, Some(West), start + 4).unwrap().unwrap());
        a.receive(&mut root, East, start + 5, &end).unwrap();
        assert!(!a.peer_busy() && a.live(start + 5));
        assert!(!b.live(start + 5));
    }
    let n = wire(a.maintenance_notice(&mut root, 56).unwrap());
    b.receive(&mut child, West, 57, &n).unwrap();
    assert!(b.peer_busy());
    assert_eq!(b.maintenance_notice(&mut child, 58), Err(Status::Busy));
}
