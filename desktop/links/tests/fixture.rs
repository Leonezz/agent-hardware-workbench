//! The actual firmware reducers, boot records, descriptor pagination and
//! HELLO/ADOPT/ACTIVATE path. Only the DTR wire, GPIO input and rail samples
//! are modelled here. No serial port, PSU or external module is accessed.
use ed25519_dalek::SigningKey;
use g1_device::{
    identity::{BaseId, IoCard},
    node::{Identity, Node, RailReading},
    pair::Pair,
    sim::Memory,
    update::{Trust, Updater},
};
use g1_domain::{
    Action, Address, BoardState, Card, Drive, Guides, IdentifyMs, Level, Mode, Pin, Source,
};
use g1_host::{Bench, Error, RunSignal, Transport, release::sign};
use g1_wire::{
    Decoder, MAX_WIRE, fault,
    link::Side::{East, West},
    opcode,
    ota::{MANIFEST_LEN, Manifest},
};
use std::{
    io,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    time::Duration,
};

type Board = (Node, Memory);

fn provision(core: bool, hardware_id: bool, receiving: bool) -> Board {
    let mut seed = [0; 32];
    getrandom::fill(&mut seed).unwrap();
    let key = SigningKey::from_bytes(&seed);
    let image = b"two-board fixture test";
    let pkg = sign(&key, 1, image).unwrap();
    let manifest = Manifest::decode(&pkg[..MANIFEST_LEN]).unwrap();
    let mut storage = Memory::with_factory(manifest, image);
    let trusted = Trust::new(key.verifying_key().to_bytes()).unwrap();
    let mut updater = Updater::load(&mut storage, trusted).unwrap();
    if receiving {
        let next = sign(&key, 2, image).unwrap();
        updater
            .begin(
                &mut storage,
                Manifest::decode(&next[..MANIFEST_LEN]).unwrap(),
            )
            .unwrap();
    }
    let mut uid = [if core { 1 } else { 2 }; 16];
    uid[15] = 0xab;
    let id = Identity::new(
        if core { 1 } else { 0xfffd },
        111,
        if core { 71 } else { 72 },
        1,
        uid,
    )
    .unwrap();
    let source = if hardware_id {
        BaseId::Eeprom(uid)
    } else {
        BaseId::Silicon(uid)
    };
    let mut node = Node::base(id, 1, Some(updater), 0)
        .with_base_id(source)
        .unwrap();
    node.set_board_options(true, (!core).then(|| IoCard::new([3; 16]).unwrap()));
    if core {
        node.observe_rail(
            2,
            Some(RailReading {
                mv: 11996,
                microamps: 42812,
                tick_us: 10000,
            }),
        );
        node.observe_rail(
            3,
            Some(RailReading {
                mv: 4998,
                microamps: -274,
                tick_us: 10000,
            }),
        );
    }
    (node, storage)
}
struct FixtureUsb {
    root: Board,
    child: Board,
    line: RunSignal,
    activate: IoCard,
    out: Vec<u8>,
    dtr: Vec<bool>,
    stale_once: bool,
    interrupt: Option<Arc<AtomicBool>>,
    mutations: Vec<u16>,
    stopped: Vec<(u16, RunSignal)>,
    lose_ack: bool,
    sink_at_drop: Option<u8>,
    now: u64,
    detach_before_grant: bool,
    scans_before_ready: u8,
    after_clear: Vec<u16>,
    fault_after_clear: bool,
}
impl FixtureUsb {
    fn new(bid1: bool) -> Self {
        Self::paired(provision(true, true, false), provision(false, bid1, false))
    }
    fn paired(mut root: Board, mut child: Board) -> Self {
        let mut a = Pair::new(14);
        let mut b = Pair::new(15);
        let p = a.tick(&mut root.0, Some(East), 1).unwrap().unwrap();
        let mut q = b.tick(&mut child.0, Some(West), 2).unwrap().unwrap();
        assert!(b.receive(&mut child.0, West, 2, &p).unwrap().is_none());
        for now in [3, 5, 7] {
            let step = a.receive(&mut root.0, East, now, &q).unwrap().unwrap();
            q = b
                .receive(&mut child.0, West, now + 1, &step)
                .unwrap()
                .unwrap();
        }
        assert!(a.receive(&mut root.0, East, 9, &q).unwrap().is_none());
        assert!(a.live(10) && b.live(10));
        Self {
            root,
            child,
            line: RunSignal::Withdrawn,
            activate: IoCard::new([3; 16]).unwrap(),
            out: Vec::new(),
            dtr: Vec::new(),
            stale_once: false,
            interrupt: None,
            mutations: Vec::new(),
            stopped: Vec::new(),
            lose_ack: false,
            sink_at_drop: None,
            now: 20,
            detach_before_grant: false,
            scans_before_ready: 0,
            after_clear: vec![],
            fault_after_clear: false,
        }
    }
    fn activate_card(&mut self) {
        self.child.0.set_board_options(true, Some(self.activate));
        self.child.0.enable_io(self.activate).unwrap();
    }
}
impl Transport for FixtureUsb {
    fn run_signal(&self) -> RunSignal {
        self.line
    }
    fn set_run(&mut self, request: bool) -> io::Result<()> {
        assert_ne!(self.line, RunSignal::Unavailable);
        self.dtr.push(request);
        if request {
            self.line = RunSignal::Requested;
            assert!(!self.root.0.sample_dtr(self.now, true));
            if self.detach_before_grant {
                self.root.0.detach_usb();
            }
            if let Some(flag) = &self.interrupt {
                flag.store(true, Ordering::Release);
            }
        } else {
            self.sink_at_drop = Some(self.child.0.sink_mask());
            self.line = RunSignal::Withdrawn;
            assert!(!self.root.0.sample_dtr(self.now, false));
            self.child.0.disable_io();
        }
        Ok(())
    }
    fn send(&mut self, bytes: &[u8], _: Duration) -> io::Result<()> {
        let mut wire = Decoder::new();
        let req = bytes.iter().find_map(|&b| wire.push(b).unwrap()).unwrap();
        let h = req.header;
        let clear = h.opcode == opcode::CALL && req.body() == [3, 0];
        if clear {
            assert_eq!((h.dst, h.endpoint), (1, 1));
            assert_eq!(self.line, RunSignal::Withdrawn);
        }
        if clear || !self.after_clear.is_empty() {
            self.after_clear.push(h.opcode);
        }
        if matches!(h.opcode, opcode::SET | opcode::STOP | opcode::CALL) {
            self.mutations.push(h.opcode);
        }
        if h.opcode == opcode::STOP {
            self.stopped.push((h.dst, self.line));
        }
        let reply = if h.dst == 1 {
            let response = self
                .root
                .0
                .exchange(&mut self.root.1, &req, self.now)
                .unwrap();
            if h.opcode == opcode::DISCOVER && response.header.flags == g1_wire::LAST {
                self.root
                    .0
                    .discover_usb(self.now, self.line == RunSignal::Requested);
                if self.line == RunSignal::Requested && self.scans_before_ready > 0 {
                    self.scans_before_ready -= 1;
                    if self.scans_before_ready == 0 {
                        self.activate_card();
                    }
                }
            }
            if h.opcode == opcode::CALL && req.body().starts_with(&[4, 0]) {
                assert_eq!(self.line, RunSignal::Requested);
                assert_eq!(h.endpoint, 1);
                assert_eq!(
                    req.body()[2..6],
                    self.child.0.identity().binding().to_le_bytes()
                );
                assert_eq!(&req.body()[6..], self.child.0.identity().uid());
                if response.body().starts_with(&[0, 0]) {
                    assert!(!self.root.0.sample_dtr(self.now + 149, true));
                    self.now += 150;
                    assert!(self.root.0.sample_dtr(self.now, true));
                    if self.scans_before_ready == 0 {
                        self.activate_card();
                    }
                }
            }
            response
        } else {
            let via = self.root.0.directory().unwrap().downstream(&req).unwrap();
            assert_eq!(via, East);
            if self.stale_once
                && self.line == RunSignal::Requested
                && h.opcode == opcode::DESCRIBE
                && req.body()[0..4] != [0; 4]
            {
                self.stale_once = false;
                self.child.0.disable_io();
                self.child.0.enable_io(self.activate).unwrap();
            }
            self.child
                .0
                .sample_gpio(Some((!self.child.0.sink_mask(), self.now * 1000)));
            let reply = self
                .child
                .0
                .exchange(&mut self.child.1, &req, self.now)
                .unwrap();
            self.root
                .0
                .directory()
                .unwrap()
                .upstream(via, &reply)
                .unwrap();
            self.root.0.note_forward(2, self.child.0.seq_floor());
            reply
        };
        if clear && self.fault_after_clear {
            self.root.0.observe_interlocks(true, false, true);
        }
        if (h.opcode == opcode::STOP || clear) && self.lose_ack {
            return Err(io::ErrorKind::BrokenPipe.into());
        }
        let mut encoded = [0; MAX_WIRE];
        let n = reply.encode(&mut encoded).unwrap();
        self.out.extend_from_slice(&encoded[..n]);
        Ok(())
    }
    fn receive(&mut self, bytes: &mut [u8], _: Duration) -> io::Result<usize> {
        let n = bytes.len().min(self.out.len());
        bytes[..n].copy_from_slice(&self.out[..n]);
        self.out.drain(..n);
        Ok(n)
    }
}

