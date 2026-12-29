//! W25Q64JV 和板级互锁共用 SPI1。CS 先置高，只有传输期间拉低其一。
//! 更新器仅可访问两槽所在的 NOR 区、内部应用区及日志页。
use crate::now_ms;
use ch32_hal::{
    Peri,
    flash::{self, Flash},
    gpio::{Level, Output, Speed},
    mode::Blocking,
    peripherals::*,
    spi::{self, Spi},
    time::Hertz,
};
use g1_device::update::{APP_START, Error, JOURNAL, PAGE, Result, SECTOR, SLOT_STRIDE, Storage};
use g1_wire::ota::MAX_IMAGE;

const _: () = assert!(PAGE == flash::WRITE_SIZE);
const NOR_WINDOW: u32 = 2 * SLOT_STRIDE;
const NOR_HZ: u32 = 12_000_000;
// APB2=96MHz，选择 /256 得 375 kHz，不超过互锁接口的 500 kHz 上限。
const LOGIC_HZ: u32 = 375_000;
fn config(hz: u32) -> spi::Config {
    let mut cfg = spi::Config::default();
    cfg.frequency = Hertz(hz);
    cfg
}

pub struct Store<'d> {
    flash: Flash<'d, flash::Blocking>,
    spi: Spi<'d, SPI1, Blocking>,
    nor: Output<'d>,
    logic: Output<'d>,
    wdi: Output<'d>,
    last_edge: u64,
    boot: bool,
    identified: bool,
    promotion_role: Option<bool>,
}
pub struct BusPins<'d> {
    pub flash: Peri<'d, FLASH>,
    pub spi: Peri<'d, SPI1>,
    pub sck: Peri<'d, PB3>,
    pub mosi: Peri<'d, PB5>,
    pub miso: Peri<'d, PB4>,
    pub nor: Peri<'d, PA15>,
    pub logic: Peri<'d, PB9>,
    pub wdi: Peri<'d, PC6>,
}
impl<'d> Store<'d> {
    pub fn new(p: BusPins<'d>, boot: bool) -> Self {
        let nor = Output::new(p.nor, Level::High, Speed::High);
        let logic = Output::new(p.logic, Level::High, Speed::High);
        let wdi = Output::new(p.wdi, Level::Low, Speed::Low);
        let spi = Spi::new_blocking::<1>(p.spi, p.sck, p.mosi, p.miso, config(NOR_HZ));
        Self {
            flash: Flash::new_blocking(p.flash),
            spi,
            nor,
            logic,
            wdi,
            last_edge: now_ms(),
            boot,
            identified: false,
            promotion_role: None,
        }
    }
    pub fn feed(&mut self) {
        let now = now_ms();
        if now.saturating_sub(self.last_edge) >= 25 {
            self.wdi.toggle();
            self.last_edge = now;
        }
    }
    /// 只有完成全关预检后，才给这一次设备请求开放提交检查。
    pub fn maintenance<T>(&mut self, root: bool, action: impl FnOnce(&mut Self) -> T) -> T {
        self.promotion_role = Some(root);
        let result = action(self);
        self.promotion_role = None;
        result
    }
    pub fn logic(&mut self, mut frame: [u8; 8]) -> Result<[u8; 8]> {
        self.spi
            .set_config(&config(LOGIC_HZ))
            .map_err(|_| Error::Io)?;
        // 12 MHz 异步过采样。2 μs 的名义等待吸收 1 μs 时基的量化误差；
        // 建立/保持至少 500 ns，相邻交易的 CS 高电平至少 1 μs，待示波器验收。
        let gap = embassy_time::Duration::from_micros(2);
        self.logic.set_low();
        embassy_time::block_for(gap);
        let result = self.spi.blocking_transfer_in_place(&mut frame);
        embassy_time::block_for(gap);
        self.logic.set_high();
        embassy_time::block_for(gap);
        self.spi
            .set_config(&config(NOR_HZ))
            .map_err(|_| Error::Io)?;
        result.map_err(|_| Error::Io)?;
        Ok(frame)
    }
    fn transfer(&mut self, cmd: &[u8], data: &[u8], read: &mut [u8]) -> Result<()> {
        self.nor.set_low();
        let operation = (|| {
            self.spi.blocking_write(cmd)?;
            if !data.is_empty() {
                self.spi.blocking_write(data)?;
            }
            if !read.is_empty() {
                self.spi.blocking_read(read)?;
            }
            Ok::<_, spi::Error>(())
        })();
        self.nor.set_high();
        operation.map_err(|_| Error::Io)
    }
    fn status(&mut self) -> Result<u8> {
        let mut v = [0];
        self.transfer(&[0x05], &[], &mut v)?;
        Ok(v[0])
    }
    fn wait_ready(&mut self, deadline_ms: u64) -> Result<()> {
        let start = now_ms();
        while self.status()? & 1 != 0 {
            if now_ms().saturating_sub(start) >= deadline_ms {
                return Err(Error::Io);
            }
            // 有界 WIP 轮询，绝不在超时或外设阻塞路径上无限喂狗。
            self.feed();
        }
        Ok(())
    }
    pub fn identify(&mut self) -> Result<()> {
        self.identified = false;
        self.wait_ready(500)?;
        let mut id = [0; 3];
        self.transfer(&[0x9f], &[], &mut id)?;
        if id != [0xef, 0x40, 0x17] {
            return Err(Error::Io);
        }
        self.identified = true;
        Ok(())
    }
    fn check(&self, off: u32, n: usize) -> Result<()> {
        if self.identified
            && n > 0
            && off
                .checked_add(n as u32)
                .is_some_and(|end| end <= NOR_WINDOW)
        {
            Ok(())
        } else {
            Err(Error::Io)
        }
    }
    fn address(code: u8, off: u32) -> [u8; 4] {
        let [_, a, b, c] = off.to_be_bytes();
        [code, a, b, c]
    }
    fn write_enable(&mut self) -> Result<()> {
        self.wait_ready(500)?;
        self.transfer(&[6], &[], &mut [])?;
        if self.status()? & 3 != 2 {
            return Err(Error::Io);
        }
        Ok(())
    }
    fn written(&mut self, ms: u64) -> Result<()> {
        self.wait_ready(ms)?;
        if self.status()? & 2 != 0 {
            return Err(Error::Io);
        }
        Ok(())
    }
}

