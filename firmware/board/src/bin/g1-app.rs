//! USB FS CDC ACM 上承载 NB v1。仅根板且 HOST_VBUS_OK 有效时上拉。
//! CDC 断开后撤回本地许可，清掉残帧；试运行限时不依赖主机在线。
#![no_std]
#![no_main]
use ch32_hal::{
    bind_interrupts,
    gpio::{Input, Level, Output, Pull, Speed},
    otg_fs, peripherals, rng,
    usb::EndpointDataBuffer512,
};
use embassy_executor::Spawner;
use embassy_futures::select::{Either, select};
use embassy_time::{Duration, Timer, with_timeout};
use embassy_usb::{
    Builder,
    class::cdc_acm::device::{CdcAcmClass, Config as CdcConfig, State},
    driver::Driver,
};
use g1_ch32v307::{
    self as board, ISSUER, Store, now_ms,
    system::{Monitor, SystemBus},
};
use g1_device::{
    bench::{Conditions, OutputChange, output_change},
    guard::{Feedback, Link, Plan, Startup, StartupState},
    io::Sequencer,
    node::{Identity, Node, OtaWork},
    pair::{OTA_RELAY_MS, Pair},
    update::{Trust, Updater},
};
use g1_wire::{Decoder, Frame, Kind, MAX_WIRE, Status, link::Side, opcode};

bind_interrupts!(struct Irq {
    OTG_FS => otg_fs::InterruptHandler<peripherals::OTG_FS>;
    RNG => rng::InterruptHandler<peripherals::RNG>;
});

fn nonce(r: &mut rng::Rng<'_, peripherals::RNG>) -> u32 {
    let start = now_ms();
    loop {
        match r.try_next_u32() {
            Ok(Some(n)) if n != 0 && n != u32::MAX => return n,
            Err(_) => board::reset(),
            _ if now_ms() - start >= 100 => board::reset(),
            _ => {}
        }
    }
}
fn serial(uid: [u8; 16]) -> [u8; 32] {
    const HEX: &[u8] = b"0123456789abcdef";
    let mut out = [0; 32];
    for (pair, b) in out.as_chunks_mut::<2>().0.iter_mut().zip(uid) {
        *pair = [HEX[usize::from(b >> 4)], HEX[usize::from(b & 15)]];
    }
    out
}

