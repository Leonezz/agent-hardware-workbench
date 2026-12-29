use ed25519_dalek::SigningKey;
use g1_domain::{
    Action, Address, Card, Drive, Guides, IntegrationMs, Level, Mode, Pin, Source, Target,
};
use g1_host::{
    Bench, Error, Transport,
    ota::{DevicePhase, Observed, Pending, Ready, Stage},
    release::{TrustAnchor, VerifiedRelease, sign},
};
use g1_links::{BootWatch, Channel, SimBridge};
use g1_wire::{Decoder, Frame, Kind, MAX_WIRE, opcode};
use std::{
    io,
    sync::{Arc, Mutex},
    time::Duration,
};

#[derive(Default)]
struct Commands {
    now: u64,
    reset: Option<Address>,
    lose: Option<u16>,
    splice: Option<Kind>,
    bad_crc: bool,
    wrong_object: bool,
    transmitted: Vec<u16>,
}
type Control = Arc<Mutex<Commands>>;
struct Rig {
    control: Control,
    sim: SimBridge,
    buffer: Vec<u8>,
}
fn append(frame: &Frame, buffer: &mut Vec<u8>) {
    let mut bytes = [0; MAX_WIRE];
    let n = frame.encode(&mut bytes).unwrap();
    buffer.extend_from_slice(&bytes[..n]);
}
impl Transport for Rig {
    fn run_signal(&self) -> g1_host::RunSignal {
        g1_host::RunSignal::Emulated
    }
    fn send(&mut self, bytes: &[u8], timeout: Duration) -> io::Result<()> {
        let mut decoder = Decoder::new();
        let req = bytes
            .iter()
            .find_map(|b| decoder.push(*b).unwrap())
            .unwrap();
        let mut plan = self.control.lock().unwrap();
        if let Some(addr) = plan.reset.take() {
            assert!(self.sim.power_cycle(addr));
        }
        let op = req.header.opcode;
        if matches!(
            op,
            opcode::OTA_BEGIN
                | opcode::OTA_CHUNK
                | opcode::OTA_FINISH
                | opcode::OTA_REBOOT
                | opcode::OTA_CONFIRM
                | opcode::OTA_ABORT
        ) {
            assert_eq!(timeout, Duration::from_secs(10));
        }
        plan.transmitted.push(op);
        let mut response = self.sim.exchange(req, plan.now).unwrap();
        if plan.lose == Some(op) {
            plan.lose = None;
            return Ok(());
        }
        if std::mem::take(&mut plan.wrong_object) {
            let mut body = response.body().to_vec();
            body[20] ^= 1;
            response = Frame::new(response.header, &body).unwrap();
        }
        if std::mem::take(&mut plan.bad_crc) {
            append(&response, &mut self.buffer);
            self.buffer[2] ^= 0x04;
            let mut unrelated = response.clone();
            unrelated.header.seq += 2;
            append(&unrelated, &mut self.buffer);
        }
        append(&response, &mut self.buffer);
        if let Some(kind) = plan.splice.take() {
            let mut h = response.header;
            h.kind = kind;
            let mut body = vec![0; 16];
            body[0] = 127;
            body[8] = 2;
            body[12] = 1;
            body.extend([0x7d, 0x7e]);
            append(&Frame::new(h, &body).unwrap(), &mut self.buffer);
        }
        Ok(())
    }
    fn receive(&mut self, bytes: &mut [u8], _: Duration) -> io::Result<usize> {
        if self.buffer.is_empty() {
            return Err(io::ErrorKind::TimedOut.into());
        }
        let n = bytes.len().min(self.buffer.len());
        bytes[..n].copy_from_slice(&self.buffer[..n]);
        self.buffer.drain(..n);
        Ok(n)
    }
}
fn fixture() -> (Bench<Rig>, Control, SigningKey) {
    let key = SigningKey::from_bytes(&[42; 32]);
    let control = Control::default();
    let rig = Rig {
        control: control.clone(),
        sim: SimBridge::new(key.verifying_key().to_bytes()),
        buffer: vec![],
    };
    (Bench::new(rig), control, key)
}
fn release(key: &SigningKey, version: u32, fill: u8) -> VerifiedRelease {
    let signed = sign(key, version, &[fill; 1243]).unwrap();
    let anchor = TrustAnchor::new(key.verifying_key().to_bytes()).unwrap();
    VerifiedRelease::verify(&signed, anchor).unwrap()
}
fn target(b: &Bench<Rig>, addr: u16) -> Target {
    b.topology()
        .unwrap()
        .node(addr.try_into().unwrap())
        .unwrap()
        .target
}
fn staged(b: &mut Bench<Rig>, t: Target, release: VerifiedRelease) -> Stage<Ready> {
    let Pending::Receiving(mut stage) = b.begin_update(t, release).unwrap() else {
        panic!()
    };
    while !stage.all_acked() {
        b.transmit_next(&mut stage).unwrap();
    }
    b.seal_update(stage).unwrap()
}

