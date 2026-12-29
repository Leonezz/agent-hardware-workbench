//! G1 Rev A, CH32V307VCT6 (256 KiB flash / 64 KiB RAM)。
//! 有效输出只能由独立互锁和受控板卡驱动同时放行。复位、存储失败、
//! 识别失败和没有可执行镜像时，不拉高 PC8。
#![no_std]
pub mod flash;
pub mod ports;
pub mod slot;
pub mod system;
use ch32_hal as hal;
pub use flash::Store;
pub const ISSUER: [u8; 32] = *include_bytes!(concat!(env!("OUT_DIR"), "/issuer.bin"));

pub fn init() -> hal::Peripherals {
    let mut cfg = hal::Config {
        rcc: hal::rcc::Config::SYSCLK_FREQ_96MHZ_HSE,
        ..Default::default()
    };
    // 8 MHz 接 OSC_IN/OSC_OUT，PLL x12；USB FS 使用 48 MHz 预分频。
    cfg.rcc.hspll = None;
    // 应用由加载器直接跳入，SYSCLK 可能已经是 PLL。让 D8C HAL 在改 PLL
    // 前切回 HSI 并等待停稳；Pllx 默认值保持 PLL2/PLL3 关闭。
    cfg.rcc.pllx = Some(Default::default());
    hal::init(cfg)
}

pub fn now_ms() -> u64 {
    embassy_time::Instant::now().as_millis()
}

/// 永久保留 PC8/PD12 所有权，防止 HAL Drop 将安全输出切回输入。
pub struct Inhibit<'d> {
    pub arm: hal::gpio::Output<'d>,
    pub switch_reset: hal::gpio::Output<'d>,
}
impl<'d> Inhibit<'d> {
    pub fn new(
        arm: hal::Peri<'d, hal::peripherals::PC8>,
        reset: hal::Peri<'d, hal::peripherals::PD12>,
    ) -> Self {
        use hal::gpio::{Level, Output, Speed};
        Self {
            arm: Output::new(arm, Level::Low, Speed::Low),
            switch_reset: Output::new(reset, Level::Low, Speed::Low),
        }
    }
}

/// 软件只用于主动复位；出错时以独立看门狗作为后备。调用前已撤回 ARM。
pub fn reset() -> ! {
    // SAFETY: PFIC_CFGR 的 KEY3 与 SYSRESET 位，仅用于 CH32V307。
    unsafe {
        core::ptr::write_volatile(0xe000_e048 as *mut u32, 0xbeef_0080);
    }
    loop {
        core::hint::spin_loop();
    }
}

#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! {
    // PC8 输出清零寄存器 GPIOC_BCR。即使发生异常也不再续喂外部看门狗。
    // SAFETY: exclusively owned board GPIO port. BCR is an atomic reset-only register.
    unsafe {
        core::ptr::write_volatile(0x4001_1014 as *mut u32, 1 << 8);
    }
    reset()
}