#[test]
fn real_descriptors_while_card_activates_then_stop_releases_dtr() {
    let mut usb = FixtureUsb::new(true);
    usb.stale_once = true;
    let mut link = Bench::new(usb);
    link.discover().unwrap();
    let offer = link.fixture_offer().unwrap();
    assert_eq!(link.profile(offer.peer()).unwrap().card, Card::Empty);
    let rails = link.telemetry(offer.root()).unwrap().rails;
    assert!(rails[0].main_mv.is_none());
    assert_eq!(rails[1].main_mv.unwrap().value.0, 11996);
    assert_eq!(rails[1].main_ua.unwrap().value.0, 42812);
    assert_eq!(rails[1].aux_mv.unwrap().value.0, 4998);
    assert_eq!(rails[1].aux_ua.unwrap().value.0, -274);
    assert_eq!(rails[1].aux_ua.unwrap().source, Source::Measured);
    link.enable_fixture(offer).unwrap();
    assert_eq!(link.run_signal(), RunSignal::Requested);
    assert!(link.fixture_offer().is_none());
    let peer = offer.peer();
    assert_eq!(link.profile(peer).unwrap().card_uid, Some(offer.slot()));
    let pin = Pin::try_from(7).unwrap();
    let guides = Guides::try_from(1 << 59).unwrap();
    for action in [
        Action::SetGuides(guides),
        Action::SetMode(pin, Mode::OpenDrain),
        Action::SetDrive(pin, Drive::PullLow),
    ] {
        link.execute(peer, action).unwrap();
    }
    let values = link.telemetry(peer).unwrap();
    assert_eq!(values.guides.unwrap().value, guides);
    assert_eq!(values.pins[7].level.unwrap().value, Level::Low);
    assert!(link.stop_all().unwrap().iter().all(|(_, r)| r.is_ok()));
    assert_eq!(link.run_signal(), RunSignal::Withdrawn);
    assert!(link.execute(peer, Action::SetGuides(guides)).is_err());
    link.discover().unwrap();
    assert_eq!(link.profile(peer).unwrap().card, Card::Empty);
    assert_ne!(link.fixture_offer(), Some(offer));
    assert!(link.enable_fixture(offer).is_err());
    let usb = link.into_inner();
    assert!(!usb.stale_once);
    assert_eq!(usb.dtr, [true, false]);
    assert_eq!(
        usb.stopped,
        [(2, RunSignal::Withdrawn), (1, RunSignal::Withdrawn)]
    );
    // Emergency path deliberately drops RUN immediately, independent of the
    // child or the UART path remaining reachable.
    assert_eq!(usb.sink_at_drop, Some(1 << 7));
    assert_eq!(
        usb.mutations,
        [
            opcode::CALL,
            opcode::SET,
            opcode::SET,
            opcode::SET,
            opcode::STOP,
            opcode::STOP
        ]
    );
}
fn driving(lose_ack: bool) -> (Bench<FixtureUsb>, g1_domain::Target) {
    let mut usb = FixtureUsb::new(true);
    usb.lose_ack = lose_ack;
    let mut link = Bench::new(usb);
    link.discover().unwrap();
    let offer = link.fixture_offer().unwrap();
    link.enable_fixture(offer).unwrap();
    let peer = offer.peer();
    let pin = Pin::try_from(0).unwrap();
    link.execute(peer, Action::SetMode(pin, Mode::OpenDrain))
        .unwrap();
    link.execute(peer, Action::SetDrive(pin, Drive::PullLow))
        .unwrap();
    assert_eq!(
        link.telemetry(peer).unwrap().pins[0].level.unwrap().value,
        Level::Low
    );
    (link, peer)
}
#[test]
fn normal_quit_sends_only_child_stop_then_withdraws_the_parent_signal() {
    let (mut link, peer) = driving(false);
    link.set_interrupt(Arc::new(AtomicBool::new(false)));
    link.set_closing(Arc::new(AtomicBool::new(true)));
    assert!(matches!(link.telemetry(peer), Err(Error::Cancelled)));
    assert_eq!(link.run_signal(), RunSignal::Requested);
    assert_eq!(link.finish_fixture().unwrap(), Some(peer));
    assert_eq!(link.finish_fixture().unwrap(), None);
    assert!(link.topology().is_err());
    let usb = link.into_inner();
    assert_eq!(usb.stopped, [(2, RunSignal::Requested)]);
    assert_eq!(usb.sink_at_drop, Some(0));
    assert_eq!(usb.dtr, [true, false]);
}
#[test]
fn normal_rediscovery_disarms_before_fetching_a_new_capability_set() {
    let (mut link, peer) = driving(false);
    link.discover().unwrap();
    assert_eq!(link.profile(peer).unwrap().card, Card::Empty);
    let usb = link.into_inner();
    assert_eq!(usb.stopped, [(2, RunSignal::Requested)]);
    assert_eq!(usb.sink_at_drop, Some(0));
    assert_eq!(usb.dtr, [true, false]);
}
#[test]
fn missing_child_stop_ack_is_reported_but_cannot_keep_dtr_asserted() {
    let (mut link, _) = driving(true);
    assert!(matches!(link.finish_fixture(), Err(Error::Fixture(_))));
    assert_eq!(link.run_signal(), RunSignal::Withdrawn);
    assert!(link.topology().is_err());
    let usb = link.into_inner();
    assert_eq!(usb.stopped, [(2, RunSignal::Requested)]);
    assert_eq!(usb.dtr, [true, false]);
}
#[test]
fn silicon_fallback_default_firmware_and_no_line_cannot_grant_run() {
    for case in 0..3 {
        let mut usb = FixtureUsb::new(case != 0);
        match case {
            1 => usb.root.0.set_board_options(false, None),
            2 => usb.line = RunSignal::Unavailable,
            _ => {}
        }
        let mut link = Bench::new(usb);
        let root = link.discover().unwrap().node(Address::ROOT).unwrap().target;
        assert!(link.fixture_offer().is_none());
        assert!(link.telemetry(root).is_ok());
        if case == 2 {
            assert!(
                link.execute(root, Action::Identify(IdentifyMs::try_from(100).unwrap()))
                    .is_err()
            );
        }
        assert!(link.execute(root, Action::Stop).is_ok());
        let usb = link.into_inner();
        assert!(usb.dtr.is_empty());
        assert_eq!(usb.mutations, [opcode::STOP]);
    }
}
#[test]
fn slow_health_uses_only_bounded_readback_of_the_same_standby_pair() {
    for (scans, ready) in [(2, true), (6, false)] {
        let mut usb = FixtureUsb::new(true);
        usb.scans_before_ready = scans;
        let mut link = Bench::new(usb);
        link.discover().unwrap();
        let offer = link.fixture_offer().unwrap();
        let result = link.enable_fixture(offer);
        if ready {
            result.unwrap();
            assert_eq!(link.profile(offer.peer()).unwrap().card, Card::Gpio);
            assert_eq!(link.run_signal(), RunSignal::Requested);
        } else {
            assert!(matches!(result, Err(Error::Fixture(_))));
            assert!(link.topology().is_err());
            assert_eq!(link.run_signal(), RunSignal::Withdrawn);
        }
        let usb = link.into_inner();
        assert_eq!(usb.scans_before_ready, u8::from(!ready));
        assert_eq!(usb.mutations, [opcode::CALL]);
    }
}
#[test]
fn swapped_card_disarms_before_first_set() {
    let mut usb = FixtureUsb::new(true);
    usb.activate = IoCard::new([5; 16]).unwrap();
    let mut link = Bench::new(usb);
    link.discover().unwrap();
    assert!(matches!(
        link.enable_fixture(link.fixture_offer().unwrap()),
        Err(Error::Fixture(_))
    ));
    assert!(link.topology().is_err());
    let usb = link.into_inner();
    assert_eq!(usb.dtr, [true, false]);
    assert_eq!(usb.mutations, [opcode::CALL]);
}
#[test]
fn a_port_reopen_or_old_discovery_cannot_authorize_run() {
    let mut link = Bench::new(FixtureUsb::new(true));
    link.discover().unwrap();
    let mut usb = link.into_inner();
    usb.set_run(true).unwrap();
    assert!(!usb.root.0.sample_dtr(500, true));
    usb.set_run(false).unwrap();
    usb.set_run(true).unwrap();
    assert!(!usb.root.0.sample_dtr(900, true));
    assert_eq!(usb.child.0.card(), g1_device::node::Card::Empty);
    assert!(usb.mutations.is_empty());
}
#[test]
fn interrupted_authorization_is_not_retried_or_promoted_to_io() {
    let mut usb = FixtureUsb::new(true);
    usb.detach_before_grant = true;
    let mut link = Bench::new(usb);
    link.discover().unwrap();
    let grant = link.fixture_offer().unwrap();
    assert!(matches!(
        link.enable_fixture(grant),
        Err(Error::Rejected(_))
    ));
    let usb = link.into_inner();
    assert_eq!(usb.dtr, [true, false]);
    assert_eq!(usb.mutations, [opcode::CALL]);
}
#[test]
fn stop_during_initialization_drops_dtr_without_waiting_for_another_command() {
    let flag = Arc::new(AtomicBool::new(false));
    let mut usb = FixtureUsb::new(true);
    usb.interrupt = Some(flag.clone());
    let mut link = Bench::new(usb);
    link.set_interrupt(flag);
    link.discover().unwrap();
    assert!(matches!(
        link.enable_fixture(link.fixture_offer().unwrap()),
        Err(Error::Cancelled)
    ));
    assert_eq!(link.into_inner().dtr, [true, false]);
}

