use crate::Channel;
use g1_domain::{Address, Profile, Target, Telemetry, Topology};
use g1_host::{Counters, Fixture, RunSignal, ota::UpdateStatus};
use std::{
    collections::{BTreeMap, VecDeque},
    sync::Arc,
};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Tone {
    Normal,
    Good,
    Caution,
    Error,
}
#[derive(Debug, Clone)]
pub struct Record {
    pub elapsed_ms: u64,
    pub tone: Tone,
    pub source: Option<Address>,
    pub kind: &'static str,
    pub message: String,
}
#[derive(Debug, Clone)]
pub struct Module {
    pub target: Target,
    pub profile: Arc<Profile>,
    pub values: Telemetry,
    pub sampled_ms: u64,
    pub device_update: Option<UpdateStatus>,
}
impl Module {
    pub fn has_fault(&self) -> bool {
        self.values.faults.is_some_and(|v| v.value != 0)
            || self
                .values
                .state
                .is_some_and(|v| matches!(v.value, g1_domain::BoardState::Fault))
    }
    pub fn label(&self) -> String {
        format!(
            "{} {:02}",
            self.profile.fitted_card().code(),
            self.target.addr.get()
        )
    }
    pub fn title(&self) -> &'static str {
        if self.profile.fitted_card() != self.profile.card {
            "I/O 待启用"
        } else {
            self.profile.card.label()
        }
    }
}
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Phase {
    Verified,
    Writing,
    Paused,
    Ready,
    Rebooting,
    Trial,
    Confirmed,
    Aborted,
    RolledBack,
    Failed,
}
impl Phase {
    pub fn label(self) -> &'static str {
        match self {
            Self::Verified => "已验证签名",
            Self::Writing => "正在传输",
            Self::Paused => "传输已暂停",
            Self::Ready => "设备校验通过",
            Self::Rebooting => "等待启动回读",
            Self::Trial => "试运行 · 待确认",
            Self::Confirmed => "已确认升级",
            Self::RolledBack => "已回滚",
            Self::Aborted => "已中止",
            Self::Failed => "操作未完成",
        }
    }
    pub fn terminal(self) -> bool {
        matches!(
            self,
            Self::Confirmed | Self::RolledBack | Self::Aborted | Self::Failed
        )
    }
}
#[derive(Debug, Clone)]
pub struct Update {
    pub target: Target,
    pub phase: Phase,
    pub filename: String,
    pub sha256: String,
    pub version: u32,
    pub prior: u32,
    pub bytes: u32,
    pub acknowledged: u32,
    pub issue: Option<String>,
}
#[derive(Debug, Clone)]
pub enum LinkState {
    Opening,
    Online,
    Rebooting,
    Disconnected(String),
}
#[derive(Debug, Clone)]
pub struct Snapshot {
    pub channel: Channel,
    pub key_file: Option<std::path::PathBuf>,
    pub(crate) request_epoch: u64,
    pub state: LinkState,
    pub run_signal: RunSignal,
    pub fixture: Option<Fixture>,
    pub topology: Option<Arc<Topology>>,
    pub modules: BTreeMap<Address, Module>,
    pub selected: Option<Target>,
    pub elapsed_ms: u64,
    pub traffic: Counters,
    pub logs: VecDeque<Record>,
    pub update: Option<Update>,
    pub demo_enabled: bool,
    pub public_key: Option<String>,
}
impl Snapshot {
    pub fn opening(channel: Channel) -> Self {
        Self {
            channel,
            key_file: None,
            request_epoch: 0,
            state: LinkState::Opening,
            run_signal: RunSignal::Unavailable,
            fixture: None,
            topology: None,
            modules: BTreeMap::new(),
            selected: None,
            elapsed_ms: 0,
            traffic: Counters::default(),
            logs: VecDeque::new(),
            update: None,
            demo_enabled: false,
            public_key: None,
        }
    }
    pub fn selected_module(&self) -> Option<&Module> {
        self.modules
            .get(&self.selected?.addr)
            .filter(|m| Some(m.target) == self.selected)
    }
    pub fn online(&self) -> bool {
        matches!(self.state, LinkState::Online)
    }
    pub fn update_busy(&self) -> bool {
        self.update
            .as_ref()
            .is_some_and(|u| !u.phase.terminal() && u.phase != Phase::Verified)
    }
    pub fn control_enabled(&self) -> bool {
        self.online() && !self.update_busy() && self.run_signal != RunSignal::Unavailable
    }
    pub fn io_enabled(&self) -> bool {
        self.control_enabled() && self.run_signal.allows_io()
    }
    pub fn log(
        &mut self,
        tone: Tone,
        target: Option<Target>,
        kind: &'static str,
        message: impl Into<String>,
    ) {
        if self.logs.len() >= 160 {
            self.logs.pop_back();
        }
        self.logs.push_front(Record {
            elapsed_ms: self.elapsed_ms,
            tone,
            source: target.map(|t| t.addr),
            kind,
            message: message.into(),
        });
    }
}
