//! 四个独立 1 Mbaud 8N1 管理串口。PE8..15 对应 N/E/S/W。
//! 固定 HAL 的 pin trait 遗漏 USART8_RX / PE15，故统一由 HAL 配置 TX 和
//! AFIO 重映射 2，RX 使用对应 GPIO 输入和 PAC。数据手册第 34 页列出 PE15。
//! 中断内只读状态、数据寄存器和收集字节；溢出后清空残帧并重新同步。
use ch32_hal::{
    Peri,
    gpio::{Input, Pull},
    mode::Blocking,
    pac,
    peripherals::*,
    usart::{self, UartTx},
};
use core::cell::RefCell;
use critical_section::Mutex;
use g1_wire::{Decoder, Frame, MAX_WIRE, Status, link::Side};

const CAP: usize = 1024;
struct Ring {
    buffer: [u8; CAP],
    head: usize,
    len: usize,
    desync: bool,
}
impl Ring {
    const fn new() -> Self {
        Self {
            buffer: [0; CAP],
            head: 0,
            len: 0,
            desync: false,
        }
    }
    fn push(&mut self, byte: u8, err: bool) {
        if err || self.len == CAP {
            self.desync = true;
            self.len = 0;
            self.head = 0;
            return;
        }
        self.buffer[(self.head + self.len) % CAP] = byte;
        self.len += 1;
    }
    fn pop(&mut self) -> Option<Result<u8, Status>> {
        if self.desync {
            self.desync = false;
            return Some(Err(Status::Fault));
        }
        if self.len == 0 {
            return None;
        }
        let b = self.buffer[self.head];
        self.len -= 1;
        self.head = (self.head + 1) % CAP;
        Some(Ok(b))
    }
}
static RX: Mutex<RefCell<[Ring; 4]>> = Mutex::new(RefCell::new([const { Ring::new() }; 4]));
const UART: [pac::usart::Usart; 4] = [pac::USART5, pac::USART6, pac::USART7, pac::USART8];
fn receive(i: usize) {
    let sr = UART[i].statr().read();
    if sr.rxne() || sr.0 & 15 != 0 {
        let byte = UART[i].datar().read().dr() as u8;
        critical_section::with(|cs| RX.borrow(cs).borrow_mut()[i].push(byte, sr.0 & 15 != 0));
    }
}
macro_rules! isr {
    ($irq:ident,$i:expr) => {
        #[ch32_hal::interrupt]
        fn $irq() {
            receive($i);
        }
    };
}
isr!(USART5, 0);
isr!(USART6, 1);
isr!(USART7, 2);
isr!(USART8, 3);
pub struct Pins<'d> {
    pub n: (Peri<'d, USART5>, Peri<'d, PE8>, Peri<'d, PE9>),
    pub e: (Peri<'d, USART6>, Peri<'d, PE10>, Peri<'d, PE11>),
    pub s: (Peri<'d, USART7>, Peri<'d, PE12>, Peri<'d, PE13>),
    pub w: (Peri<'d, USART8>, Peri<'d, PE14>, Peri<'d, PE15>),
}
pub struct Ports<'d> {
    north: UartTx<'d, USART5, Blocking>,
    east: UartTx<'d, USART6, Blocking>,
    south: UartTx<'d, USART7, Blocking>,
    west: UartTx<'d, USART8, Blocking>,
    _rx: [Input<'d>; 4],
    decoders: [Decoder; 4],
    last_byte: [u64; 4],
    pub errors: [u32; 4],
}
impl<'d> Ports<'d> {
    pub fn new(p: Pins<'d>) -> Self {
        let mut cfg = usart::Config::default();
        cfg.baudrate = 1_000_000;
        let north = UartTx::new_blocking::<2>(p.n.0, p.n.1, cfg).unwrap();
        let east = UartTx::new_blocking::<2>(p.e.0, p.e.1, cfg).unwrap();
        let south = UartTx::new_blocking::<2>(p.s.0, p.s.1, cfg).unwrap();
        let west = UartTx::new_blocking::<2>(p.w.0, p.w.1, cfg).unwrap();
        let pins = [
            Input::new(p.n.2, Pull::None),
            Input::new(p.e.2, Pull::None),
            Input::new(p.s.2, Pull::None),
            Input::new(p.w.2, Pull::None),
        ];
        for (reg, irq) in UART.iter().zip([
            pac::Interrupt::USART5,
            pac::Interrupt::USART6,
            pac::Interrupt::USART7,
            pac::Interrupt::USART8,
        ]) {
            reg.ctlr1().modify(|w| {
                w.set_re(true);
                w.set_rxneie(true);
            });
            // SAFETY: RX handlers above own the RX data register after enable.
            unsafe {
                qingke::pfic::unpend_interrupt(irq as u8);
                qingke::pfic::enable_interrupt(irq as u8);
            }
        }
        Self {
            north,
            east,
            south,
            west,
            _rx: pins,
            decoders: core::array::from_fn(|_| Decoder::new()),
            last_byte: [0; 4],
            errors: [0; 4],
        }
    }
    pub fn send(&mut self, side: Side, f: &Frame) -> Result<(), Status> {
        let mut b = [0; MAX_WIRE];
        let len = f.encode(&mut b).map_err(|_| Status::BadFormat)?;
        match side {
            Side::North => self
                .north
                .blocking_write(&b[..len])
                .and_then(|()| self.north.blocking_flush()),
            Side::East => self
                .east
                .blocking_write(&b[..len])
                .and_then(|()| self.east.blocking_flush()),
            Side::South => self
                .south
                .blocking_write(&b[..len])
                .and_then(|()| self.south.blocking_flush()),
            Side::West => self
                .west
                .blocking_write(&b[..len])
                .and_then(|()| self.west.blocking_flush()),
        }
        .map_err(|_| Status::Fault)
    }
    /// 在 FPGA UART 门已经关闭时调用，不把维护前积压的字节当成新心跳。
    pub fn discard(&mut self) {
        critical_section::with(|cs| {
            for ring in &mut *RX.borrow(cs).borrow_mut() {
                ring.head = 0;
                ring.len = 0;
                ring.desync = false;
            }
        });
        for d in &mut self.decoders {
            d.reset();
        }
    }
    pub fn poll(&mut self, side: Side, now: u64) -> Option<Frame> {
        let i = side as usize;
        if now.saturating_sub(self.last_byte[i]) > 20 {
            let _ = self.decoders[i].timeout();
        }
        for _ in 0..MAX_WIRE {
            let next = critical_section::with(|cs| RX.borrow(cs).borrow_mut()[i].pop())?;
            self.last_byte[i] = now;
            let Ok(b) = next else {
                self.decoders[i].reset();
                self.errors[i] = self.errors[i].saturating_add(1);
                continue;
            };
            match self.decoders[i].push(b) {
                Ok(Some(frame)) => return Some(frame),
                Ok(None) => {}
                Err(_) => self.errors[i] = self.errors[i].saturating_add(1),
            }
        }
        None
    }
}
#[macro_export]
macro_rules! ports {
    ($p:ident) => {
        $crate::ports::Ports::new($crate::ports::Pins {
            n: ($p.USART5, $p.PE8, $p.PE9),
            e: ($p.USART6, $p.PE10, $p.PE11),
            s: ($p.USART7, $p.PE12, $p.PE13),
            w: ($p.USART8, $p.PE14, $p.PE15),
        })
    };
}
