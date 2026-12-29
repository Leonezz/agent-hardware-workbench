//! G1 Studio, native macOS/GPUI hardware workbench.
#![forbid(unsafe_code)]
mod board;
#[cfg(feature = "snapshot")]
mod capture;
mod chrome;
mod design;
mod inspector;
mod plate;
mod source;

use anyhow::Result;
use clap::Parser;
use design::*;
use g1_domain::{
    Pin, Target,
    placement::{DevKitC, HeaderPin},
};
use g1_runtime::{Channel, Config, Package, Remote, Request, Snapshot, Updates};
use gpui::{prelude::*, *};
use std::{
    path::PathBuf,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    time::Duration,
};

#[derive(Parser)]
#[command(version, about = "G1 Studio · 原生模块工作台。默认运行离线模拟。")]
struct Options {
    /// 指定真实 USB 串口，不会回退到模拟器
    #[arg(long)]
    serial: Option<PathBuf>,
    #[arg(long, default_value_t = 1_000_000)]
    baud: u32,
    /// 发布公钥文件（32 字节二进制或 64 位十六进制）
    #[arg(long)]
    public_key: Option<PathBuf>,
    /// 在隐藏的原生窗口上做启动自检，仅模拟链路
    #[arg(long,conflicts_with_all=["serial","public_key"])]
    smoke: bool,
    #[arg(long, default_value_t = 1344.)]
    width: f32,
    #[arg(long, default_value_t = 846.)]
    height: f32,
    #[cfg(feature = "snapshot")]
    #[command(flatten)]
    capture: capture::Capture,
}

