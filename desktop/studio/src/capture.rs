//! On-demand, off-screen rendering of the same GPUI view, text system, Metal
//! renderer and live simulated worker. Never captures other apps or the desktop.
use crate::{
    Config, GuideView, Intent, Layout, Panel, Studio,
    board::{GRID_HEADER, GuideLayout},
};
use anyhow::{Result, anyhow, ensure};
use clap::{Args, ValueEnum};
use g1_domain::placement::{DevKitC, HeaderPin, Rows, UsbEnd};
use g1_domain::{Action, Card, Guides, Mode, Pin};
use g1_runtime::{Package, Phase, Request, Snapshot, Updates};
use gpui::{prelude::*, *};
use std::{
    path::PathBuf,
    sync::Arc,
    time::{Duration, Instant},
};

#[derive(Args)]
pub struct Capture {
    /// 将当前模拟窗口用 GPUI 的无窗口渲染器导出 PNG
    #[arg(long,conflicts_with_all=["serial","smoke","public_key"])]
    pub snapshot: Option<PathBuf>,
    /// 截图前在真实回环中完成指定操作
    #[arg(long,value_enum,default_value_t=Scene::Topology,requires="snapshot")]
    scene: Scene,
    #[arg(long, default_value_t = 1., requires = "snapshot")]
    scale: f32,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, ValueEnum)]
enum Scene {
    Topology,
    Io,
    Guides,
    Placement,
    Overhang,
    Links,
    Transfer,
    Trial,
    Confirmed,
}
fn until(updates: &Updates, ready: impl Fn(&Snapshot) -> bool) -> Result<Arc<Snapshot>> {
    let start = Instant::now();
    let mut last = String::new();
    while start.elapsed() < Duration::from_secs(12) {
        if let Ok(view) = updates.try_recv() {
            if ready(&view) {
                return Ok(view);
            }
            last = format!(
                "{:?} · {:?} · {:?}",
                view.state,
                view.update,
                view.logs.front()
            );
        }
        std::thread::sleep(Duration::from_millis(4));
    }
    Err(anyhow!("未达到预期回环状态 {last}"))
}

