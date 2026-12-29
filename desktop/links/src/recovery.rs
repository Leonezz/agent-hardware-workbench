//! Reconnecting is a read-only operation. The same bounded state machine runs
//! on the desktop worker and the blocking CLI. No USB path is guessed here.
use crate::{Connection, Host};
use g1_domain::Address;
use g1_host::{
    Error, Result, Transport,
    ota::{AwaitBoot, Observed, Stage, Trial},
};
use std::{
    io,
    time::{Duration, Instant},
};

struct Closed;
impl Transport for Closed {
    fn send(&mut self, _: &[u8], _: Duration) -> io::Result<()> {
        Err(io::ErrorKind::NotConnected.into())
    }
    fn receive(&mut self, _: &mut [u8], _: Duration) -> io::Result<usize> {
        Err(io::ErrorKind::NotConnected.into())
    }
}

pub(crate) fn reopen(
    bench: &mut Host,
    open: impl FnOnce() -> Result<Box<dyn Transport>>,
) -> Result<()> {
    // Release even an exclusive/stale TTY before evaluating the open call.
    // If open fails, callers must not retain a route to the old device.
    let release = bench.withdraw_fixture();
    bench.replace_channel(Box::new(Closed));
    release?;
    bench.replace_channel(open()?);
    Ok(())
}

enum Source {
    Reboot(AwaitBoot),
    Trial(Stage<Trial>),
}

/// Keep the signed release and original UID across a disappearing gateway.
/// The trial window also accommodates a full device-side watchdog interval.
pub struct BootWatch {
    source: Source,
    next: Instant,
    deadline: Instant,
    delay: Duration,
    reopen: bool,
}

impl BootWatch {
    pub fn reboot(c: &mut Connection, wait: AwaitBoot) -> Self {
        // A successful ACK also precedes a USB detach on Core. An unobserved
        // child ACK alone says nothing about the gateway's USB connection.
        let reopen = wait.original().addr == Address::ROOT && retire_tty(c);
        Self::new(Source::Reboot(wait), 25, reopen)
    }
    pub fn lost_trial(c: &mut Connection, stage: Stage<Trial>, reason: Option<&Error>) -> Self {
        let reopen = reason.is_some_and(needs_reopen) && retire_tty(c);
        Self::new(Source::Trial(stage), 55, reopen)
    }
    fn new(source: Source, timeout_secs: u64, reopen: bool) -> Self {
        let now = Instant::now();
        Self {
            source,
            next: now + Duration::from_millis(150),
            deadline: now + Duration::from_secs(timeout_secs),
            delay: Duration::from_millis(250),
            reopen,
        }
    }
    pub fn next_attempt(&self) -> Instant {
        self.next
    }
    pub fn attempt(&mut self, c: &mut Connection) -> Result<Option<Observed>> {
        self.probe(c, |c| c.channel.reconnect(&mut c.bench))
    }
    fn probe(
        &mut self,
        c: &mut Connection,
        reconnect: impl FnOnce(&mut Connection) -> Result<()>,
    ) -> Result<Option<Observed>> {
        let now = Instant::now();
        if now >= self.deadline {
            return Err(Error::Update("启动结果尚未确认，重新连接后请先只读查询"));
        }
        if now < self.next {
            return Ok(None);
        }
        if self.reopen {
            if let Err(e) = reconnect(c) {
                return self.retry(c, e);
            }
            self.reopen = false;
        }
        let observation = match &self.source {
            Source::Reboot(wait) => c.bench.observe_boot(wait),
            Source::Trial(stage) => c.bench.observe_trial(stage),
        };
        match observation {
            Ok(outcome) => Ok(Some(outcome)),
            Err(e) => self.retry(c, e),
        }
    }
    fn retry(&mut self, c: &mut Connection, error: Error) -> Result<Option<Observed>> {
        if matches!(
            error,
            Error::Malformed(_)
                | Error::Wire(_)
                | Error::Json(_)
                | Error::Topology(_)
                | Error::SequenceExhausted
                | Error::Unsupported
                | Error::Fixture(_)
                | Error::Maintenance(_)
        ) {
            return Err(error);
        }
        if needs_reopen(&error) {
            self.reopen = retire_tty(c);
        }
        self.next = (Instant::now() + self.delay).min(self.deadline);
        self.delay = (self.delay * 2).min(Duration::from_secs(1));
        Ok(None)
    }
    /// For synchronous tools only. GPUI schedules attempts by next_attempt().
    pub fn wait(mut self, c: &mut Connection) -> Result<Observed> {
        loop {
            std::thread::sleep(self.next.saturating_duration_since(Instant::now()));
            if let Some(observation) = self.attempt(c)? {
                return Ok(observation);
            }
        }
    }
}

