//! F24 身份支路和 3.3 V IO 实卡 TCA9539PWR @0x74。禁止按地址扫描和未知卡探测。
//! P1 寄存器=0 表示释放。只有 P0 读回可作为外部引脚的测量。
use ch32_hal::{
    Peri,
    gpio::{Input, Level, Output, Pull, Speed},
    i2c::{self, I2c},
    mode::Blocking,
    peripherals::*,
    spi::{self, Spi},
    time::Hertz,
};
use g1_device::{
    identity::IoCard,
    io::{self, CardBus, Sequencer},
};
use g1_wire::Status;

pub struct Pins<'d> {
    pub bus: Peri<'d, I2C1>,
    pub scl: Peri<'d, PB6>,
    pub sda: Peri<'d, PB7>,
    pub spi: Peri<'d, SPI3>,
    pub sck: Peri<'d, PC10>,
    pub mosi: Peri<'d, PC12>,
    pub latch: Peri<'d, PD2>,
    pub irq: Peri<'d, PB14>,
}
type LightPins<'d> = (
    Peri<'d, SPI3>,
    Peri<'d, PC10>,
    Peri<'d, PC12>,
    Peri<'d, PD2>,
);
pub struct Slot<'d> {
    i2c: I2c<'d, I2C1, Blocking>,
    pins: Option<LightPins<'d>>,
    lights: Option<(Spi<'d, SPI3, Blocking>, Output<'d>)>,
    irq: Input<'d>,
    pub id: Option<IoCard>,
    mask: Option<u8>,
    guide: Option<u64>,
}
impl<'d> Slot<'d> {
    pub fn new(p: Pins<'d>) -> Self {
        let mut cfg = i2c::Config::default();
        cfg.timeout = embassy_time::Duration::from_millis(12);
        let mut i2c = I2c::new_blocking::<0>(p.bus, p.scl, p.sda, Hertz(100_000), cfg);
        let mut raw = [0; 64];
        let id = i2c
            .blocking_write_read(0x50, &[0], &mut raw)
            .ok()
            .and_then(|()| IoCard::parse(&raw).ok());
        let pins = Some((p.spi, p.sck, p.mosi, p.latch));
        Self {
            i2c,
            pins,
            lights: None,
            irq: Input::new(p.irq, Pull::None),
            id,
            mask: None,
            guide: None,
        }
    }
    pub fn invalidate(&mut self) {
        self.guide = None;
        self.mask = None;
    }
    pub fn changed(&self) -> bool {
        self.irq.is_low()
    }
    /// 仅在确认电源预算、已知卡和外部联锁后定时调用。默认构建保持 F24 关断。
    pub fn step(
        &mut self,
        seq: &mut Sequencer,
        now: u64,
        leased: bool,
        healthy: bool,
    ) -> Result<g1_device::guard::Plan, Status> {
        if self.id.is_none() {
            return Err(Status::Unsupported);
        }
        let initializing = !seq.ready();
        let plan = seq.step(now, leased, healthy, self);
        if plan.is_err() {
            self.mask = None;
            self.guide = None;
        } else if initializing && seq.ready() {
            self.mask = Some(0);
            self.guide = Some(0);
        }
        plan
    }
    pub fn sample(&mut self) -> Result<(u8, u64), Status> {
        if self.mask.is_none() {
            return Err(Status::Inhibited);
        }
        Ok((
            self.read(io::ADDRESS, io::INPUT0)?,
            embassy_time::Instant::now().as_micros(),
        ))
    }
    pub fn apply(&mut self, sinks: u8, guide: u64) -> Result<(), Status> {
        if guide >> 60 != 0 || self.mask.is_none() {
            return Err(Status::Inhibited);
        }
        if self.mask != Some(sinks) {
            self.mask = None;
            io::write_checked(self, io::OUTPUT1, sinks)?;
            self.mask = Some(sinks);
        }
        if self.guide != Some(guide) {
            self.shift(guide.to_be_bytes())?;
            self.guide = Some(guide);
        }
        Ok(())
    }
}
impl CardBus for Slot<'_> {
    fn shift(&mut self, frame: [u8; 8]) -> Result<(), Status> {
        if frame[0] & 0xf0 != 0 {
            return Err(Status::Range);
        }
        if let Some((spi, sck, mosi, cs)) = self.pins.take() {
            let latch = Output::new(cs, Level::Low, Speed::Low);
            let mut cfg = spi::Config::default();
            cfg.frequency = Hertz(1_000_000);
            self.lights = Some((Spi::new_blocking_txonly::<1>(spi, sck, mosi, cfg), latch));
        }
        let (spi, cs) = self.lights.as_mut().ok_or(Status::Inhibited)?;
        cs.set_low();
        // 传输失败时保持低电平，不允许残缺帧上升沿锁存。
        spi.blocking_write(&frame).map_err(|_| Status::Fault)?;
        cs.set_high();
        Ok(())
    }
    fn read(&mut self, addr: u8, reg: u8) -> Result<u8, Status> {
        if addr != io::ADDRESS {
            return Err(Status::Unsupported);
        }
        let mut data = [0];
        self.i2c
            .blocking_write_read(addr, &[reg], &mut data)
            .map_err(|_| Status::Fault)?;
        Ok(data[0])
    }
    fn write(&mut self, addr: u8, reg: u8, value: u8) -> Result<(), Status> {
        if addr != io::ADDRESS
            || !matches!((reg, value), (io::OUTPUT1, _) | (4, 0) | (6, 255) | (7, 0))
        {
            return Err(Status::Unsupported);
        }
        self.i2c
            .blocking_write(addr, &[reg, value])
            .map_err(|_| Status::Fault)
    }
}
#[macro_export]
macro_rules! slot {
    ($p:ident) => {
        $crate::slot::Slot::new($crate::slot::Pins {
            bus: $p.I2C1,
            scl: $p.PB6,
            sda: $p.PB7,
            spi: $p.SPI3,
            sck: $p.PC10,
            mosi: $p.PC12,
            latch: $p.PD2,
            irq: $p.PB14,
        })
    };
}