actions!(
    studio,
    [Quit, Refresh, StopAll, Operations, Connections, Firmware]
);

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Panel {
    Controls,
    Ports,
    Firmware,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum GuideView {
    Topology,
    Manual,
    Placement(DevKitC, Option<HeaderPin>),
}

#[derive(Clone)]
enum Intent {
    Send(Request),
    Select(Target),
    Stop,
    Inspect(Panel),
    Guides(GuideView),
    Filter,
    Pick(Target),
    Arm(Target, Pin),
    CancelArm,
    Source(source::Change),
}

struct Studio {
    view: Arc<Snapshot>,
    remote: Remote,
    panel: Panel,
    guides: GuideView,
    only_alerts: bool,
    armed: Option<(Target, Pin)>,
    prompt_error: Option<String>,
    source: Option<source::Choice>,
    scan_id: u64,
    focus: FocusHandle,
}

impl Studio {
    fn new(
        view: Arc<Snapshot>,
        remote: Remote,
        updates: Option<Updates>,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) -> Self {
        let focus = cx.focus_handle();
        window.focus(&focus, cx);
        if let Some(updates) = updates {
            cx.spawn(async move |this, cx| {
                while let Ok(view) = updates.recv().await {
                    if this
                        .update(cx, |this, cx| {
                            if this.view.selected != view.selected || !view.io_enabled() {
                                this.armed = None;
                            }
                            if this.view.selected != view.selected
                                || !view
                                    .selected_module()
                                    .is_some_and(|m| m.profile.card == g1_domain::Card::Gpio)
                            {
                                this.guides = GuideView::Topology;
                            }
                            this.view = view;
                            cx.notify();
                        })
                        .is_err()
                    {
                        break;
                    }
                }
            })
            .detach();
        }
        Self {
            view,
            remote,
            panel: Panel::Controls,
            guides: GuideView::Topology,
            only_alerts: false,
            armed: None,
            prompt_error: None,
            source: None,
            scan_id: 0,
            focus,
        }
    }
    fn send(&mut self, request: Request) {
        self.prompt_error = self
            .remote
            .submit_from(&self.view, request)
            .err()
            .map(str::to_owned);
    }
    fn act(&mut self, intent: Intent, _window: &mut Window, cx: &mut Context<Self>) {
        self.prompt_error = None;
        self.armed = None;
        match intent {
            Intent::Source(change) => self.change_source(change, cx),
            Intent::Send(request) => self.send(request),
            Intent::Select(t) => {
                self.source = None;
                self.guides = GuideView::Topology;
                self.send(Request::Select(t));
            }
            Intent::Stop => self.remote.stop_all(),
            Intent::Inspect(panel) => {
                self.source = None;
                self.panel = panel;
                if panel != Panel::Controls {
                    self.guides = GuideView::Topology;
                }
            }
            Intent::Guides(v) => {
                self.guides = v;
                self.panel = Panel::Controls;
            }
            Intent::Filter => self.only_alerts = !self.only_alerts,
            Intent::Arm(t, p) => self.armed = Some((t, p)),
            Intent::CancelArm => {}
            Intent::Pick(t) => {
                let origin = self.view.clone();
                let picker = cx.prompt_for_paths(PathPromptOptions {
                    files: true,
                    directories: false,
                    multiple: false,
                    prompt: Some("选择已签名的 G1UP 固件".into()),
                });
                cx.spawn(async move |this, cx| {
                    let result = picker.await;
                    let _ = this.update(cx, |this, cx| {
                        match result {
                            Ok(Ok(Some(files))) if this.view.selected == Some(t) => {
                                if let Some(path) = files.into_iter().next() {
                                    this.prompt_error = this
                                        .remote
                                        .submit_from(
                                            &origin,
                                            Request::Prepare(t, Package::File(path)),
                                        )
                                        .err()
                                        .map(str::to_owned);
                                }
                            }
                            Ok(Ok(None)) => {}
                            Ok(Ok(Some(_))) => {
                                this.prompt_error = Some("模块已切换，请重新选包".into())
                            }
                            Ok(Err(err)) => this.prompt_error = Some(err.to_string()),
                            Err(_) => this.prompt_error = Some("文件选择器已断开".into()),
                        }
                        cx.notify();
                    });
                })
                .detach();
            }
        }
        cx.notify();
    }
}
#[derive(Clone, Copy)]
struct Layout {
    w: f32,
    h: f32,
    rail: f32,
    right: f32,
    header: f32,
    footer: f32,
    log: f32,
}
impl Layout {
    fn new(view: Size<Pixels>) -> Self {
        let w = f32::from(view.width);
        let h = f32::from(view.height);
        let compact = w < 1180.;
        Self {
            w,
            h,
            rail: if compact { 190. } else { 222. },
            right: if compact { 316. } else { 352. },
            header: if h < 760. { 56. } else { 64. },
            footer: 30.,
            log: ((h - 635.) * 0.5 + 101.).clamp(142., 218.),
        }
    }
    fn content(self) -> f32 {
        self.h - self.header - self.footer
    }
    fn top(self) -> f32 {
        self.content() - self.log
    }
    fn center(self) -> f32 {
        self.w - self.rail - self.right
    }
}
impl Render for Studio {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let layout = Layout::new(window.viewport_size());
        col()
            .size_full()
            .overflow_hidden()
            .bg(rgb(INK))
            .text_color(rgb(TEXT))
            .text_size(px(13.))
            .font_family(".SystemUIFont")
            .track_focus(&self.focus)
            .on_action(
                cx.listener(|s, _: &Refresh, w, cx| s.act(Intent::Send(Request::Refresh), w, cx)),
            )
            .on_action(cx.listener(|s, _: &StopAll, w, cx| s.act(Intent::Stop, w, cx)))
            .on_action(cx.listener(|s, _: &Operations, w, cx| {
                s.act(Intent::Inspect(Panel::Controls), w, cx)
            }))
            .on_action(
                cx.listener(|s, _: &Connections, w, cx| {
                    s.act(Intent::Inspect(Panel::Ports), w, cx)
                }),
            )
            .on_action(
                cx.listener(|s, _: &Firmware, w, cx| {
                    s.act(Intent::Inspect(Panel::Firmware), w, cx)
                }),
            )
            .child(self.header(layout, cx))
            .child(
                div()
                    .flex()
                    .w_full()
                    .h(px(layout.content()))
                    .flex_none()
                    .child(
                        col()
                            .h_full()
                            .w(px(layout.w - layout.right))
                            .flex_none()
                            .child(
                                div()
                                    .flex()
                                    .w_full()
                                    .h(px(layout.top()))
                                    .flex_none()
                                    .child(self.rail(layout, cx))
                                    .child(self.board(layout, cx)),
                            )
                            .child(self.events(layout, cx)),
                    )
                    .child(self.inspector(layout, cx)),
            )
            .child(self.status(layout))
    }
}

