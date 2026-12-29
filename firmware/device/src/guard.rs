//! SPI1 模式 0 的 iCE40 接口。先收上一条命令的状态，再计算下一条命令。
//! 复位后第一次交换只能发送全关；回读损坏或序号断裂就丢弃许可并重新同步。
use g1_wire::Status;

pub fn checksum(data: &[u8]) -> u8 {
    data.iter().fold(0u8, |a, b| {
        let mut c = a ^ b;
        for _ in 0..8 {
            c = if c & 0x80 == 0 { c << 1 } else { (c << 1) ^ 7 };
        }
        c
    })
}

#[derive(Copy, Clone, Debug, PartialEq, Eq, Default)]
pub struct Plan {
    pub f3v3: bool,
    pub release: bool,
    pub run: bool,
    pub permit: bool,
    pub clear: bool,
    pub main_out: u8,
    pub aux_out: u8,
    pub listen: u8,
    pub tree: u8,
    pub main_in: u8,
    pub tx: u8,
}
impl Plan {
    pub fn encode(self, seq: u8) -> Result<[u8; 8], Status> {
        let ports = self.main_out | self.aux_out | self.listen | self.tree | self.main_in | self.tx;
        if ports & 0xf0 != 0
            || self.main_in.count_ones() > 1
            || self.main_in & (self.main_out | self.aux_out) != 0
            || self.tree & !self.listen != 0
            || self.tx & !self.listen != 0
            || self.main_out & !(self.tree & self.aux_out) != 0
            || self.permit && !(self.run && self.release)
            || self.release && !self.f3v3
            || self.clear
                && self
                    != (Self {
                        clear: true,
                        ..Default::default()
                    })
        {
            return Err(Status::Inhibited);
        }
        let control = u8::from(self.f3v3)
            | (u8::from(self.release) << 2)
            | (u8::from(self.run) << 3)
            | (u8::from(self.permit) << 4)
            | (u8::from(self.clear) << 5);
        let mut frame = [
            0xa5,
            control,
            self.main_out | (self.aux_out << 4),
            self.listen | (self.tree << 4),
            self.main_in | (self.tx << 4),
            seq,
            !seq,
            0,
        ];
        frame[7] = checksum(&frame[..7]);
        Ok(frame)
    }
}
#[derive(Copy, Clone, Debug, PartialEq, Eq)]
pub struct Feedback {
    pub main_good: bool,
    pub fault: bool,
    pub stop_ok: bool,
    pub card_healthy: bool,
    pub permitted: bool,
    pub running: bool,
    pub root: bool,
    pub leased: bool,
    pub present: u8,
    pub parent: u8,
    pub aux_dry: u8,
    pub aux_fault: u8,
    pub main_dry: u8,
    pub main_out: u8,
    pub healthy: u8,
    pub run_in: u8,
}
impl Feedback {
    pub fn decode(data: [u8; 8], expected: u8) -> Result<Self, Status> {
        if data[0] != 0x5a || checksum(&data[..7]) != data[7] {
            return Err(Status::BadFormat);
        }
        if data[6] != expected {
            return Err(Status::Stale);
        }
        let s = data[1];
        let rx = Self {
            main_good: s & 1 != 0,
            fault: s & 2 != 0,
            stop_ok: s & 4 != 0,
            card_healthy: s & 8 != 0,
            permitted: s & 16 != 0,
            running: s & 32 != 0,
            root: s & 64 != 0,
            leased: s & 128 != 0,
            present: data[2] & 15,
            parent: data[2] >> 4,
            aux_dry: data[3] & 15,
            aux_fault: data[3] >> 4,
            main_dry: data[4] & 15,
            main_out: data[4] >> 4,
            healthy: data[5] & 15,
            run_in: data[5] >> 4,
        };
        if rx.parent.count_ones() > 1 || (rx.root && rx.parent != 0) || rx.parent & !rx.present != 0
        {
            return Err(Status::Fault);
        }
        Ok(rx)
    }
    pub fn safe(self, root: bool) -> bool {
        self.root == root
            && self.leased
            && self.stop_ok
            && !self.fault
            && self.main_good
            && self.aux_fault == 0
            && (root || self.parent.count_ones() == 1)
    }
    pub fn may_drive(self, root: bool) -> bool {
        self.safe(root)
            && self.card_healthy
            && self.running
            && self.permitted
            && (root || self.run_in & self.parent != 0)
    }
}

