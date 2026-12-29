use g1_host::{RunSignal, Transport};
use serial2::SerialPort;
use std::{
    io,
    path::{Path, PathBuf},
    time::{Duration, Instant},
};

pub struct UsbSerial(SerialPort, RunSignal);

impl UsbSerial {
    /// An exact device path is mandatory. No auto-opening ports by VID or order.
    pub fn open(path: impl AsRef<Path>, baud: u32) -> io::Result<Self> {
        if baud == 0 {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "波特率不能为零",
            ));
        }
        SerialPort::open(path, baud).map(Self::from_port)
    }
    pub fn from_port(port: SerialPort) -> Self {
        // OS defaults vary. Request deassertion before the first NB byte.
        let state = if port.set_dtr(false).is_ok() {
            RunSignal::Withdrawn
        } else {
            RunSignal::Unavailable
        };
        Self(port, state)
    }
    pub fn ports() -> io::Result<Vec<PathBuf>> {
        let mut names = SerialPort::available_ports()?;
        names.sort();
        names.dedup();
        Ok(names)
    }
}

impl Transport for UsbSerial {
    fn run_signal(&self) -> RunSignal {
        self.1
    }
    fn set_run(&mut self, requested: bool) -> io::Result<()> {
        if requested && self.1 != RunSignal::Withdrawn {
            return Err(io::ErrorKind::Unsupported.into());
        }
        if let Err(e) = self.0.set_dtr(requested) {
            self.1 = RunSignal::Unavailable;
            let _ = self.0.set_dtr(false);
            return Err(e);
        }
        self.1 = if requested {
            RunSignal::Requested
        } else {
            RunSignal::Withdrawn
        };
        Ok(())
    }
    fn send(&mut self, mut bytes: &[u8], timeout: Duration) -> io::Result<()> {
        let start = Instant::now();
        while !bytes.is_empty() {
            let left = timeout
                .checked_sub(start.elapsed())
                .ok_or(io::ErrorKind::TimedOut)?;
            self.0
                .set_write_timeout(left.max(Duration::from_millis(1)))?;
            match self.0.write(bytes) {
                Ok(0) => return Err(io::ErrorKind::WriteZero.into()),
                Ok(n) => bytes = &bytes[n..],
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(e) => return Err(e),
            }
        }
        Ok(())
    }
    fn receive(&mut self, bytes: &mut [u8], timeout: Duration) -> io::Result<usize> {
        self.0
            .set_read_timeout(timeout.max(Duration::from_millis(1)))?;
        self.0.read(bytes)
    }
}
impl Drop for UsbSerial {
    fn drop(&mut self) {
        let _ = self.0.set_dtr(false);
    }
}
