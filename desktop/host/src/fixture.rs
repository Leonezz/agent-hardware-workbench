//! Explicitly gated, independently powered two-board fixture. The CDC line is
//! only a request. Neither its software state nor a valid descriptor proves that
//! the electrical interlocks allow power or that the pins are driving.
use crate::{Bench, Error, Result, RunSignal, Transport, ota::DevicePhase};
use g1_domain::{Address, CapabilityRev, Card, IdentitySource, Profile, Target, Uid};
use g1_wire::ota::BOARD_ID;
use serde::Serialize;
use std::time::{Duration, Instant};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct Fixture {
    root: Target,
    peer: Target,
    slot: Uid,
    before: CapabilityRev,
}
impl Fixture {
    pub fn root(self) -> Target {
        self.root
    }
    pub fn peer(self) -> Target {
        self.peer
    }
    pub fn slot(self) -> Uid {
        self.slot
    }
    fn qualified(p: &Profile) -> bool {
        p.bench_io
            && p.compatible()
            && p.ota
            && p.id_source == IdentitySource::Bid1
            && p.board_id == BOARD_ID
    }
    fn can_authorize(p: &Profile) -> bool {
        Self::qualified(p)
            && p.card == Card::Core
            && p.endpoint(1).is_some_and(|ep| {
                ep.commands
                    .iter()
                    .any(|c| c.id == 4 && c.name == "authorize_fixture" && c.required.is_empty())
            })
    }
    fn follows(self, p: &Profile) -> bool {
        Self::qualified(p)
            && p.matches(self.peer)
            && p.card == Card::Gpio
            && p.slot_uid == Some(self.slot)
            && p.card_uid == Some(self.slot)
            && p.slot_profile == Profile::IO8_PROFILE
            && p.caps_rev.get() > self.before.get()
    }
}