fn main() -> Result<()> {
    let options = Options::parse();
    anyhow::ensure!(
        (1040.0..=4096.).contains(&options.width) && (680.0..=2304.).contains(&options.height),
        "窗口尺寸应在 1040×680 到 4096×2304 之间"
    );
    let size = size(px(options.width), px(options.height));
    #[cfg(feature = "snapshot")]
    if options.capture.snapshot.is_some() {
        return options.capture.run(size);
    }
    let config = Config {
        channel: match options.serial {
            Some(path) => Channel::Serial {
                path,
                baud: options.baud,
            },
            None => Channel::Simulation,
        },
        public_key: options.public_key,
    };
    let initial = Arc::new(Snapshot::opening(config.channel.clone()));
    let (remote, updates) = g1_runtime::start(config)?;
    let smoke = options.smoke;
    let result = Arc::new(AtomicBool::new(false));
    let passed = result.clone();
    gpui_platform::application().run(move |cx: &mut App| {
        cx.bind_keys([
            KeyBinding::new("cmd-q", Quit, None),
            KeyBinding::new("cmd-w", Quit, None),
            KeyBinding::new("cmd-r", Refresh, None),
            KeyBinding::new("cmd-.", StopAll, None),
            KeyBinding::new("cmd-1", Operations, None),
            KeyBinding::new("cmd-2", Connections, None),
            KeyBinding::new("cmd-3", Firmware, None),
        ]);
        cx.on_action(|_: &Quit, cx| cx.quit());
        let shutdown = remote.clone();
        cx.on_app_quit(move |_| shutdown.shutdown()).detach();
        if smoke && cx.text_system().all_font_names().is_empty() {
            eprintln!("未加载可渲染的系统字体");
            cx.quit();
            return;
        }
        cx.on_window_closed(|cx, _| {
            if cx.windows().is_empty() {
                cx.quit();
            }
        })
        .detach();
        let bounds = Bounds::centered(None, size, cx);
        let task = cx.open_window(
            WindowOptions {
                window_bounds: Some(WindowBounds::Windowed(bounds)),
                window_min_size: Some(gpui::size(px(1040.), px(680.))),
                titlebar: Some(TitlebarOptions {
                    title: Some("G1 Studio  ·  模块工作台".into()),
                    ..Default::default()
                }),
                show: !smoke,
                focus: !smoke,
                ..Default::default()
            },
            move |window, cx| cx.new(|cx| Studio::new(initial, remote, Some(updates), window, cx)),
        );
        cx.spawn(async move |cx| {
            let handle = match task.await {
                Ok(handle) => handle,
                Err(e) => {
                    eprintln!("原生窗口启动失败: {e}");
                    cx.update(|cx| cx.quit());
                    return;
                }
            };
            if !smoke {
                passed.store(true, Ordering::Release);
                cx.update(|cx| cx.activate(true));
                return;
            }
            for _ in 0..80 {
                cx.background_executor()
                    .timer(Duration::from_millis(100))
                    .await;
                if handle
                    .read_with(cx, |s, _| s.view.online() && s.view.modules.len() == 4)
                    .unwrap_or(false)
                {
                    println!(
                        "GPUI · hidden native window · 4 simulated modules · worker connected"
                    );
                    passed.store(true, Ordering::Release);
                    break;
                }
            }
            cx.update(|cx| cx.quit());
        })
        .detach();
    });
    anyhow::ensure!(result.load(Ordering::Acquire), "原生工作台未就绪");
    Ok(())
}