struct Runtime<'d> {
    store: Store<'d>,
    node: Node,
    gate: board::Inhibit<'d>,
    root: bool,
    stop_ok: Input<'d>,
    fault_n: Input<'d>,
    host_vbus: Input<'d>,
    led: Output<'d>,
    sys: SystemBus<'d>,
    monitor: Monitor,
    logic: Link,
    feedback: Option<Feedback>,
    next_guard: u64,
    ports: board::ports::Ports<'d>,
    pair: Pair,
    relay: Option<Frame>,
    host_online: bool,
    dtr_high: bool,
    slot: board::slot::Slot<'d>,
    sequence: Sequencer,
    card_plan: Plan,
    last_plan: Plan,
    blocked: bool,
}
impl Runtime<'_> {
    async fn cold_start(&mut self) {
        self.gate.arm.set_low();
        let mut startup = Startup::new(self.root, now_ms());
        loop {
            let stop_ok = self.stop_ok.is_high();
            let fault_n = self.fault_n.is_high();
            let sample = if stop_ok && fault_n {
                self.logic
                    .idle_feedback(|tx| self.store.logic(tx).map_err(|_| Status::Fault))
            } else {
                Err(Status::Fault)
            };
            self.store.feed();
            match startup.observe(
                now_ms(),
                stop_ok && self.stop_ok.is_high(),
                fault_n && self.fault_n.is_high(),
                sample,
            ) {
                StartupState::Waiting => Timer::after_millis(10).await,
                StartupState::Ready(s) => {
                    self.feedback = Some(s);
                    self.node.observe_interlocks(true, true, true);
                    return;
                }
                StartupState::Latched { stop_ok, fault_n } => {
                    self.node.observe_interlocks(stop_ok, fault_n, false);
                    return;
                }
            }
        }
    }
    fn observe_dtr(&mut self, high: bool) {
        self.dtr_high = high;
        let online = self.node.sample_dtr(now_ms(), high);
        if self.host_online != online {
            self.next_guard = 0;
        }
        self.host_online = online;
    }
    fn detach(&mut self) {
        self.dtr_high = false;
        self.node.detach_usb();
        self.host_online = false;
        self.gate.arm.set_low();
        self.next_guard = 0;
    }
    fn conditions(&self, now: u64) -> Option<Conditions> {
        let feedback = self.feedback?;
        Some(Conditions {
            root: self.root,
            live: self.pair.side().filter(|_| self.pair.live(now)),
            host: self.host_online && self.host_vbus.is_high(),
            pins_ok: self.stop_ok.is_high() && self.fault_n.is_high(),
            feedback,
        })
    }
    fn release_if_needed(&mut self, was_armed: bool, healthy: bool, stop: bool) {
        match output_change(was_armed, &self.node, healthy, stop) {
            OutputChange::Shutdown => self.inhibit_card(),
            OutputChange::Release => {
                self.gate.arm.set_low();
                self.next_guard = 0;
            }
            OutputChange::Keep => (),
        }
    }
    fn inhibit_card(&mut self) {
        self.gate.arm.set_low();
        self.node.disable_io();
        self.slot.invalidate();
        self.card_plan = self.sequence.revoke();
        self.blocked = !self.root;
        self.next_guard = 0;
    }
    fn transfer(&mut self, plan: Plan) -> Result<(), Status> {
        // 即使上层计划出错，也不允许从这里发出任何 MAIN/AUX 方向操作。
        if plan.main_in | plan.main_out | plan.aux_out != 0 {
            return Err(Status::Inhibited);
        }
        if !plan.permit {
            self.gate.arm.set_low();
        }
        let prior = self.last_plan;
        let rx = self
            .logic
            .exchange(plan, |tx| self.store.logic(tx).map_err(|_| Status::Fault))?;
        self.last_plan = plan;
        if let Some(s) = rx {
            self.feedback = Some(s);
            if s.main_out != 0 || s.permitted && !prior.permit {
                return Err(Status::Fault);
            }
            self.node.observe_interlocks(
                self.stop_ok.is_high() && s.stop_ok,
                self.fault_n.is_high() && !s.fault,
                s.safe(self.root),
            );
            if !self.node.normal() && plan.permit {
                return Err(Status::Fault);
            }
        } else {
            self.next_guard = 0;
        }
        Ok(())
    }
    fn guard(&mut self, now: u64, step: bool) -> Result<(), Status> {
        let Some(c) = self.conditions(now) else {
            return self.transfer(Plan::default());
        };
        if !cfg!(feature = "fixture-links") {
            return self.transfer(Plan::default());
        }
        let verified = cfg!(feature = "bench-io")
            && !self.root
            && c.eligible(&self.node)
            && self.slot.id.is_some();
        if !verified && self.card_plan.f3v3 {
            self.inhibit_card();
        }
        if self.blocked && !self.last_plan.f3v3 && c.observed_off() && step {
            self.sequence.reset(true)?;
            self.blocked = false;
        }
        if verified && !self.blocked && step {
            if !self.card_plan.f3v3 {
                self.card_plan = self.sequence.start(now)?;
            } else {
                self.card_plan = self.slot.step(
                    &mut self.sequence,
                    now,
                    c.feedback.leased,
                    c.feedback.card_healthy,
                )?;
                if self.sequence.ready() && self.node.card() == g1_device::node::Card::Empty {
                    self.node
                        .enable_io(self.slot.id.ok_or(Status::Unsupported)?)?;
                }
            }
        }
        let plan = c.plan(
            &self.node,
            cfg!(feature = "bench-io") && !self.blocked,
            self.card_plan,
            self.sequence.ready(),
        );
        if self.sequence.ready() {
            if !plan.release {
                return Err(Status::Fault);
            }
            // 先配置输出锁存并回读，再提出硬许可。失去许可时先硬释放。
            if !plan.permit {
                self.gate.arm.set_low();
            }
            self.slot.apply(
                if plan.permit {
                    self.node.sink_mask()
                } else {
                    0
                },
                self.node.guide(),
            )?;
            self.node.sample_gpio(Some(self.slot.sample()?));
        }
        if plan.permit {
            if !self.sequence.ready()
                || !self.stop_ok.is_high()
                || !self.fault_n.is_high()
                || !self.pair.live(now_ms())
            {
                return Err(Status::Inhibited);
            }
            self.gate.arm.set_high();
        }
        self.transfer(plan)?;
        if plan.permit {
            // SPI 同时返回上一条命令的结果，额外轮询一帧核对本次许可。
            self.transfer(plan)?;
            if !self.feedback.is_some_and(|s| s.may_drive(false)) {
                return Err(Status::Inhibited);
            }
        }
        Ok(())
    }
    fn fault(&mut self) {
        self.inhibit_card();
        self.feedback = None;
        self.last_plan = Plan::default();
        self.node
            .observe_interlocks(self.stop_ok.is_high(), self.fault_n.is_high(), false);
        let _ = self.transfer(Plan::default());
    }
    /// FPGA 有驱动时 300 ms 到期会锁存故障。长操作前关闭包括管理 TX 在内
    /// 的所有请求。操作后只用 idle 重新取样，禁止以清锁命令掩盖真实故障。
    fn quiet(&mut self) -> Result<(), Status> {
        self.gate.arm.set_low();
        let s = self
            .logic
            .idle(|tx| self.store.logic(tx).map_err(|_| Status::Fault))?;
        self.last_plan = Plan::default();
        self.feedback = Some(s);
        self.next_guard = 0;
        if !s.safe(self.root) || !self.stop_ok.is_high() || !self.fault_n.is_high() {
            return Err(Status::Fault);
        }
        Ok(())
    }
    fn restart(&mut self) -> ! {
        self.detach();
        let _ = self.quiet();
        board::reset()
    }
    fn maintain(&mut self, req: &Frame) -> Result<Option<Frame>, Status> {
        if self.dtr_high
            || self.host_online
            || self.gate.arm.is_set_high()
            || self.card_plan.f3v3
            || self.node.permitted()
            || self.last_plan.run
            || self.last_plan.permit
            || self.node.fault_bits() != 0
        {
            return Ok(self.node.reject_control(req, Status::Inhibited));
        }
        self.detach();
        let paired = self.pair.active();
        if paired {
            let side = self.pair.side().ok_or(Status::NoRoute)?;
            let notice = self.pair.maintenance_notice(&mut self.node, now_ms())?;
            // send 包含 TX complete，不能截掉 KEEPALIVE 的最后一个字节。
            self.ports.send(side, &notice)?;
        }
        self.quiet()?;
        self.store.feed();
        let answer = self
            .store
            .maintenance(self.root, |store| self.node.exchange(store, req, now_ms()));
        self.store.feed();
        self.quiet()?;
        self.ports.discard();
        if paired {
            self.pair.after_maintenance(now_ms())?;
            // 没有更新鲜的 HELLO 时只恢复管理 RX/TX，不能启用树或 RUN。
            self.guard(now_ms(), false)?;
            if self.last_plan.run
                || self.last_plan.f3v3
                || self.last_plan.tree != 0
                || self.last_plan.tx != self.pair.side().ok_or(Status::NoRoute)?.bit()
            {
                return Err(Status::Inhibited);
            }
            self.transfer(self.last_plan)?;
            // 新 HELLO 表示硬件已退出静默。必须先发完它才能返回业务应答，
            // 否则主机刚收到 ACK 就切换升级对象时，两端可能同时关闭 UART。
            let side = self.pair.side().ok_or(Status::NoRoute)?;
            let hello = self
                .pair
                .tick(&mut self.node, Some(side), now_ms())?
                .ok_or(Status::Fault)?;
            self.ports.send(side, &hello)?;
        }
        Ok(answer)
    }
    fn local(&mut self, req: &Frame) -> Option<Frame> {
        // 读 PC9/PD11 不依赖 FPGA 上一次刷新，停止与故障不等到下一轮租约。
        let stop_ok = self.stop_ok.is_high();
        let fault_n = self.fault_n.is_high();
        if !stop_ok || !fault_n {
            self.gate.arm.set_low();
            self.node.observe_interlocks(stop_ok, fault_n, false);
        }
        let work = self.node.ota_work(req);
        if self.pair.peer_busy()
            && (matches!(work, Some(OtaWork::Maintenance | OtaWork::StartTrial))
                || work == Some(OtaWork::Retreat) && req.header.opcode == opcode::OTA_REBOOT
                || self.node.can_clear_latch(req))
        {
            return self.node.reject_control(req, Status::Busy);
        }
        match work {
            Some(OtaWork::Maintenance) => {
                return match self.maintain(req) {
                    Ok(reply) => reply,
                    Err(_) => {
                        self.fault();
                        self.node.hardware_error(req)
                    }
                };
            }
            Some(OtaWork::StartTrial)
                if self.dtr_high
                    || self.host_online
                    || self.gate.arm.is_set_high()
                    || self.last_plan.run
                    || self.card_plan.f3v3
                    || !self.feedback.is_some_and(|f| f.safe(self.root)) =>
            {
                return self.node.reject_control(req, Status::Inhibited);
            }
            Some(OtaWork::Retreat | OtaWork::StartTrial) => {
                // ABORT 至多改写一页内部日志；REBOOT 仅置复位请求。
                // 先硬撤 ARM，再处理，不依赖 FPGA 已恢复，也不遮蔽故障。
                self.detach();
                if self.card_plan.f3v3 {
                    self.inhibit_card();
                }
                self.store.feed();
                let answer = self.node.exchange(&mut self.store, req, now_ms());
                self.store.feed();
                return answer;
            }
            None => {}
        }
        if self.node.can_clear_latch(req) {
            if !self.root
                || self.host_online
                || self.dtr_high
                || self.last_plan.run
                || self.gate.arm.is_set_high()
                || self.stop_ok.is_low()
                || self.fault_n.is_low()
            {
                return self.node.reject_control(req, Status::Inhibited);
            }
            self.detach();
            match self
                .logic
                .clear_disarmed(|tx| self.store.logic(tx).map_err(|_| Status::Fault))
            {
                Ok(s) if s.root => {
                    self.last_plan = Plan::default();
                    self.feedback = Some(s);
                    self.node.observe_interlocks(
                        self.stop_ok.is_high(),
                        self.fault_n.is_high(),
                        s.safe(true),
                    );
                }
                _ => self.fault(),
            }
        }
        if self.feedback.is_none() {
            self.node
                .observe_interlocks(self.stop_ok.is_high(), self.fault_n.is_high(), false);
        }
        let was_armed = self.gate.arm.is_set_high();
        if self.sequence.ready()
            && req.header.opcode == opcode::GET
            && (256..=263).contains(&req.header.endpoint)
        {
            if let Ok(value) = self.slot.sample() {
                self.node.sample_gpio(Some(value));
            } else {
                self.fault();
            }
        }
        let response = self.node.exchange(&mut self.store, req, now_ms())?;
        let stop = req.header.opcode == opcode::STOP && response.body().starts_with(&[0, 0]);
        if self.root && stop {
            self.detach();
        }
        if !self.root && (self.card_plan.f3v3 || stop) {
            self.release_if_needed(was_armed, self.pair.live(now_ms()), stop);
            // STOP 的首帧只写入撤销命令。第二帧才回读本次撤销结果；
            // 上位机收到成功应答后即可安全撤回父板 RUN。
            if self.guard(now_ms(), false).is_err()
                || stop
                    && (self.transfer(self.last_plan).is_err()
                        || !self.feedback.is_some_and(|f| {
                            f.safe(false) && !f.running && !f.permitted && f.main_out == 0
                        }))
            {
                self.fault();
                return self.node.hardware_error(req);
            }
        }
        Some(response)
    }
    fn edges(&mut self, now: u64) -> Result<(), Status> {
        if !cfg!(feature = "fixture-links") {
            return Ok(());
        }
        let selected = self.conditions(now).and_then(Conditions::physical_side);
        if let Some(hello) = self.pair.tick(&mut self.node, selected, now)?
            && let Some(side) = selected
        {
            self.ports.send(side, &hello)?;
        }
        for side in Side::ALL {
            let Some(f) = self.ports.poll(side, now) else {
                continue;
            };
            if selected != Some(side) {
                continue;
            }
            match f.header.kind {
                Kind::Link | Kind::Mgmt => match self.pair.receive(&mut self.node, side, now, &f) {
                    Ok(Some(reply)) => self.ports.send(side, &reply)?,
                    Ok(None)
                        if f.header.kind == Kind::Link
                            && f.header.opcode == g1_wire::link::KEEPALIVE =>
                    {
                        self.gate.arm.set_low();
                        self.host_online = false;
                        if self.card_plan.f3v3 {
                            self.inhibit_card();
                        }
                        self.next_guard = 0;
                    }
                    Err(_) => {
                        self.gate.arm.set_low();
                        self.node.stop();
                        self.next_guard = 0;
                    }
                    _ => {}
                },
                Kind::Request if !self.root && self.pair.active() => {
                    if let Some(reply) = self.local(&f) {
                        self.ports.send(side, &reply)?;
                        if self.node.reset_requested() {
                            self.restart();
                        }
                    }
                }
                Kind::Response if self.root && self.pair.active() => {
                    if let Some(dir) = self.node.directory()
                        && dir.upstream(side, &f).is_ok()
                    {
                        self.relay = Some(f);
                    }
                }
                _ => {}
            }
        }
        Ok(())
    }
    fn service(&mut self) {
        let now = now_ms();
        self.node.tick(now);
        let stop_ok = self.stop_ok.is_high();
        let fault_n = self.fault_n.is_high();
        let safe = stop_ok && fault_n;
        if !safe {
            self.gate.arm.set_low();
            self.node.observe_interlocks(stop_ok, fault_n, false);
        }
        if self.gate.arm.is_set_high() {
            self.release_if_needed(true, safe && self.pair.live(now), false);
        }
        if now >= self.next_guard {
            self.next_guard = now + 50;
            if self.guard(now, true).is_err() {
                self.fault();
            }
        }
        if self.edges(now).is_err() {
            self.fault();
        }
        self.led.set_level(Level::from(
            self.node.identifying() || self.node.fault_bits() != 0 && now % 1000 < 100,
        ));
        self.monitor
            .service(&mut self.sys, &mut self.node, self.root);
        self.store.feed();
        if self.node.reset_requested() {
            self.restart();
        }
    }
    async fn handle(&mut self, req: &Frame, dtr: impl Fn() -> bool) -> Option<Frame> {
        if req.header.dst == 1 {
            self.observe_dtr(dtr());
            return self.local(req);
        }
        if !cfg!(feature = "fixture-links") || !self.root || !self.pair.active() {
            return None;
        }
        // 上一次转发可能已在 8 s 超时，对端 9 s 维护期尚未结束。
        // 等实际 HELLO，不向仍在静默的 UART 投递；退出等待后重新核对绑定。
        if req.header.endpoint == 0
            && matches!(req.header.opcode, opcode::OTA_BEGIN..=opcode::OTA_ABORT)
            && self.pair.peer_busy()
        {
            let end = now_ms().saturating_add(1200);
            while self.host_vbus.is_high() && self.pair.peer_busy() && now_ms() < end {
                self.observe_dtr(dtr());
                self.service();
                Timer::after_millis(1).await;
            }
            if self.pair.peer_busy() || !self.pair.active() || self.host_vbus.is_low() {
                return None;
            }
        }
        let side = self.node.directory()?.downstream(req).ok()?;
        let maintenance = req.header.endpoint == 0 && opcode::long_ota(req.header.opcode);
        if maintenance && (dtr() || self.host_online || self.last_plan.run) {
            return None;
        }
        self.relay = None;
        self.ports.send(side, req).ok()?;
        if req.header.kind != Kind::Request {
            return None;
        }
        if !matches!(
            req.header.opcode,
            opcode::GET | opcode::DESCRIBE | opcode::OTA_STATUS | opcode::OTA_MANIFEST
        ) {
            self.node.note_forward(req.header.dst, req.header.seq);
        }
        let end = now_ms().saturating_add(if maintenance { OTA_RELAY_MS } else { 1100 });
        while self.host_vbus.is_high() && self.pair.active() && now_ms() < end {
            self.observe_dtr(dtr());
            self.service();
            if let Some(f) = self.relay.take()
                && f.header.seq == req.header.seq
                && f.header.src == req.header.dst
                && f.header.opcode == req.header.opcode
                && f.header.endpoint == req.header.endpoint
            {
                return Some(f);
            }
            Timer::after_millis(1).await;
        }
        None
    }
    async fn serve<'d, D: Driver<'d>>(&mut self, cdc: &mut CdcAcmClass<'d, D>) {
        let mut buf = [0; 64];
        let mut bytes = [0; MAX_WIRE];
        let mut decoder = Decoder::new();
        let mut last_rx = now_ms();
        let mut connected = false;
        while self.host_vbus.is_high() {
            self.observe_dtr(connected && cdc.dtr());
            self.service();
            if !connected {
                if with_timeout(Duration::from_millis(5), cdc.wait_connection())
                    .await
                    .is_err()
                {
                    continue;
                }
                decoder.reset();
                connected = true;
            }
            if now_ms().saturating_sub(last_rx) > 100 {
                let _ = decoder.timeout();
            }
            let n = match with_timeout(Duration::from_millis(5), cdc.read_packet(&mut buf)).await {
                Err(_) => continue,
                Ok(Err(_)) => {
                    self.detach();
                    connected = false;
                    continue;
                }
                Ok(Ok(n)) => n,
            };
            last_rx = now_ms();
            for &b in &buf[..n] {
                let Ok(Some(req)) = decoder.push(b) else {
                    continue;
                };
                let Some(response) = self.handle(&req, || cdc.dtr()).await else {
                    continue;
                };
                let Ok(len) = response.encode(&mut bytes) else {
                    continue;
                };
                let sent = with_timeout(Duration::from_millis(80), async {
                    for chunk in bytes[..len].chunks(64) {
                        cdc.write_packet(chunk).await?;
                    }
                    if len.is_multiple_of(64) {
                        cdc.write_packet(&[]).await?;
                    }
                    Ok::<_, embassy_usb::driver::EndpointError>(())
                })
                .await;
                if matches!(sent, Ok(Ok(())))
                    && req.header.opcode == opcode::DISCOVER
                    && response.header.flags == g1_wire::LAST
                    && response.body().starts_with(&[0, 0])
                {
                    self.node.discover_usb(now_ms(), cdc.dtr());
                }
                if self.node.reset_requested() {
                    self.detach();
                    Timer::after_millis(20).await;
                    self.restart();
                }
                if !matches!(sent, Ok(Ok(()))) {
                    self.detach();
                    connected = false;
                    break;
                }
            }
        }
        self.detach();
    }
}