/// Close *before* computing the backoff. A live descriptor can keep the old
/// cdc-acm minor allocated while the device re-enumerates. OTA requires RUN
/// withdrawn, and UsbSerial::drop additionally requests DTR low. Dropping a
/// loopback would destroy the firmware and its flash, so it stays connected.
fn retire_tty(c: &mut Connection) -> bool {
    if c.simulated() {
        return false;
    }
    c.bench.replace_channel(Box::new(Closed));
    true
}

fn needs_reopen(error: &Error) -> bool {
    matches!(error, Error::Io(_) | Error::Timeout)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{Channel, SimBridge};
    use g1_host::{Bench, RunSignal, ota::Pending};
    use g1_wire::{Decoder, MAX_WIRE, opcode};
    use std::sync::Mutex;
    use std::sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    };

    struct Exclusive(Arc<AtomicBool>);
    impl Drop for Exclusive {
        fn drop(&mut self) {
            self.0.store(false, Ordering::Release);
        }
    }
    impl Transport for Exclusive {
        fn send(&mut self, _: &[u8], _: Duration) -> io::Result<()> {
            unreachable!()
        }
        fn receive(&mut self, _: &mut [u8], _: Duration) -> io::Result<usize> {
            unreachable!()
        }
    }
    #[test]
    fn old_tty_is_dropped_before_each_open_even_when_the_path_is_absent() {
        let held = Arc::new(AtomicBool::new(true));
        let mut b: Host = Bench::new(Box::new(Exclusive(held.clone())));
        let err = reopen(&mut b, || {
            assert!(!held.load(Ordering::Acquire));
            Err(Error::Io(io::ErrorKind::NotFound.into()))
        });
        assert!(err.is_err() && b.topology().is_err());
        assert!(matches!(b.discover(),Err(Error::Io(e)) if e.kind()==io::ErrorKind::NotConnected));
        reopen(&mut b, || Ok(Box::new(crate::Loopback::new([0; 32])))).unwrap();
        assert_eq!(b.discover().unwrap().nodes().len(), 4);
    }

    // Firmware and flash outlive a single USB handle. The simulated driver
    // refuses to open a second handle until the previous one has been dropped.
    struct Gateway {
        firmware: SimBridge,
        held: bool,
        reboot_ack: bool,
        fail_next: Option<io::ErrorKind>,
        sent: Vec<u16>,
    }
    type Bus = Arc<Mutex<Gateway>>;
    struct Handle {
        bus: Bus,
        out: Vec<u8>,
    }
    impl Drop for Handle {
        fn drop(&mut self) {
            self.bus.lock().unwrap().held = false;
        }
    }
    impl Transport for Handle {
        fn run_signal(&self) -> RunSignal {
            RunSignal::Withdrawn
        }
        fn send(&mut self, bytes: &[u8], _: Duration) -> io::Result<()> {
            let mut decoder = Decoder::new();
            let req = bytes
                .iter()
                .find_map(|&b| decoder.push(b).unwrap())
                .unwrap();
            let mut bus = self.bus.lock().unwrap();
            let op = req.header.opcode;
            bus.sent.push(op);
            if let Some(kind) = bus.fail_next.take() {
                return if kind == io::ErrorKind::TimedOut {
                    Ok(())
                } else {
                    Err(kind.into())
                };
            }
            let reply = bus.firmware.exchange(req, 1).unwrap();
            if op != opcode::OTA_REBOOT || bus.reboot_ack {
                let mut bytes = [0; MAX_WIRE];
                let len = reply.encode(&mut bytes).unwrap();
                self.out.extend_from_slice(&bytes[..len]);
            }
            Ok(())
        }
        fn receive(&mut self, buf: &mut [u8], _: Duration) -> io::Result<usize> {
            if self.out.is_empty() {
                return Err(io::ErrorKind::TimedOut.into());
            }
            let n = self.out.len().min(buf.len());
            buf[..n].copy_from_slice(&self.out[..n]);
            self.out.drain(..n);
            Ok(n)
        }
    }
    fn attach(c: &mut Connection, bus: &Bus) -> Result<()> {
        {
            let mut state = bus.lock().unwrap();
            assert!(!state.held, "reopened before closing the old descriptor");
            state.held = true;
        }
        c.bench.replace_channel(Box::new(Handle {
            bus: bus.clone(),
            out: vec![],
        }));
        Ok(())
    }
    fn booting(addr: u16, ack: bool) -> (Connection, Bus, AwaitBoot) {
        let mut c = Channel::Simulation.connect(None).unwrap();
        let bus = Arc::new(Mutex::new(Gateway {
            firmware: SimBridge::new(c.packages.anchor().unwrap().bytes()),
            held: false,
            reboot_ack: ack,
            fail_next: None,
            sent: vec![],
        }));
        // Inject a serial device double without opening any physical port.
        c.channel = Channel::Serial {
            path: "/nonexistent/g1/ttyACM0".into(),
            baud: 1_000_000,
        };
        attach(&mut c, &bus).unwrap();
        let t = c
            .bench
            .discover()
            .unwrap()
            .node(Address::try_from(addr).unwrap())
            .unwrap()
            .target;
        let Pending::Receiving(mut stage) = c
            .bench
            .begin_update(t, c.packages.demo(2).unwrap())
            .unwrap()
        else {
            panic!()
        };
        while !stage.all_acked() {
            c.bench.transmit_next(&mut stage).unwrap();
        }
        let ready = c.bench.seal_update(stage).unwrap();
        let waiting = c.bench.boot_trial(ready).unwrap();
        assert_eq!(waiting.acknowledged, ack);
        (c, bus, waiting)
    }
    fn trial(watch: &mut BootWatch, c: &mut Connection, bus: &Bus) -> Stage<Trial> {
        watch.next = Instant::now();
        let Some(Observed::Trial(stage)) = watch.probe(c, |c| attach(c, bus)).unwrap() else {
            panic!()
        };
        assert!(bus.lock().unwrap().held);
        stage
    }
    fn only_readback(bus: &Bus) {
        let state = bus.lock().unwrap();
        let reboot = state
            .sent
            .iter()
            .position(|&op| op == opcode::OTA_REBOOT)
            .unwrap();
        assert!(state.sent[reboot + 1..].iter().all(|op| matches!(
            *op,
            opcode::DISCOVER | opcode::DESCRIBE | opcode::OTA_STATUS | opcode::OTA_MANIFEST
        )));
    }
    #[test]
    fn core_releases_before_backoff_but_child_keeps_gateway_even_with_lost_ack() {
        for (addr, ack) in [(1, true), (1, false), (2, true), (2, false)] {
            let (mut c, bus, waiting) = booting(addr, ack);
            assert!(bus.lock().unwrap().held);
            let mut watch = BootWatch::reboot(&mut c, waiting);
            assert_eq!(bus.lock().unwrap().held, addr != 1);
            assert!(watch.deadline.duration_since(watch.next) > Duration::from_secs(20));
            assert!(
                watch
                    .probe(&mut c, |_| panic!("early open"))
                    .unwrap()
                    .is_none()
            );
            if addr == 1 {
                assert!(
                    matches!(c.bench.discover(),Err(Error::Io(e)) if e.kind()==io::ErrorKind::NotConnected)
                );
            }
            assert_eq!(trial(&mut watch, &mut c, &bus).target().addr.get(), addr);
            only_readback(&bus);
        }
    }
    #[test]
    fn io_or_timeout_discards_handle_before_initial_and_subsequent_trial_backoff() {
        let (mut c, bus, waiting) = booting(2, true);
        let mut watch = BootWatch::reboot(&mut c, waiting);
        let mut stage = trial(&mut watch, &mut c, &bus);
        for kind in [io::ErrorKind::TimedOut, io::ErrorKind::BrokenPipe] {
            bus.lock().unwrap().fail_next = Some(kind);
            let error = c.bench.ota_status(stage.target()).unwrap_err();
            assert!(needs_reopen(&error));
            watch = BootWatch::lost_trial(&mut c, stage, Some(&error));
            assert!(!bus.lock().unwrap().held && c.bench.topology().is_err());
            assert!(
                watch
                    .probe(&mut c, |_| panic!("early open"))
                    .unwrap()
                    .is_none()
            );
            watch.next = Instant::now();
            assert!(
                watch
                    .probe(&mut c, |_| Err(Error::Io(io::ErrorKind::NotFound.into())))
                    .unwrap()
                    .is_none()
            );
            assert!(!bus.lock().unwrap().held && watch.next > Instant::now());
            watch.next = Instant::now();
            bus.lock().unwrap().fail_next = Some(kind);
            assert!(watch.probe(&mut c, |c| attach(c, &bus)).unwrap().is_none());
            assert!(!bus.lock().unwrap().held && watch.next > Instant::now());
            stage = trial(&mut watch, &mut c, &bus);
        }
        watch = BootWatch::lost_trial(&mut c, stage, Some(&Error::Stale));
        assert!(bus.lock().unwrap().held);
        watch.deadline = Instant::now();
        let count = c.bench.stats().tx_frames;
        assert!(watch.attempt(&mut c).is_err());
        assert_eq!(c.bench.stats().tx_frames, count);
        only_readback(&bus);
    }
    #[cfg(unix)]
    #[test]
    fn acknowledged_core_boot_closes_a_real_kernel_pty_before_first_probe() {
        let (mut c, _, waiting) = booting(1, true);
        let (mut peer, tty) = serial2::SerialPort::pair().unwrap();
        peer.set_read_timeout(Duration::from_millis(100)).unwrap();
        c.bench
            .replace_channel(Box::new(crate::UsbSerial::from_port(tty)));
        let _watch = BootWatch::reboot(&mut c, waiting);
        // A slave close appears as EOF or EIO on the master, depending on OS.
        match peer.read(&mut [0]) {
            Ok(0) => {}
            Err(e) if e.raw_os_error() == Some(5) => {}
            other => panic!("PTY did not hang up before the first scheduled probe: {other:?}"),
        }
    }
}
