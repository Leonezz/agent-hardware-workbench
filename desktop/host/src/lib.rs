//! Host application service. The transport never depends on GPUI.
#![forbid(unsafe_code)]

mod client;
mod fixture;
mod io;
pub mod ota;
pub mod release;
pub use client::{Applied, Bench, FaultClear};
pub use fixture::Fixture;
pub use io::{Counters, Event, RunSignal, Transport};

pub type Result<T> = std::result::Result<T, Error>;

#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error("通信中断，写入结果未知，请勿盲重试。{0}")]
    Io(#[from] std::io::Error),
    #[error("无法读取文件。{0}")]
    File(std::io::Error),
    #[error("设备响应超时，操作结果未知，请重新读回")]
    Timeout,
    #[error("会话、拓扑或设备实例已失效，请重新枚举")]
    Stale,
    #[error("请求序号已用尽，请更新会话")]
    SequenceExhausted,
    #[error("已请求全部停止，取消尚未发送的操作")]
    Cancelled,
    #[error("设备拒绝请求，状态 {0:?}")]
    Rejected(g1_wire::Status),
    #[error("设备未声明此能力")]
    Unsupported,
    #[error("设备状态或故障位不满足操作条件")]
    Inhibited,
    #[error("台架许可不可用。{0}")]
    Fixture(&'static str),
    #[error("维护操作未确认。{0}")]
    Maintenance(&'static str),
    #[error("帧编码错误。{0}")]
    Wire(#[from] g1_wire::WireError),
    #[error("设备描述 JSON 不合法。{0}")]
    Json(#[from] serde_json::Error),
    #[error(transparent)]
    Topology(#[from] g1_domain::TopologyError),
    #[error("无效响应。{0}")]
    Malformed(&'static str),
    #[error("升级被拒绝。{0}")]
    Update(&'static str),
}