/// 只在应用冷启动、从未下发使能时使用。等待期间不接收业务请求，
/// PC8 和交换机复位保持低，SPI 只发送全关。第一次可信反馈后不能再忽略失联。
pub const STARTUP_MS: u64 = 2_000;
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum StartupState {
    Waiting,
    Ready(Feedback),
    Latched { stop_ok: bool, fault_n: bool },
}
pub struct Startup {
    root: bool,
    started: u64,
    synchronized: bool,
    state: StartupState,
}
impl Startup {
    pub fn new(root: bool, now: u64) -> Self {
        Self {
            root,
            started: now,
            synchronized: false,
            state: StartupState::Waiting,
        }
    }
    pub fn observe(
        &mut self,
        now: u64,
        stop_ok: bool,
        fault_n: bool,
        sample: Result<Feedback, Status>,
    ) -> StartupState {
        if self.state != StartupState::Waiting {
            return self.state;
        }
        let in_window = now
            .checked_sub(self.started)
            .is_some_and(|n| n < STARTUP_MS);
        let stop_ok = stop_ok && !sample.is_ok_and(|f| !f.stop_ok);
        let fault_n = fault_n && !sample.is_ok_and(|f| f.fault || f.aux_fault != 0);
        self.state = match sample {
            _ if !stop_ok || !fault_n || !in_window => StartupState::Latched { stop_ok, fault_n },
            Err(Status::BadFormat | Status::Stale) if !self.synchronized => StartupState::Waiting,
            Ok(f)
                if f.root == self.root
                    && f.leased
                    && !f.running
                    && !f.permitted
                    && f.main_out == 0 =>
            {
                self.synchronized = true;
                if f.safe(self.root) {
                    StartupState::Ready(f)
                } else {
                    // 此处分离了 STOP、锁存、租约和输出异常，仅剩 PD/MAIN 或父口未就绪。
                    StartupState::Waiting
                }
            }
            _ => StartupState::Latched { stop_ok, fault_n },
        };
        self.state
    }
}

#[derive(Default)]
pub struct Link {
    seq: u8,
    pending: Option<u8>,
    ready: bool,
}
impl Link {
    /// 启动探测必须保留所有原始故障位，不能把 STOP 混作通信未就绪。
    pub fn idle_feedback(
        &mut self,
        mut transfer: impl FnMut([u8; 8]) -> Result<[u8; 8], Status>,
    ) -> Result<Feedback, Status> {
        self.pending = None;
        self.ready = false;
        self.exchange(Plan::default(), &mut transfer)?;
        self.exchange(Plan::default(), transfer)?
            .ok_or(Status::Fault)
    }
    /// 本地长操作前后各发两帧全关。第一次允许旧回执已过期，第二次校验
    /// 前帧确已接受。中间 FPGA 租期可以自然结束，此过程从不发送清故障位。
    pub fn idle(
        &mut self,
        transfer: impl FnMut([u8; 8]) -> Result<[u8; 8], Status>,
    ) -> Result<Feedback, Status> {
        let status = self.idle_feedback(transfer)?;
        if !status.stop_ok
            || status.running
            || status.permitted
            || status.main_out != 0
            || status.aux_fault != 0
        {
            return Err(Status::Inhibited);
        }
        Ok(status)
    }

    /// 只允许由明确的清锁请求调用。调用者已撤 ARM、检查物理故障输入。
    /// FPGA 采用上一帧回读；清锁后的第一条空操作同时验证清锁回执。
    pub fn clear_disarmed(
        &mut self,
        mut transfer: impl FnMut([u8; 8]) -> Result<[u8; 8], Status>,
    ) -> Result<Feedback, Status> {
        let status = self.idle(&mut transfer)?;
        if !status.root || !status.main_good || !status.leased {
            return Err(Status::Inhibited);
        }
        self.exchange(
            Plan {
                clear: true,
                ..Plan::default()
            },
            &mut transfer,
        )?;
        self.exchange(Plan::default(), &mut transfer)?;
        let result = self
            .exchange(Plan::default(), transfer)?
            .ok_or(Status::Fault)?;
        if !result.safe(status.root) || result.permitted || result.running || result.main_out != 0 {
            return Err(Status::Fault);
        }
        Ok(result)
    }

    /// 安全启动需要连续两条空命令，才可能在下一次交易提出使能。
    pub fn exchange(
        &mut self,
        plan: Plan,
        transfer: impl FnOnce([u8; 8]) -> Result<[u8; 8], Status>,
    ) -> Result<Option<Feedback>, Status> {
        if !self.ready && plan != Plan::default() {
            return Err(Status::Inhibited);
        }
        self.seq = self.seq.wrapping_add(1);
        let request = plan.encode(self.seq)?;
        self.ready = false;
        let prior = self.pending.take();
        let frame = transfer(request)?;
        let Some(expected) = prior else {
            self.pending = Some(self.seq);
            return Ok(None);
        };
        let result = Feedback::decode(frame, expected)?;
        self.pending = Some(self.seq);
        self.ready = true;
        Ok(Some(result))
    }
}
