//! 板内 PD8/PD9 软件 I²C。仅访问已分配地址。总线拉死、身份不符、
//! 配置读回错误或无效采样都返回 None，调用者撤回对应读数和许可。
use crate::now_ms;
use ch32_hal::{
    Peri,
    gpio::{Level, OutputOpenDrain, Speed},
    peripherals::{PD8, PD9},
};
use embassy_time::{Duration, block_for};
use g1_device::{
    identity::BaseId,
    node::{PowerReading, RailReading},
};

pub struct SystemBus<'d> {
    scl: OutputOpenDrain<'d>,
    sda: OutputOpenDrain<'d>,
    led: Option<u8>,
    monitors: u16,
}
fn half() {
    block_for(Duration::from_micros(5));
}
impl<'d> SystemBus<'d> {
    pub fn new(scl: Peri<'d, PD8>, sda: Peri<'d, PD9>) -> Self {
        Self {
            scl: OutputOpenDrain::new(scl, Level::High, Speed::Low),
            sda: OutputOpenDrain::new(sda, Level::High, Speed::Low),
            led: None,
            monitors: 0,
        }
    }
    fn high(&mut self) -> Option<()> {
        self.scl.set_high();
        let start = embassy_time::Instant::now();
        while self.scl.is_low() {
            if start.elapsed() > Duration::from_micros(500) {
                return None;
            }
        }
        half();
        Some(())
    }
    fn start(&mut self) -> Option<()> {
        self.sda.set_high();
        half();
        self.high()?;
        if self.sda.is_low() {
            return None;
        }
        self.sda.set_low();
        half();
        self.scl.set_low();
        Some(())
    }
    fn bit(&mut self, release: bool) -> Option<bool> {
        self.sda.set_level(Level::from(release));
        half();
        self.high()?;
        let value = self.sda.is_high();
        self.scl.set_low();
        Some(value)
    }
    fn put(&mut self, b: u8) -> Option<()> {
        for i in (0..8).rev() {
            self.bit(b & (1 << i) != 0)?;
        }
        (!self.bit(true)?).then_some(())
    }
    fn transfer(&mut self, addr: u8, cmd: &[u8], out: &mut [u8]) -> Option<()> {
        let result = (|| {
            self.start()?;
            self.put(addr << 1)?;
            for &v in cmd {
                self.put(v)?;
            }
            if !out.is_empty() {
                self.start()?;
                self.put((addr << 1) | 1)?;
                let n = out.len();
                for (i, b) in out.iter_mut().enumerate() {
                    let mut v = 0;
                    for _ in 0..8 {
                        v = (v << 1) | u8::from(self.bit(true)?);
                    }
                    *b = v;
                    self.bit(i + 1 == n)?;
                }
            }
            Some(())
        })();
        // 所有失败路径也尝试产生 STOP，并最终释放两条开漏线。
        self.scl.set_low();
        self.sda.set_low();
        half();
        let released = self.high();
        self.sda.set_high();
        half();
        released.and(result)
    }
    pub fn identity(&mut self) -> Option<BaseId> {
        let mut raw = [0; 32];
        let record = self.transfer(0x54, &[0, 0], &mut raw).map(|_| &raw);
        BaseId::read(record, ch32_hal::signature::unique_id()).ok()
    }
    pub fn led(&mut self, on: u8) -> Option<()> {
        if self.led == Some(on) {
            return Some(());
        }
        if self.led.is_none() {
            self.transfer(0x41, &[1, 15], &mut [])?;
            self.transfer(0x41, &[3, 0], &mut [])?;
        }
        self.led = None;
        self.transfer(0x41, &[1, (!on) & 15], &mut [])?;
        self.led = Some(on);
        Some(())
    }
    fn read_reg(&mut self, addr: u8, reg: u8) -> Option<u16> {
        let mut data = [0; 2];
        self.transfer(addr, &[reg], &mut data)?;
        Some(u16::from_be_bytes(data))
    }
    fn monitor(&mut self, addr: u8, cal: u16) -> Option<RailReading> {
        let bit = 1u16 << (addr - 0x40);
        if self.monitors & bit == 0 {
            if self.read_reg(addr, 0xfe)? != 0x5449 || self.read_reg(addr, 0xff)? & 0xfff0 != 0x2260
            {
                return None;
            }
            let [a, b] = cal.to_be_bytes();
            self.transfer(addr, &[5, a, b], &mut [])?;
            if self.read_reg(addr, 5)? != cal {
                return None;
            }
            self.monitors |= bit;
            // 等待完整的新转换，不把配置前的默认电流当成实测。
            return None;
        }
        if self.read_reg(addr, 5)? != cal {
            self.monitors &= !bit;
            return None;
        }
        // OVF=1 时电流寄存器不可信；台上没有写过非连续模式。
        if self.read_reg(addr, 6)? & 4 != 0 {
            return None;
        }
        let mv = (u32::from(self.read_reg(addr, 2)?) * 5 + 2) / 4;
        let microamps = i32::from(self.read_reg(addr, 4)? as i16) * 100;
        Some(RailReading {
            mv: mv.try_into().ok()?,
            microamps,
            tick_us: embassy_time::Instant::now().as_micros(),
        })
    }
    pub fn root_power(&mut self) -> Option<PowerReading> {
        let p = self.monitor(0x40, 5120)?;
        // 根输入逆流不能折算成正常的正读数。
        if p.microamps < 0 {
            return None;
        }
        Some(PowerReading {
            input_mv: p.mv,
            current_ma: ((p.microamps + 500) / 1000) as u16,
            tick_us: p.tick_us,
        })
    }
    pub fn port(&mut self, i: usize) -> Option<RailReading> {
        if i >= 8 {
            return None;
        }
        self.monitor(0x42 + i as u8, 2560)
    }
}

#[derive(Default)]
pub struct Monitor {
    next: u64,
    slot: usize,
}
impl Monitor {
    /// 每次只读取一片，避免一个断开的器件拖垮整轮看门狗和管理链。
    pub fn service(
        &mut self,
        bus: &mut SystemBus<'_>,
        node: &mut g1_device::node::Node,
        root: bool,
    ) {
        let now = now_ms();
        if now < self.next {
            return;
        }
        self.next = now + 12;
        if self.slot == 8 {
            if root {
                node.observe_power(bus.root_power());
            }
        } else {
            node.observe_rail(self.slot, bus.port(self.slot));
        }
        self.slot = (self.slot + 1) % 9;
    }
}
