//! Single-writer application runtime for interactive clients. Blocking I/O and
//! verification stay on its worker thread. Command loss is explicit. View updates
//! are coalesced to the latest complete snapshot, not a backlog of partial diffs.
#![forbid(unsafe_code)]
mod actor;
mod update;
mod view;

use g1_domain::{Action, Pin, Target};
pub use g1_links::Channel;
use std::{
    io,
    path::PathBuf,
    sync::{
        Arc,
        atomic::{AtomicBool, AtomicU64, Ordering},
        mpsc::{self, SyncSender, TrySendError},
    },
};
pub use view::*;

#[derive(Debug, Clone)]
pub struct Config {
    pub channel: Channel,
    pub public_key: Option<PathBuf>,
}
impl Default for Config {
    fn default() -> Self {
        Self {
            channel: Channel::Simulation,
            public_key: None,
        }
    }
}

#[derive(Debug, Clone)]
pub enum Package {
    File(PathBuf),
    Demo,
}

#[derive(Debug, Clone)]
pub enum Request {
    Refresh,
    Switch(Config),
    EnableFixture(g1_host::Fixture),
    Select(Target),
    Read(Target),
    Invoke(Target, Action),
    /// Set open drain (initially released) then explicitly sink once.
    PullLow(Target, Pin),
    ToggleGuide(Target, u8),
    Prepare(Target, Package),
    Transfer(Target),
    Pause(Target),
    Abort(Target),
    Boot(Target),
    Confirm(Target),
    Rollback(Target),
    Dismiss(Target),
}

#[derive(Default)]
struct Stop {
    epoch: AtomicU64,
    pending: Arc<AtomicBool>,
    closing: Arc<AtomicBool>,
}
struct Envelope {
    epoch: u64,
    request: Option<Request>,
}

#[derive(Clone)]
pub struct Remote {
    sink: SyncSender<Envelope>,
    stop: Arc<Stop>,
    closed: async_channel::Receiver<()>,
}
impl Remote {
    fn send(&self, epoch: u64, request: Option<Request>) -> Result<(), &'static str> {
        self.sink
            .try_send(Envelope { request, epoch })
            .map_err(|e| match e {
                TrySendError::Full(_) => "命令队列已满，操作没有排入",
                TrySendError::Disconnected(_) => "工作线程已断开",
            })
    }
    pub fn submit(&self, request: Request) -> Result<(), &'static str> {
        self.submit_at(self.stop.epoch.load(Ordering::Acquire), request)
    }
    /// UI intents stay bound to the channel that produced the displayed targets.
    /// A simulated and physical gateway may use identical short addresses.
    pub fn submit_from(&self, view: &Snapshot, request: Request) -> Result<(), &'static str> {
        self.submit_at(view.request_epoch, request)
    }
    fn submit_at(&self, epoch: u64, request: Request) -> Result<(), &'static str> {
        if self.stop.closing.load(Ordering::Acquire) {
            return Err("工作台正在关闭");
        }
        if self.stop.pending.load(Ordering::Acquire) {
            return Err("正在处理全部停止");
        }
        if epoch != self.stop.epoch.load(Ordering::Acquire) {
            return Err("前一会话的操作已失效");
        }
        self.send(epoch, Some(request))
    }
    /// Priority barrier. Even a full queue cannot postpone this to its tail.
    /// Never wait on the UI thread, including if USB or flash is slow.
    pub fn stop_all(&self) {
        self.stop.pending.store(true, Ordering::Release);
        self.stop.epoch.fetch_add(1, Ordering::AcqRel);
        let _ = self.send(self.stop.epoch.load(Ordering::Acquire), None);
    }
    /// Withdraw physical RUN before leaving the native event loop. Wakes a
    /// sleeping worker and bypasses queued commands, even with a full queue.
    pub fn shutdown(&self) -> impl Future<Output = ()> + use<> {
        self.stop.closing.store(true, Ordering::Release);
        self.stop.epoch.fetch_add(1, Ordering::AcqRel);
        let _ = self.send(self.stop.epoch.load(Ordering::Acquire), None);
        let closed = self.closed.clone();
        async move {
            let _ = closed.recv().await;
        }
    }
}
pub type Updates = async_channel::Receiver<Arc<Snapshot>>;

/// Directory/registry lookup only. A port opens exclusively after selection.
pub fn available_ports() -> io::Result<Vec<PathBuf>> {
    g1_links::UsbSerial::ports()
}

pub fn start(config: Config) -> io::Result<(Remote, Updates)> {
    let (sink, rx) = mpsc::sync_channel(24);
    let (tx, updates) = async_channel::bounded(1);
    let (finished, closed) = async_channel::bounded(1);
    let stop = Arc::new(Stop::default());
    let remote = Remote {
        sink,
        stop: stop.clone(),
        closed,
    };
    std::thread::Builder::new()
        .name("g1-link".into())
        .spawn(move || {
            actor::run(config, rx, tx, stop);
            drop(finished);
        })?;
    Ok((remote, updates))
}