impl Storage for Store<'_> {
    fn check_promotion(&mut self) -> Result<()> {
        use ch32_hal::pac::{GPIOC, GPIOD};
        use g1_device::guard::Link;
        let root = self.promotion_role.ok_or(Error::Interlock)?;
        let pins_clear = || {
            let c = GPIOC.indr().read();
            !c.idr(8) && c.idr(9) && GPIOD.indr().read().idr(11)
        };
        if self.boot || !pins_clear() {
            return Err(Error::Interlock);
        }
        // 仅在 UART 和全部电源驱动已关闭的维护区间重同步。返回后运行时
        // 再次以两个 idle 建立自己的序号，禁止发送清锁或恢复旧使能。
        let s = Link::default()
            .idle(|tx| self.logic(tx).map_err(|_| g1_wire::Status::Fault))
            .map_err(|_| Error::Interlock)?;
        (s.safe(root) && pins_clear())
            .then_some(())
            .ok_or(Error::Interlock)
    }
    fn nor_read(&mut self, off: u32, buf: &mut [u8]) -> Result<()> {
        self.check(off, buf.len())?;
        self.wait_ready(500)?;
        self.transfer(&Self::address(3, off), &[], buf)
    }
    fn nor_erase_sector(&mut self, off: u32) -> Result<()> {
        self.check(off, SECTOR)?;
        if self.boot || !(off as usize).is_multiple_of(SECTOR) {
            return Err(Error::Io);
        }
        self.write_enable()?;
        self.transfer(&Self::address(0x20, off), &[], &mut [])?;
        self.written(500)
    }
    fn nor_write(&mut self, off: u32, data: &[u8]) -> Result<()> {
        self.check(off, data.len())?;
        if self.boot || (off as usize % PAGE) + data.len() > PAGE {
            return Err(Error::Io);
        }
        self.write_enable()?;
        self.transfer(&Self::address(2, off), data, &mut [])?;
        self.written(10)
    }
    fn internal_read(&mut self, off: u32, buf: &mut [u8]) -> Result<()> {
        if off
            .checked_add(buf.len() as u32)
            .is_none_or(|e| e > 256 * 1024)
        {
            return Err(Error::Io);
        }
        self.flash.blocking_read(off, buf).map_err(|_| Error::Io)
    }
    fn replace_page(&mut self, off: u32, data: &[u8; PAGE]) -> Result<()> {
        let app = APP_START..APP_START + MAX_IMAGE as u32;
        if !(off as usize).is_multiple_of(PAGE)
            || !(JOURNAL.contains(&off) || self.boot && app.contains(&off))
        {
            return Err(Error::Io);
        }
        self.flash
            .blocking_erase(off, off + PAGE as u32)
            .map_err(|_| Error::Io)?;
        self.flash.blocking_write(off, data).map_err(|_| Error::Io)
    }
    fn progressed(&mut self) {
        self.feed();
    }
}

#[macro_export]
macro_rules! store {
    ($p:ident,$boot:expr) => {
        $crate::Store::new(
            $crate::flash::BusPins {
                flash: $p.FLASH,
                spi: $p.SPI1,
                sck: $p.PB3,
                mosi: $p.PB5,
                miso: $p.PB4,
                nor: $p.PA15,
                logic: $p.PB9,
                wdi: $p.PC6,
            },
            $boot,
        )
    };
}