#[test]
fn maintenance_checks_fresh_faults_and_reads_back_after_a_single_clear_call() {
    for (lost_ack, new_fault) in [(false, false), (true, false), (false, true)] {
        let mut usb = FixtureUsb::new(true);
        usb.root.0.set_board_options(false, None);
        usb.root.0.observe_interlocks(true, false, false);
        usb.root.0.observe_interlocks(true, true, true);
        usb.lose_ack = lost_ack;
        usb.fault_after_clear = new_fault;
        let mut link = Bench::new(usb);
        let root = link.discover().unwrap().node(Address::ROOT).unwrap().target;
        let outcome = link.clear_root_fault(root);
        if lost_ack || new_fault {
            assert!(matches!(outcome, Err(Error::Maintenance(_))));
        } else {
            let observed = outcome.unwrap();
            assert_eq!(observed.target, root);
            assert_eq!(
                observed.previous_fault_bits,
                fault::BOARD_FAULT | fault::UNHEALTHY
            );
            assert_eq!(
                (observed.state, observed.fault_bits),
                (BoardState::Ready, 0)
            );
        }
        let usb = link.into_inner();
        assert_eq!(usb.root.0.fault_bits() != 0, new_fault);
        assert_eq!(usb.after_clear, [opcode::CALL, opcode::GET, opcode::GET]);
        assert_eq!(usb.mutations, [opcode::CALL]);
        assert!(usb.dtr.is_empty());
    }
}
#[test]
fn root_maintenance_cannot_clear_a_live_fault_or_a_hardware_stop() {
    for physical_stop in [false, true] {
        let mut usb = FixtureUsb::new(true);
        usb.root.0.observe_interlocks(!physical_stop, false, true);
        if physical_stop {
            // Even if the physical input recovered the STOP latch is final.
            usb.root.0.observe_interlocks(true, true, true);
        }
        let mut link = Bench::new(usb);
        let root = link.discover().unwrap().node(Address::ROOT).unwrap().target;
        let outcome = link.clear_root_fault(root);
        let usb = link.into_inner();
        if physical_stop {
            assert!(matches!(outcome, Err(Error::Maintenance(_))));
            assert!(usb.mutations.is_empty());
        } else {
            assert!(matches!(
                outcome,
                Err(Error::Rejected(g1_wire::Status::Inhibited))
            ));
            assert_eq!(usb.mutations, [opcode::CALL]);
        }
        assert_ne!(usb.root.0.fault_bits(), 0);
        assert!(usb.dtr.is_empty());
    }
}
#[test]
fn clear_requires_a_matching_root_idle_network_low_dtr_and_a_real_fault() {
    for case in 0..8 {
        let mut usb = FixtureUsb::paired(
            provision(true, case != 0, case == 1),
            provision(false, true, case == 2),
        );
        if case != 3 {
            usb.root.0.observe_interlocks(true, false, true);
            usb.root.0.observe_interlocks(true, true, true);
        }
        if case == 4 {
            usb.line = RunSignal::Unavailable;
        }
        if case == 5 {
            usb.line = RunSignal::Emulated;
        }
        let mut link = Bench::new(usb);
        let top = link.discover().unwrap();
        let mut t = top
            .node(Address::try_from(if case == 6 { 2 } else { 1 }).unwrap())
            .unwrap()
            .target;
        if case == 7 {
            t.uid = top.node(Address::try_from(2).unwrap()).unwrap().target.uid;
        }
        assert!(link.clear_root_fault(t).is_err(), "case {case}");
        let usb = link.into_inner();
        assert!(
            usb.mutations.is_empty() && usb.dtr.is_empty(),
            "case {case}"
        );
    }
}