#[test]
fn real_device_reducer_over_fragmented_serialized_loopback() {
    let mut c = Channel::Simulation.connect(None).unwrap();
    let b = &mut c.bench;
    let t = b
        .discover()
        .unwrap()
        .node(4.try_into().unwrap())
        .unwrap()
        .target;
    let p = b.profile(t).unwrap();
    assert_eq!(p.card, Card::Light);
    let value = b.telemetry(t).unwrap().illuminance_mlx.unwrap();
    assert_eq!(value.value.0, 38420);
    assert_eq!(value.source, Source::Measured);
    b.execute(
        t,
        Action::SetIntegration(IntegrationMs::try_from(70).unwrap()),
    )
    .unwrap();
    assert_eq!(b.telemetry(t).unwrap().exposure_ms.unwrap().value.get(), 70);
    assert!(matches!(
        b.execute(t, Action::SetGuides(Guides::OFF)),
        Err(Error::Unsupported)
    ));
    let stopped = b.stop_all().unwrap();
    assert_eq!(stopped.len(), 4);
    assert_eq!(stopped.last().unwrap().0.addr, Address::ROOT);
    assert!(stopped.iter().all(|(_, r)| r.is_ok()));
    assert_eq!(b.stats().invalid, 0);
}
#[test]
fn open_drain_readback_lease_and_60_bit_leds_are_independent() {
    let (mut b, control, _) = fixture();
    b.discover().unwrap();
    let t = target(&b, 2);
    let pin = Pin::try_from(2).unwrap();
    let mask = Guides::try_from((1u64 << 59) | 1).unwrap();
    assert_eq!(
        serde_json::to_string(&mask).unwrap(),
        r#""0x800000000000001""#
    );
    assert!(Guides::try_from(1u64 << 60).is_err());
    assert!(b.execute(t, Action::SetDrive(pin, Drive::PullLow)).is_err());
    b.execute(t, Action::SetGuides(mask)).unwrap();
    b.execute(t, Action::SetMode(pin, Mode::OpenDrain)).unwrap();
    let sample = b.telemetry(t).unwrap().pins[2].level.unwrap();
    assert_eq!(
        (sample.source, sample.value),
        (Source::Measured, Level::High)
    );
    b.execute(t, Action::SetDrive(pin, Drive::PullLow)).unwrap();
    assert_eq!(
        b.telemetry(t).unwrap().pins[2].level.unwrap().value,
        Level::Low
    );
    control.lock().unwrap().now = 301;
    let expired = b.telemetry(t).unwrap();
    assert_eq!(expired.pins[2].mode.unwrap().value, Mode::HighImpedance);
    assert_eq!(expired.guides.unwrap().value, mask);
    b.execute(t, Action::Stop).unwrap();
    assert_eq!(b.telemetry(t).unwrap().guides.unwrap().value, Guides::OFF);
}
#[test]
fn never_enable_an_unrecognised_output_even_with_the_same_property_ids() {
    let (mut b, _, _) = fixture();
    b.discover().unwrap();
    let mut profile = b.profile(target(&b, 2)).unwrap().clone();
    let set = Action::SetMode(Pin::try_from(0).unwrap(), Mode::OpenDrain);
    assert!(profile.supports(set));
    profile
        .endpoints
        .iter_mut()
        .find(|e| e.id == 256)
        .unwrap()
        .drive = None;
    assert!(!profile.supports(set));
    profile.required.push("unknown".into());
    assert!(!profile.supports(Action::SetGuides(Guides::OFF)));
    assert!(profile.supports(Action::Stop));
}
#[test]
fn object_crc_and_identity_checked_before_publishing_and_per_request() {
    let (mut b, control, _) = fixture();
    control.lock().unwrap().wrong_object = true;
    assert!(matches!(b.discover(), Err(Error::Malformed(_))));
    assert!(b.topology().is_err());
    b.discover().unwrap();
    let prior = target(&b, 2);
    control.lock().unwrap().reset = Some(prior.addr);
    assert!(matches!(b.telemetry(prior), Err(Error::Stale)));
    b.discover().unwrap();
    let now = target(&b, 2);
    assert!(now.same_board(prior));
    assert_ne!(now.binding, prior.binding);
    let tx = b.stats().tx_frames;
    assert!(matches!(b.execute(prior, Action::Stop), Err(Error::Stale)));
    assert_eq!(b.stats().tx_frames, tx);
}
#[test]
fn malformed_unrelated_and_glued_frames_use_the_same_receiver() {
    let (mut b, control, _) = fixture();
    b.discover().unwrap();
    let t = target(&b, 1);
    {
        let mut plan = control.lock().unwrap();
        plan.bad_crc = true;
        plan.splice = Some(Kind::Event);
    }
    b.execute(t, Action::Stop).unwrap();
    let e = b.events().next().unwrap();
    assert_eq!(
        (e.source, e.tick_us, e.count, e.lost, e.payload),
        (t, 127, 2, 1, vec![0x7d, 0x7e])
    );
    assert_eq!(b.stats().invalid, 1);
    assert_eq!(b.stats().discarded, 1);
    control.lock().unwrap().splice = Some(Kind::Notify);
    assert!(matches!(b.execute(t, Action::Stop), Err(Error::Stale)));
    assert!(b.topology().is_err());
}
#[test]
fn packages_resume_by_manifest_not_version_and_reconcile_lost_ack() {
    let (mut b, control, key) = fixture();
    b.discover().unwrap();
    let t = target(&b, 2);
    let image = release(&key, 2, 126);
    let Pending::Receiving(mut first) = b.begin_update(t, image.clone()).unwrap() else {
        panic!()
    };
    control.lock().unwrap().lose = Some(opcode::OTA_CHUNK);
    assert!(matches!(b.transmit_next(&mut first), Err(Error::Timeout)));
    assert_eq!(first.next_offset(), 0);
    assert!(b.begin_update(t, release(&key, 2, 123)).is_err());
    let mut b = Bench::new(b.into_inner());
    b.discover().unwrap();
    let Pending::Receiving(mut resumed) = b.begin_update(t, image.clone()).unwrap() else {
        panic!()
    };
    assert_eq!(resumed.next_offset(), 240);
    while !resumed.all_acked() {
        b.transmit_next(&mut resumed).unwrap();
    }
    b.seal_update(resumed).unwrap();
    let Pending::Ready(ready) = b.begin_update(t, image.clone()).unwrap() else {
        panic!()
    };
    control.lock().unwrap().lose = Some(opcode::OTA_REBOOT);
    let awaiting = b.boot_trial(ready).unwrap();
    assert!(!awaiting.acknowledged);
    assert!(b.topology().is_err());
    let Observed::Trial(trial) = b.observe_boot(&awaiting).unwrap() else {
        panic!()
    };
    assert!(trial.target().same_board(t));
    assert_ne!(trial.target().binding, t.binding);
    assert!(b.abort_update(trial.target()).is_err());
    let updated = trial.target();
    let done = b.confirm_update(trial).unwrap();
    assert_eq!((done.phase, done.confirmed), (DevicePhase::Idle, 2));
    assert!(b.begin_update(updated, image).is_err());
    let plan = control.lock().unwrap();
    assert_eq!(
        plan.transmitted
            .iter()
            .filter(|&&op| op == opcode::OTA_REBOOT)
            .count(),
        1
    );
    assert_eq!(
        plan.transmitted
            .iter()
            .filter(|&&op| op == opcode::OTA_CHUNK)
            .count(),
        6
    );
}
#[test]
fn cancel_roll_back_and_watchdog_keep_the_last_confirmed_release() {
    let (mut b, control, key) = fixture();
    b.discover().unwrap();
    let t = target(&b, 4);
    let image = release(&key, 2, 125);
    let Pending::Receiving(mut first) = b.begin_update(t, image.clone()).unwrap() else {
        panic!()
    };
    b.transmit_next(&mut first).unwrap();
    assert_eq!(b.abort_update(t).unwrap().phase, DevicePhase::Idle);
    assert!(b.transmit_next(&mut first).is_err());
    let sealed = staged(&mut b, t, image.clone());
    let boot = b.boot_trial(sealed).unwrap();
    let Observed::Trial(trial) = b.observe_boot(&boot).unwrap() else {
        panic!()
    };
    let revert = b.rollback(trial).unwrap();
    let Observed::RolledBack(t) = b.observe_boot(&revert).unwrap() else {
        panic!()
    };
    let sealed = staged(&mut b, t, image);
    let boot = b.boot_trial(sealed).unwrap();
    let Observed::Trial(_) = b.observe_boot(&boot).unwrap() else {
        panic!()
    };
    control.lock().unwrap().now = 30_001;
    let Observed::RolledBack(restored) = b.observe_boot(&boot).unwrap() else {
        panic!()
    };
    assert_eq!(b.ota_status(restored).unwrap().running, 1);
}

