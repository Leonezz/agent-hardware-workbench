#![no_std]
#![no_main]
use ch32_hal::{
    gpio::{Level, Output, Speed},
    usart,
};
use g1_ch32v307::{self as board, ISSUER};
use g1_device::update::{self, Trust};

#[qingke_rt::entry]
fn main() -> ! {
    let p = board::init();
    let _inhibit = board::Inhibit::new(p.PC8, p.PD12);
    let mut led = Output::new(p.PC7, Level::Low, Speed::Low);
    let mut store = board::store!(p, true);
    let mut diag =
        usart::Uart::new_blocking::<0>(p.USART1, p.PA10, p.PA9, usart::Config::default()).ok();
    let verified = store
        .identify()
        .and_then(|()| update::boot(&mut store, &Trust::new(ISSUER)?));
    if let Some(ref mut uart) = diag {
        let msg: &[u8] = match verified {
            Ok(update::Boot::Trial(_)) => b"G1 TRIAL\r\n",
            Ok(update::Boot::Confirmed(_)) => b"G1 BOOT\r\n",
            Ok(update::Boot::Reverted(_)) => b"G1 REVERT\r\n",
            Err(_) => b"G1 INHIBIT: inspect SPI / journal / signing key\r\n",
        };
        let _ = uart.blocking_write(msg);
        let _ = uart.blocking_flush();
    }
    if verified.is_err() {
        // 没有可信镜像就只提供诊断；由受控工装恢复原签名包及记录。
        loop {
            store.feed();
            led.set_level(Level::from(board::now_ms() % 1000 < 100));
        }
    }
    // SAFETY: only reachable after signed image + exact installed bytes verify.
    // Startup initializes its own stack, gp, vector table and memory sections.
    // Disarm the loader's SysTick IRQ before vector RAM changes owners.
    unsafe {
        core::arch::asm!("csrci mstatus, 8");
        qingke::pfic::disable_interrupt(12);
        qingke::pfic::unpend_interrupt(12);
        core::arch::asm!("fence.i", "jr {addr}", addr = in(reg) update::APP_START, options(noreturn));
    }
}
