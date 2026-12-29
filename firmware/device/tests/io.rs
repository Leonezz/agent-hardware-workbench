use g1_device::io::{self, CardBus, Sequencer};
use g1_wire::Status;
#[derive(Default)]
struct Bus {
    led: bool,
    steps: Vec<(u8, u8)>,
    fail: bool,
}
impl CardBus for Bus {
    fn shift(&mut self, bytes: [u8; 8]) -> Result<(), Status> {
        assert_eq!(bytes, [0; 8]);
        assert!(self.steps.is_empty());
        self.led = true;
        Ok(())
    }
    fn write(&mut self, addr: u8, reg: u8, v: u8) -> Result<(), Status> {
        assert!(self.led);
        assert_eq!(addr, 0x74);
        self.steps.push((reg, v));
        Ok(())
    }
    fn read(&mut self, addr: u8, reg: u8) -> Result<u8, Status> {
        assert_eq!(addr, 0x74);
        let &(r, v) = self.steps.last().unwrap();
        assert_eq!(reg, r);
        Ok(v ^ u8::from(self.fail))
    }
}
#[test]
fn health_delay_clear_led_then_latch_before_configuration() {
    let mut bus = Bus::default();
    let mut seq = Sequencer::default();
    assert!(seq.start(0).unwrap().f3v3);
    for now in (50..350).step_by(50) {
        assert!(!seq.step(now, true, true, &mut bus).unwrap().release);
    }
    assert_eq!(io::HEALTH_WINDOW_MS, 350);
    let plan = seq.step(350, true, true, &mut bus).unwrap();
    assert!(plan.release && !plan.permit && !seq.ready() && !bus.led);
    let plan = seq.step(400, true, true, &mut bus).unwrap();
    assert!(seq.ready() && !plan.permit);
    assert_eq!(bus.steps, [(3, 0), (6, 255), (4, 0), (7, 0)]);
    assert_eq!(seq.step(450, true, false, &mut bus), Err(Status::Inhibited));
    assert!(!seq.ready());
    assert!(seq.start(500).is_err());
    assert!(seq.reset(false).is_err());
    seq.reset(true).unwrap();
    assert!(seq.start(501).is_ok());
}
#[test]
fn no_health_lost_lease_or_readback_mismatch_keeps_gate_closed() {
    for health in [false, true] {
        let mut bus = Bus {
            fail: true,
            ..Bus::default()
        };
        let mut seq = Sequencer::default();
        seq.start(0).unwrap();
        for now in (50..if health { 400 } else { 550 }).step_by(50) {
            assert!(!seq.step(now, true, health, &mut bus).unwrap().permit);
        }
        assert_eq!(
            seq.step(if health { 400 } else { 550 }, true, health, &mut bus),
            Err(Status::Fault)
        );
        assert!(!seq.ready());
        assert_eq!(bus.steps.len(), usize::from(health));
        assert!(!seq.revoke().f3v3);
    }
    let mut bus = Bus::default();
    let mut seq = Sequencer::default();
    seq.start(0).unwrap();
    assert_eq!(seq.step(301, true, true, &mut bus), Err(Status::Inhibited));
}
#[test]
fn health_window_tolerates_a_late_refresh_without_releasing_early() {
    let mut bus = Bus::default();
    let mut seq = Sequencer::default();
    seq.start(0).unwrap();
    for now in [50, 100, 150, 200, 250, 300, 345] {
        assert!(!seq.step(now, true, true, &mut bus).unwrap().release);
    }
    assert!(seq.step(405, true, true, &mut bus).unwrap().release);
    assert!(!seq.ready());
    seq.step(460, true, true, &mut bus).unwrap();
    assert!(seq.ready());
}

#[test]
fn host_dtr_requires_fresh_low_discovery_explicit_call_and_debounce() {
    let mut g = g1_device::bench::HostGate::default();
    assert!(!g.sample(1, true));
    assert!(!g.authorize(20));
    g.discovered(1000, true);
    assert!(!g.authorize(1200));
    g.discovered(1201, false);
    assert!(!g.sample(1202, true));
    assert!(!g.sample(1600, true));
    assert!(g.authorize(1601));
    assert!(!g.sample(1750, true));
    assert!(g.sample(1751, true));
    assert!(!g.sample(1752, false));
    assert!(!g.sample(2000, true));
    assert!(!g.authorize(2001));
    g.discovered(2100, false);
    assert!(!g.sample(7100, true));
    assert!(!g.authorize(7100));
    g.discovered(7200, false);
    assert!(!g.sample(7201, true));
    assert!(!g.sample(7202, false));
    assert!(!g.authorize(7203));
}