#[test]
fn missing_discovery_after_trial_expiry_is_retried_read_only_until_rollback_is_observed() {
    let (mut b, control, key) = fixture();
    b.discover().unwrap();
    let t = target(&b, 2);
    let sealed = staged(&mut b, t, release(&key, 2, 125));
    let boot = b.boot_trial(sealed).unwrap();
    let Observed::Trial(trial) = b.observe_boot(&boot).unwrap() else {
        panic!()
    };
    let mut connection = Channel::Simulation.connect(None).unwrap();
    connection.bench = Bench::new(Box::new(b.into_inner()));
    {
        let mut c = control.lock().unwrap();
        c.transmitted.clear();
        c.lose = Some(opcode::DISCOVER);
        c.now = 30_001;
    }
    let watch = BootWatch::lost_trial(&mut connection, trial, Some(&Error::Timeout));
    let Observed::RolledBack(restored) = watch.wait(&mut connection).unwrap() else {
        panic!()
    };
    assert!(restored.same_board(t));
    assert_eq!(connection.bench.ota_status(restored).unwrap().running, 1);
    let c = control.lock().unwrap();
    assert!(c.transmitted.iter().all(|op| matches!(
        *op,
        opcode::DISCOVER | opcode::DESCRIBE | opcode::OTA_STATUS | opcode::OTA_MANIFEST
    )));
    assert_eq!(c.transmitted[..2], [opcode::DISCOVER; 2]);
}

#[cfg(unix)]
#[test]
fn serial_adapter_round_trips_via_real_kernel_pty_no_hardware_required() {
    use g1_links::UsbSerial;
    use serial2::SerialPort;
    let (client, mut peer) = SerialPort::pair().unwrap();
    peer.set_read_timeout(Duration::from_secs(2)).unwrap();
    let gateway = std::thread::spawn(move || {
        let mut bridge = SimBridge::new([0; 32]);
        let mut bytes = [0u8; 97];
        while let Ok(n) = peer.read(&mut bytes) {
            if n == 0 {
                break;
            }
            bridge.feed(&bytes[..n], 1, |reply| peer.write_all(reply).unwrap());
        }
    });
    let mut bench = Bench::new(UsbSerial::from_port(client));
    let t = bench
        .discover()
        .unwrap()
        .node(Address::ROOT)
        .unwrap()
        .target;
    assert_eq!(bench.telemetry(t).unwrap().current_ma.unwrap().value.0, 792);
    drop(bench);
    gateway.join().unwrap();
}