impl<T: Transport> Bench<T> {
    pub fn run_signal(&self) -> RunSignal {
        self.port.io.run_signal()
    }
    pub fn fixture_offer(&self) -> Option<Fixture> {
        if self.run_signal() != RunSignal::Withdrawn {
            return None;
        }
        self.standby_pair()
    }
    fn standby_pair(&self) -> Option<Fixture> {
        let graph = self.topology().ok()?;
        if graph.nodes().len() != 2 || graph.links().len() != 1 {
            return None;
        }
        let root = graph.node(Address::ROOT)?.target;
        let peer = graph.node(Address::try_from(2).ok()?)?.target;
        let a = self.profile(root).ok()?;
        let b = self.profile(peer).ok()?;
        if !Fixture::can_authorize(a)
            || !Fixture::qualified(b)
            || b.card != Card::Empty
            || b.card_uid.is_some()
            || b.slot_profile != Profile::IO8_PROFILE
        {
            return None;
        }
        Some(Fixture {
            root,
            peer,
            slot: b.slot_uid?,
            before: b.caps_rev,
        })
    }
    /// Blocking by design on the owner thread. Repeatedly service the STOP
    /// barrier while the hardware sequencer initializes the function card.
    pub fn enable_fixture(&mut self, offer: Fixture) -> Result<()> {
        if self.fixture_offer() != Some(offer) {
            return Err(Error::Fixture("需要同时验证双板身份、台架固件及 IO8 槽卡"));
        }
        // Refresh the low-DTR discovery before every explicit grant. A view
        // may have been left open longer than the firmware's preparation limit.
        let since = Instant::now();
        self.discover()?;
        if self.fixture_offer() != Some(offer) {
            return Err(Error::Stale);
        }
        for t in [offer.root, offer.peer] {
            self.healthy(t)?;
            if self.ota_status(t)?.phase != DevicePhase::Idle {
                return Err(Error::Inhibited);
            }
        }
        if since.elapsed() >= Duration::from_secs(5) {
            return Err(Error::Fixture("本次枚举超出授权窗口，请重新核对后申请"));
        }
        self.check_interrupted()?;
        if self.port.io.set_run(true).is_err() {
            let _ = self.port.io.set_run(false);
            return Err(Error::Fixture("DTR 请求失败，未开启控制"));
        }
        let result = self.verify_fixture(offer);
        if let Err(e) = result {
            self.port.topology = None;
            self.withdraw_fixture()?;
            return Err(e);
        }
        self.granted = Some(offer);
        Ok(())
    }
    fn check_interrupted(&self) -> Result<()> {
        if self.port.interrupted() || self.port.closing() {
            return Err(Error::Cancelled);
        }
        Ok(())
    }
    fn verify_fixture(&mut self, offer: Fixture) -> Result<()> {
        if self.run_signal() != RunSignal::Requested {
            return Err(Error::Fixture("DTR 请求状态异常"));
        }
        // A port open / DTR pulse alone must never enable the gateway.
        // Bind this non-retried CALL to the approved child identity and epoch.
        self.check_interrupted()?;
        let mut grant = [0u8; 22];
        grant[..2].copy_from_slice(&4u16.to_le_bytes());
        grant[2..6].copy_from_slice(&offer.peer.binding.get().to_le_bytes());
        grant[6..].copy_from_slice(&offer.peer.uid.bytes());
        let reply = self
            .port
            .request(Some(offer.root), 1, g1_wire::opcode::CALL, &grant)?;
        Self::command_ack(&reply)?;
        // Allow DTR qualification, power sequencing and the full HEALTH
        // interval. Slow bring-up may be observed again only while the exact
        // approved standby pair is still present. Never repeat CALL4.
        for delay_ms in [950, 125, 125, 125, 125] {
            let until = Instant::now() + Duration::from_millis(delay_ms);
            while let Some(left) = until.checked_duration_since(Instant::now()) {
                self.check_interrupted()?;
                std::thread::sleep(left.min(Duration::from_millis(15)));
            }
            let graph = self.discover_inner()?;
            if graph.nodes().len() != 2 || graph.links().len() != 1 {
                return Err(Error::Stale);
            }
            if self.standby_pair() == Some(offer) {
                self.healthy(offer.root)?;
                self.healthy(offer.peer)?;
                continue;
            }
            let a = self.profile(offer.root)?;
            let b = self.profile(offer.peer)?;
            if !Fixture::can_authorize(a) || !offer.follows(b) {
                return Err(Error::Fixture("未读回匹配的卡身份和新能力版本，已请求释放"));
            }
            self.healthy(offer.root)?;
            if !self.status(offer.peer)?.permits_control() {
                return Err(Error::Inhibited);
            }
            return Ok(());
        }
        Err(Error::Fixture("等待 IO8 就绪超时，已请求撤回 RUN"))
    }
    /// Normal exit. The bench firmware only acknowledges child STOP after
    /// dropping ARM and checking the gate feedback. IO8 endpoints disappear
    /// when its supply is removed, so subsequent pin GETs are not evidence.
    /// Always deassert DTR, including when the acknowledgement is missing.
    /// A successful target identifies an acknowledged STOP, not a voltage test.
    pub fn finish_fixture(&mut self) -> Result<Option<Target>> {
        if self.run_signal() != RunSignal::Requested {
            return Ok(None);
        }
        let result = (|| {
            if self.port.interrupted() {
                return Err(Error::Cancelled);
            }
            let peer = self.granted.ok_or(Error::Stale)?.peer;
            let reply = self
                .port
                .request(Some(peer), 0, g1_wire::opcode::STOP, &[])?;
            Self::command_ack(&reply)?;
            Ok(Some(peer))
        })();
        let line = self.withdraw_fixture();
        self.port.topology = None;
        line?;
        if self.run_signal() != RunSignal::Withdrawn {
            return Err(Error::Fixture("未能确认 DTR 撤回，请核对台架互锁状态"));
        }
        result.map_err(|_| Error::Fixture("已撤回 DTR，但子板未确认关断输出。请核对互锁状态"))
    }
    /// Emergency/fault path. Do not wait for an NB response first.
    pub fn withdraw_fixture(&mut self) -> Result<()> {
        self.granted = None;
        if self.run_signal() == RunSignal::Requested {
            self.port
                .io
                .set_run(false)
                .map_err(|_| Error::Fixture("未能撤销 DTR，请检查台架硬件停止状态"))?;
            if self.run_signal() != RunSignal::Withdrawn {
                return Err(Error::Fixture("未确认已撤销 DTR"));
            }
        }
        Ok(())
    }
}