type Handle = WindowHandle<Studio>;
fn draw(cx: &mut HeadlessAppContext, h: Handle) -> Result<()> {
    cx.run_until_parked();
    cx.update_window(h.into(), |_, window, cx| window.draw(cx).clear(cx))?;
    Ok(())
}
fn refresh(cx: &mut HeadlessAppContext, h: Handle, view: Arc<Snapshot>) -> Result<()> {
    h.update(cx, |s, _, cx| {
        s.view = view;
        cx.notify();
    })?;
    draw(cx, h)
}
fn click(cx: &mut HeadlessAppContext, h: Handle, x: f32, y: f32) -> Result<()> {
    let position = point(px(x), px(y));
    cx.update_window(h.into(), |_, window, cx| {
        window.dispatch_event(
            PlatformInput::MouseMove(MouseMoveEvent {
                position,
                ..Default::default()
            }),
            cx,
        );
        window.dispatch_event(
            PlatformInput::MouseDown(MouseDownEvent {
                button: MouseButton::Left,
                position,
                click_count: 1,
                ..Default::default()
            }),
            cx,
        );
        window.dispatch_event(
            PlatformInput::MouseUp(MouseUpEvent {
                button: MouseButton::Left,
                position,
                click_count: 1,
                ..Default::default()
            }),
            cx,
        );
    })?;
    draw(cx, h)
}
fn act(cx: &mut HeadlessAppContext, h: Handle, intent: Intent) -> Result<()> {
    h.update(cx, |s, window, cx| s.act(intent, window, cx))?;
    draw(cx, h)
}
impl Capture {
    pub fn run(self, size: Size<Pixels>) -> Result<()> {
        ensure!((1.0..=2.).contains(&self.scale), "缩放范围为 1 至 2");
        let output = self.snapshot.as_ref().expect("snapshot flag checked");
        let (remote, updates) = g1_runtime::start(Config::default())?;
        let mut view = until(&updates, Snapshot::online)?;
        let platform = gpui_platform::current_platform(true);
        ensure!(
            !platform.text_system().all_font_names().is_empty(),
            "未加载可渲染的系统字体，请检查 GPUI font-kit"
        );
        let mut cx = HeadlessAppContext::with_platform(
            platform.text_system(),
            Arc::new(()),
            gpui_platform::current_headless_renderer,
        );
        let h = cx.open_window(size, |window, cx| {
            cx.new(|cx| Studio::new(view.clone(), remote, None, window, cx))
        })?;
        cx.simulate_window_scale_factor_change(h.into(), self.scale);
        draw(&mut cx, h)?;
        let layout = Layout::new(size);
        let default = view.selected.unwrap();
        let request = |cx: &mut HeadlessAppContext, r: Request| act(cx, h, Intent::Send(r));
        match self.scene {
            Scene::Topology => {}
            Scene::Links => {
                // Go through GPUI pointer hit-testing, not a model-only switch.
                click(
                    &mut cx,
                    h,
                    layout.w - layout.right + 113.,
                    layout.header + 102.,
                )?;
                ensure!(
                    h.read_with(&cx, |s, _| s.panel == Panel::Ports)?,
                    "连接与端点标签未响应点击"
                );
            }
            Scene::Io | Scene::Guides | Scene::Placement | Scene::Overhang => {
                let row = if layout.top() < 500. { 53. } else { 61. };
                click(&mut cx, h, 71., layout.header + 49. + row * 1.5 + 4.)?;
                view = until(&updates, |s| {
                    s.selected_module()
                        .is_some_and(|m| m.profile.card == Card::Gpio)
                })?;
                let t = view.selected.unwrap();
                refresh(&mut cx, h, view.clone())?;
                if self.scene == Scene::Overhang {
                    act(
                        &mut cx,
                        h,
                        Intent::Guides(GuideView::Placement(DevKitC::default(), None)),
                    )?;
                    for _ in 0..6 {
                        click(
                            &mut cx,
                            h,
                            layout.rail + layout.center() / 2. - 169.,
                            layout.header + GRID_HEADER + 22.,
                        )?;
                    }
                    let edge = DevKitC::new(1, Rows::BJ, UsbEnd::Right)?;
                    ensure!(
                        h.read_with(&cx, |s, _| s.guides)? == GuideView::Placement(edge, None)
                            && edge.antenna_margin_um() == -2140,
                        "天线越界或左侧限位显示有误"
                    );
                } else if self.scene == Scene::Placement {
                    let w = layout.center();
                    let board_h = layout.top() - GRID_HEADER;
                    let start = layout.header + GRID_HEADER;
                    let board = DevKitC::default();
                    let io0 = "J3.14".parse::<HeaderPin>()?;
                    // Select the template and rotate it twice. Until Apply, the
                    // preview must keep the original LED readback unchanged.
                    act(&mut cx, h, Intent::Guides(GuideView::Manual))?;
                    click(&mut cx, h, layout.rail + 279., layout.header + 23.)?;
                    let state = |cx: &HeadlessAppContext| h.read_with(cx, |s, _| s.guides);
                    ensure!(
                        state(&cx)? == GuideView::Placement(board, None),
                        "开发板标签未响应"
                    );
                    let toolbar = |cx: &mut HeadlessAppContext, dx| {
                        click(cx, h, layout.rail + w / 2. + dx, start + 22.)
                    };
                    toolbar(&mut cx, 131.)?;
                    toolbar(&mut cx, 25.)?;
                    toolbar(&mut cx, -58.)?;
                    let moved = DevKitC::new(7, Rows::AI, UsbEnd::Left)?;
                    ensure!(
                        state(&cx)? == GuideView::Placement(moved, None),
                        "排针移动、旋转或换排未响应"
                    );
                    let g = GuideLayout::placement(w, board_h);
                    let (x, y) = g.pin_center(moved, moved.locate(io0));
                    click(&mut cx, h, layout.rail + x, start + y)?;
                    for dx in [-169., 25., 131.] {
                        toolbar(&mut cx, dx)?;
                    }
                    ensure!(
                        state(&cx)? == GuideView::Placement(board, Some(io0)),
                        "移动后未保留目标排针"
                    );
                    let last = view
                        .selected_module()
                        .unwrap()
                        .values
                        .guides
                        .map(|r| r.value);
                    let before = until(&updates, |s| s.selected == Some(t))?;
                    ensure!(
                        before
                            .selected_module()
                            .unwrap()
                            .values
                            .guides
                            .map(|r| r.value)
                            == last,
                        "预览不能写入灯位"
                    );
                    let margin = ((w - 500.) * 0.5).clamp(17., 105.);
                    click(
                        &mut cx,
                        h,
                        layout.rail + w - margin - 57.,
                        start + board_h - 35.,
                    )?;
                    view = until(&updates, |s| {
                        s.selected_module().is_some_and(|m| {
                            m.target == t
                                && m.values
                                    .guides
                                    .is_some_and(|r| !r.stale && r.value == board.mask(Some(io0)))
                        })
                    })?;
                    refresh(&mut cx, h, view.clone())?;
                } else {
                    let mask = Guides::try_from(
                        (0b1111 << 6) | (0b1111 << 20) | (0b1111 << 36) | (0b1111 << 50),
                    )?;
                    let initial = if self.scene == Scene::Guides {
                        mask.toggled(6)?
                    } else {
                        mask
                    };
                    for a in [
                        Action::SetMode(Pin::try_from(0)?, Mode::Input),
                        Action::SetMode(Pin::try_from(1)?, Mode::Input),
                        Action::SetGuides(initial),
                    ] {
                        request(&mut cx, Request::Invoke(t, a))?;
                    }
                    view = until(&updates, |s| {
                        s.selected_module()
                            .unwrap()
                            .values
                            .guides
                            .is_some_and(|r| r.value == initial)
                    })?;
                    refresh(&mut cx, h, view.clone())?;
                    if self.scene == Scene::Guides {
                        act(&mut cx, h, Intent::Guides(GuideView::Manual))?;
                        // GPUI hit test → worker → NB GET/SET → device → readback.
                        let (x, y) = GuideLayout::fit(layout.center(), layout.top() - GRID_HEADER)
                            .center(6, 0);
                        click(&mut cx, h, layout.rail + x, layout.header + GRID_HEADER + y)?;
                        view = until(&updates, |s| {
                            s.selected_module()
                                .is_some_and(|m| m.values.guides.is_some_and(|r| r.value == mask))
                        })?;
                        refresh(&mut cx, h, view.clone())?;
                    }
                }
            }
            Scene::Transfer | Scene::Trial | Scene::Confirmed => {
                click(
                    &mut cx,
                    h,
                    layout.w - layout.right + 197.,
                    layout.header + 102.,
                )?;
                ensure!(
                    h.read_with(&cx, |s, _| s.panel == Panel::Firmware)?,
                    "固件升级标签未响应点击"
                );
                request(&mut cx, Request::Prepare(default, Package::Demo))?;
                let stage = |phase| {
                    until(&updates, |s| {
                        s.update.as_ref().is_some_and(|u| u.phase == phase)
                    })
                };
                refresh(&mut cx, h, stage(Phase::Verified)?)?;
                request(&mut cx, Request::Transfer(default))?;
                if self.scene == Scene::Transfer {
                    view = until(&updates, |s| {
                        s.update.as_ref().is_some_and(|u| {
                            u.phase == Phase::Writing && u.acknowledged >= u.bytes / 2
                        })
                    })?;
                } else {
                    refresh(&mut cx, h, stage(Phase::Ready)?)?;
                    request(&mut cx, Request::Boot(default))?;
                    view = stage(Phase::Trial)?;
                    if self.scene == Scene::Confirmed {
                        refresh(&mut cx, h, view.clone())?;
                        request(&mut cx, Request::Confirm(view.selected.unwrap()))?;
                        view = stage(Phase::Confirmed)?;
                    }
                }
                refresh(&mut cx, h, view.clone())?;
            }
        }
        draw(&mut cx, h)?;
        let pixels = cx.capture_screenshot(h.into())?;
        ensure!(pixels.width() > 0 && pixels.height() > 0, "未获得 GPUI 帧");
        pixels.save(output)?;
        println!(
            "GPUI / {:?} / {}×{} / TX {} / RX {} / {}",
            self.scene,
            pixels.width(),
            pixels.height(),
            view.traffic.tx_frames,
            view.traffic.rx_frames,
            output.display()
        );
        Ok(())
    }
}