#[embassy_executor::main(entry = "qingke_rt::entry")]
async fn main(_spawner: Spawner) -> ! {
    let p = board::init();
    let gate = board::Inhibit::new(p.PC8, p.PD12);
    let root = Input::new(p.PD10, Pull::None).is_low();
    let mut store = board::store!(p, false);
    let mut bus = SystemBus::new(p.PD8, p.PD9);
    let Some(base) = bus.identity() else {
        board::reset();
    };
    if root {
        let _ = bus.led(0);
    }
    let mut random = rng::Rng::new(p.RNG, Irq);
    let mut fresh = || nonce(&mut random);
    // 0xfffd 仅作本地未绑定值。非根绝不在此阶段作为 USB 根发布。
    let id = Identity::new(
        if root { 1 } else { 0xfffd },
        fresh(),
        fresh(),
        1,
        base.uid(),
    )
    .unwrap();
    let verified = store
        .identify()
        .and_then(|()| Updater::load(&mut store, Trust::new(ISSUER)?));
    let Ok(updater) = verified else {
        board::reset();
    };
    // 清单版本与应用自身的构建号要一致。代际不符的试运行立即复位回退。
    if updater.progress().running != env!("G1_BUILD_NUMBER").parse::<u32>().unwrap() {
        board::reset();
    }
    let mut node = Node::base(id, updater.progress().running, Some(updater), now_ms())
        .with_base_id(base)
        .unwrap();
    let slot = board::slot!(p);
    node.set_board_options(
        cfg!(feature = "bench-io"),
        if root { None } else { slot.id },
    );
    let mut runtime = Runtime {
        store,
        node,
        root,
        gate,
        stop_ok: Input::new(p.PC9, Pull::None),
        fault_n: Input::new(p.PD11, Pull::None),
        host_vbus: Input::new(p.PD13, Pull::None),
        led: Output::new(p.PC7, Level::Low, Speed::Low),
        sys: bus,
        monitor: Monitor::default(),
        logic: Link::default(),
        feedback: None,
        next_guard: 0,
        ports: board::ports!(p),
        pair: Pair::new((u64::from(fresh()) << 32) | u64::from(fresh())),
        relay: None,
        host_online: false,
        dtr_high: false,
        slot,
        sequence: Sequencer::default(),
        card_plan: Plan::default(),
        last_plan: Plan::default(),
        blocked: false,
    };
    runtime.cold_start().await;
    runtime.service();
    runtime.service();
    while !root || runtime.host_vbus.is_low() {
        runtime.service();
        Timer::after_millis(5).await;
    }
    let mut ep: [EndpointDataBuffer512; 4] =
        core::array::from_fn(|_| EndpointDataBuffer512::default());
    let driver = otg_fs::Driver::new(p.OTG_FS, p.PA12, p.PA11, &mut ep);
    let serial = serial(base.uid());
    let mut cfg = embassy_usb::Config::new(
        env!("G1_USB_VID").parse().unwrap(),
        env!("G1_USB_PID").parse().unwrap(),
    );
    cfg.manufacturer = Some("G1");
    cfg.product = Some("G1 Core NB v1");
    cfg.serial_number = Some(core::str::from_utf8(&serial).unwrap());
    cfg.self_powered = true;
    cfg.max_power = 0;
    cfg.max_packet_size_0 = 64;
    let mut config = [0; 256];
    let mut bos = [0; 128];
    let mut msos = [0; 64];
    let mut ctrl = [0; 64];
    let mut state = State::new();
    let mut builder = Builder::new(driver, cfg, &mut config, &mut bos, &mut msos, &mut ctrl);
    let mut cdc = CdcAcmClass::new(&mut builder, &mut state, CdcConfig::new());
    let mut usb = builder.build();
    loop {
        match select(usb.run(), runtime.serve(&mut cdc)).await {
            Either::First(never) => match never {},
            Either::Second(()) => {}
        }
        usb.disable().await;
        while runtime.host_vbus.is_low() {
            runtime.service();
            Timer::after_millis(5).await;
        }
    }
}