#[test]
fn explicit_hardware_clear_is_two_idle_clear_two_idle_and_requires_disarm() {
    use g1_device::guard::{Link, checksum};
    let mut guard = Link::default();
    let mut echo = 129u8;
    let mut state = 0xc7;
    let mut commands = Vec::new();
    let result = guard
        .clear_disarmed(|tx| {
            assert_eq!(tx[0], 0xa5);
            assert_eq!(tx[5], !tx[6]);
            assert_eq!(checksum(&tx[..7]), tx[7]);
            if !commands.is_empty() {
                assert_eq!(tx[5], echo.wrapping_add(1));
            }
            commands.push(tx[1]);
            assert_eq!(tx[2..5], [0, 0, 0]);
            let mut resp = [0x5a, state, 0, 15, 15, 0, echo, 0];
            resp[7] = checksum(&resp[..7]);
            if tx[1] == 0x20 {
                state = 0xc5;
            }
            echo = tx[5];
            Ok(resp)
        })
        .unwrap();
    assert!(result.safe(true));
    assert_eq!(commands, [0, 0, 0x20, 0, 0]);
    commands.clear();
    let r = guard.clear_disarmed(|tx| {
        commands.push(tx[1]);
        let mut resp = [0x5a, 0xd7, 0, 15, 15, 0, echo, 0];
        resp[7] = checksum(&resp[..7]);
        echo = tx[5];
        Ok(resp)
    });
    assert_eq!(r, Err(Status::Inhibited));
    assert_eq!(commands, [0, 0]);
}

#[test]
fn maintenance_re_primes_lease_with_idle_only_and_never_clears_a_real_fault() {
    use g1_device::guard::{Link, checksum};
    let mut link = Link::default();
    let mut seq = 199;
    let mut count = 0;
    for fault in [false, false, true] {
        let mut leased = false;
        let s = link
            .idle(|tx| {
                assert_eq!(&tx[1..5], &[0; 4]);
                assert_eq!(checksum(&tx[..7]), tx[7]);
                let mut rx = [
                    0x5a,
                    0x45 | if leased { 128 } else { 0 } | if fault { 2 } else { 0 },
                    0,
                    15,
                    15,
                    0,
                    seq,
                    0,
                ];
                rx[7] = checksum(&rx[..7]);
                seq = tx[5];
                leased = true;
                count += 1;
                Ok(rx)
            })
            .unwrap();
        assert_eq!(s.safe(true), !fault);
    }
    assert_eq!(count, 6);
}

fn idle_status(root: bool) -> g1_device::guard::Feedback {
    use g1_device::guard::{Feedback, checksum};
    let mut b = [
        0x5a,
        if root { 0xc5 } else { 0x85 },
        if root { 0 } else { 0x88 },
        15,
        15,
        0,
        1,
        0,
    ];
    b[7] = checksum(&b[..7]);
    Feedback::decode(b, 1).unwrap()
}
#[test]
fn only_cold_unsynchronized_spi_pd_and_parent_selection_get_a_bounded_wait() {
    use g1_device::guard::{
        STARTUP_MS, Startup,
        StartupState::{Latched, Ready, Waiting},
    };
    for root in [false, true] {
        let mut gate = Startup::new(root, 10);
        let good = idle_status(root);
        let mut ramp = good;
        if root {
            ramp.main_good = false;
        } else {
            ramp.parent = 0;
        }
        for (time, result) in [
            (10, Err(Status::BadFormat)),
            (30, Err(Status::Stale)),
            (50, Ok(ramp)),
            (500, Ok(ramp)),
        ] {
            assert_eq!(gate.observe(time, true, true, result), Waiting);
        }
        assert_eq!(
            gate.observe(10 + STARTUP_MS - 1, true, true, Ok(good)),
            Ready(good)
        );
        let mut late = Startup::new(root, 10);
        assert_eq!(late.observe(100, true, true, Ok(ramp)), Waiting);
        let timeout = late.observe(10 + STARTUP_MS, true, true, Ok(good));
        assert_eq!(
            timeout,
            Latched {
                stop_ok: true,
                fault_n: true
            }
        );
        assert_eq!(
            late.observe(10 + STARTUP_MS + 1, true, true, Ok(good)),
            timeout
        );
        let mut lost = Startup::new(root, 0);
        assert_eq!(lost.observe(0, true, true, Ok(ramp)), Waiting);
        assert!(matches!(
            lost.observe(10, true, true, Err(Status::BadFormat)),
            Latched { .. }
        ));
    }
}

#[test]
fn real_stop_fault_overcurrent_and_stale_drive_are_never_masked_at_startup() {
    use g1_device::guard::{Feedback, Startup, StartupState::Latched};
    let ok = idle_status(true);
    for (stop, fault, rx) in [
        (false, true, Err(Status::BadFormat)),
        (true, false, Err(Status::Stale)),
        (
            true,
            true,
            Ok(Feedback {
                stop_ok: false,
                ..ok
            }),
        ),
        (true, true, Ok(Feedback { fault: true, ..ok })),
        (true, true, Ok(Feedback { aux_fault: 1, ..ok })),
        (
            true,
            true,
            Ok(Feedback {
                permitted: true,
                ..ok
            }),
        ),
        (
            true,
            true,
            Ok(Feedback {
                running: true,
                ..ok
            }),
        ),
        (true, true, Ok(Feedback { main_out: 1, ..ok })),
        (
            true,
            true,
            Ok(Feedback {
                leased: false,
                ..ok
            }),
        ),
        (true, true, Ok(Feedback { root: false, ..ok })),
        (true, true, Err(Status::Fault)),
    ] {
        let mut gate = Startup::new(true, 0);
        let latched = gate.observe(0, stop, fault, rx);
        assert!(matches!(latched, Latched { .. }));
        if !stop || rx.is_ok_and(|f| !f.stop_ok) {
            assert!(matches!(latched, Latched { stop_ok: false, .. }));
        }
        assert_eq!(gate.observe(1, true, true, Ok(ok)), latched);
    }
}
