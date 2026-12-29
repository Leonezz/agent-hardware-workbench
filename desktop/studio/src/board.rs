use crate::{GuideView, Intent, Layout, Studio, design::*, plate};
use g1_domain::placement::{DevKitC, Header, HeaderPin, Landing, Rows, UsbEnd};
use g1_domain::{Action, Card, Cell, Guides, PortRole, Side, Topology};
use g1_runtime::{LinkState, Module, Request};
use gpui::{prelude::*, *};

pub(super) const GRID_HEADER: f32 = 48.;

pub(super) struct GuideLayout {
    cx: f32,
    cy: f32,
    k: f32,
}
impl GuideLayout {
    pub(super) fn fit(w: f32, h: f32) -> Self {
        Self {
            cx: w * 0.5,
            cy: h * 0.5 - 8.,
            k: ((w - 82.) / 88.).min((h - 51.) / 84.).clamp(2.8, 8.),
        }
    }
    pub(super) fn center(&self, col: usize, row: usize) -> (f32, f32) {
        (
            self.cx + (plate::FIRST + plate::PITCH * col as f32 - 53.) * self.k,
            self.cy + (plate::LED_ROWS[row] - 57.) * self.k,
        )
    }
}

struct Grid {
    left: f32,
    top: f32,
    pitch: f32,
    d: f32,
}
impl Grid {
    fn fit(top: &Topology, w: f32, h: f32) -> Self {
        let mut lo = Cell::default();
        let mut hi = Cell::default();
        for n in top.nodes() {
            lo.x = lo.x.min(n.cell.x);
            lo.y = lo.y.min(n.cell.y);
            hi.x = hi.x.max(n.cell.x);
            hi.y = hi.y.max(n.cell.y);
        }
        let cols = f32::from(hi.x - lo.x + 1);
        let rows = f32::from(hi.y - lo.y + 1);
        let pitch = ((w - 56.) / (cols - 0.24))
            .min((h - 48.) / (rows - 0.24))
            .min(302.);
        let d = (pitch * 0.76).floor();
        let left = (w - d - (cols - 1.) * pitch) * 0.5 - f32::from(lo.x) * pitch;
        let top = (h - d - (rows - 1.) * pitch) * 0.5 - f32::from(lo.y) * pitch;
        Self {
            left,
            top,
            pitch,
            d,
        }
    }
    fn cell(&self, c: Cell) -> (f32, f32) {
        (
            (self.left + f32::from(c.x) * self.pitch).round(),
            (self.top + f32::from(c.y) * self.pitch).round(),
        )
    }
}
fn dots() -> impl IntoElement {
    canvas(
        |_, _, _| (),
        |b, _, window, _| {
            let w = f32::from(b.size.width);
            let h = f32::from(b.size.height);
            let nx = (w / 22.).floor() as i32;
            let ny = (h / 22.).floor() as i32;
            for x in 0..nx {
                for y in 0..ny {
                    let x0 = (w - (nx - 1) as f32 * 22.) / 2. + x as f32 * 22.;
                    let y0 = (h - (ny - 1) as f32 * 22.) / 2. + y as f32 * 22.;
                    let origin = b.origin + point(px(x0), px(y0));
                    window.paint_quad(
                        fill(
                            Bounds {
                                origin,
                                size: size(px(1.6), px(1.6)),
                            },
                            rgb(0x2c373d),
                        )
                        .corner_radii(px(0.8)),
                    );
                }
            }
        },
    )
    .absolute()
    .inset_0()
}
fn at(x: f32, y: f32, w: f32, h: f32) -> Div {
    div().absolute().left(px(x)).top(px(y)).w(px(w)).h(px(h))
}
fn dash(horizontal: bool) -> Div {
    let mut d = div().flex().gap(px(4.)).items_center().justify_center();
    if !horizontal {
        d = d.flex_col();
    }
    for _ in 0..3 {
        d = d.child(
            div()
                .w(px(if horizontal { 5. } else { 1.5 }))
                .h(px(if horizontal { 1.5 } else { 5. }))
                .bg(rgb(QUIET)),
        );
    }
    d
}
fn legend() -> Div {
    row()
        .gap(px(7.))
        .child(div().w(px(20.)).h(px(1.5)).bg(rgb(ACCENT)))
        .child(text("工作链路", 11.5, SUB))
        .child(div().w(px(5.)))
        .child(dash(true))
        .child(text("备用链路", 11.5, SUB))
}
fn connector(grid: &Grid, a: Cell, b: Cell, side: Side, active: bool) -> Div {
    let (ax, ay) = grid.cell(a);
    let (bx, by) = grid.cell(b);
    let horizontal = matches!(side, Side::W | Side::E);
    let d = grid.d;
    let length = if horizontal {
        (bx - ax).abs() - d
    } else {
        (by - ay).abs() - d
    };
    let mid_x = (ax + bx + d) * 0.5;
    let mid_y = (ay + by + d) * 0.5;
    let (x, y, w, h) = if horizontal {
        (mid_x - length * 0.5, mid_y - 1., length, 2.)
    } else {
        (mid_x - 1., mid_y - length * 0.5, 2., length)
    };
    let color = if active { ACCENT } else { QUIET };
    let mut line = at(x, y, w, h).flex().items_center().justify_center();
    if active {
        line = line.bg(rgb(0x407c80));
        if length > 30. {
            let mark = match side {
                Side::N => Mark::Up,
                Side::E => Mark::Right,
                Side::S => Mark::Down,
                Side::W => Mark::Back,
            };
            line = line.child(
                row()
                    .justify_center()
                    .flex_none()
                    .size(px(21.))
                    .rounded_full()
                    .bg(rgb(CANVAS))
                    .child(icon(mark, 16., color)),
            );
        }
    } else {
        let count = (length / 8.).floor().max(1.) as usize;
        for i in 0..count {
            let s = i as f32 * 8.;
            let dash = if horizontal {
                at(s, 0., 4., 1.5)
            } else {
                at(0., s, 1.5, 4.)
            };
            line = line.child(dash.bg(rgb(color)));
        }
    }
    line
}
fn plate_print(card: Card, number: u16, d: f32) -> Div {
    let k = d / plate::BODY;
    let mut layer = div().absolute().inset_0();
    if d < 103. {
        return layer.child(
            at(0., d * 0.69, d, d * 0.25)
                .flex()
                .items_center()
                .justify_center()
                .child(
                    mono(format!("{number:02}"), (d * 0.16).clamp(8., 12.), 0x21313b)
                        .bg(rgb(0xd9dddb))
                        .rounded(px(3.))
                        .px(px(3.)),
                ),
        );
    }
    let code = if card == Card::Gpio {
        "I/O"
    } else {
        card.code()
    };
    let label = (5.9 * k).clamp(8., 13.);
    layer = layer.child(
        at(15. * k, 91. * k, 75. * k, 8.4 * k)
            .flex()
            .items_center()
            .gap(px(2.5 * k))
            .child(icon(Mark::Logo, label, 0x344348))
            .child(heavy(format!("G1  /  {code}"), label, 0x344348))
            .child(gap())
            .child(mono(format!("{number:02}"), label, 0x344348)),
    );
    if card == Card::Core && d >= 138. {
        for (x, title) in [(24., "HOST"), (52., "PD IN"), (81., "STOP")] {
            let y = if title == "STOP" { 30. } else { 26. };
            layer = layer.child(
                at((x - 10.) * k, y * k, 20. * k, 5. * k)
                    .flex()
                    .items_center()
                    .justify_center()
                    .child(mono(title, (3.25 * k).max(5.3), 0x536062)),
            );
        }
    }
    layer
}

impl Studio {
    fn tile(
        &self,
        module: &Module,
        top: &Topology,
        cell: Cell,
        grid: &Grid,
        cx: &Context<Self>,
    ) -> Div {
        let (x, y) = grid.cell(cell);
        let d = grid.d;
        let radius = d * 0.081;
        let selected = self.view.selected == Some(module.target);
        let mut layer = at(x, y, d, d);
        if selected {
            layer = layer.child(
                at(-7., -7., d + 14., d + 16.)
                    .rounded(px(radius + 7.))
                    .border_2()
                    .border_color(rgb(if module.has_fault() { ALERT } else { ACCENT }))
                    .bg(rgb(0x1b363a)),
            );
        }
        let mut active = [false; 4];
        for (i, side) in Side::ALL.into_iter().enumerate() {
            if let Some((_, role)) = top.adjacent(module.target.addr, side) {
                active[i] = role != PortRole::Spare;
                let extent = (d * 0.17).clamp(8., 30.);
                let socket = match side {
                    Side::N => at((d - extent) / 2., -4., extent, 5.),
                    Side::S => at((d - extent) / 2., d + 1., extent, 5.),
                    Side::E => at(d - 1., (d - extent) / 2., 5., extent),
                    Side::W => at(-4., (d - extent) / 2., 5., extent),
                };
                layer = layer.child(socket.rounded(px(2.)).bg(rgb(if active[i] {
                    ACCENT
                } else {
                    QUIET
                })));
            }
        }
        let mask = module.values.guides.map_or(Guides::OFF, |g| g.value);
        let enabled = self.view.online() && (!self.view.update_busy() || selected);
        let base = div()
            .relative()
            .size_full()
            .rounded(px(radius))
            .child(plate::face(module.profile.fitted_card(), active, mask))
            .child(plate_print(
                module.profile.fitted_card(),
                module.target.addr.get(),
                d,
            ));
        let btn = clickable(
            cx,
            ("tile", module.target.addr.get() as usize),
            base,
            Intent::Select(module.target),
            enabled,
        );
        layer.child(btn.when(enabled, |v| v.hover(|s| s.opacity(0.89))))
    }
    pub(super) fn board(&self, l: Layout, cx: &Context<Self>) -> Div {
        let w = l.center();
        let h = l.top() - GRID_HEADER;
        let mut head = row()
            .w_full()
            .h(px(GRID_HEADER))
            .flex_none()
            .px(px(21.))
            .gap(px(8.));
        let mut field = div()
            .relative()
            .w_full()
            .h(px(h))
            .overflow_hidden()
            .child(dots());
        let guide = self
            .view
            .selected_module()
            .filter(|m| self.guides != GuideView::Topology && m.profile.card == Card::Gpio);
        if let Some(module) = guide {
            let manual = self.guides == GuideView::Manual;
            head = head
                .child(
                    button(
                        cx,
                        "back-grid",
                        "拓扑",
                        Some(Mark::Back),
                        Look::Quiet,
                        Intent::Guides(GuideView::Topology),
                        true,
                    )
                    .h(px(28.)),
                )
                .child(split(17.))
                .child(
                    button(
                        cx,
                        "manual-guides",
                        "手动灯位",
                        None,
                        if manual { Look::Accent } else { Look::Quiet },
                        Intent::Guides(GuideView::Manual),
                        true,
                    )
                    .h(px(28.)),
                )
                .child(
                    button(
                        cx,
                        "devkit-guides",
                        "ESP32-DevKitC V4",
                        None,
                        if manual { Look::Quiet } else { Look::Accent },
                        Intent::Guides(if manual {
                            GuideView::Placement(DevKitC::default(), None)
                        } else {
                            self.guides
                        }),
                        true,
                    )
                    .h(px(28.)),
                )
                .child(gap())
                .child(mono(module.label(), 12., ACCENT));
            field = field.child(match self.guides {
                GuideView::Placement(board, focus) => {
                    self.placement(module, board, focus, w, h, cx)
                }
                _ => self.guide_board(module, w, h, cx),
            });
        } else {
            head = head
                .child(icon(Mark::Topology, 16., SUB))
                .child(heavy("拼接拓扑", 13., TEXT))
                .child(gap())
                .child(legend());
            if let Some(top) = &self.view.topology {
                let grid = Grid::fit(top, w, h);
                for link in top.links() {
                    if let Some((a, b)) = top.node(link.a).zip(top.node(link.b)) {
                        field =
                            field.child(connector(&grid, a.cell, b.cell, link.side, link.active));
                    }
                }
                for node in top.nodes() {
                    if let Some(m) = self.view.modules.get(&node.target.addr) {
                        field = field.child(self.tile(m, top, node.cell, &grid, cx));
                    }
                }
            } else {
                let (title, message) = match &self.view.state {
                    LinkState::Disconnected(error) => ("未连接到设备", error.as_str()),
                    _ => ("正在枚举模块", "读取网络拓扑和能力描述"),
                };
                field = field.child(
                    col()
                        .absolute()
                        .inset_0()
                        .items_center()
                        .justify_center()
                        .gap(px(14.))
                        .child(icon(Mark::Topology, 31., QUIET))
                        .child(heavy(title, 16., TEXT))
                        .child(hint(message.to_owned(), SUB).max_w(px(w - 80.))),
                );
            }
        }
        col()
            .w(px(w))
            .h_full()
            .flex_none()
            .bg(rgb(CANVAS))
            .child(head)
            .child(field)
    }
    fn guide_board(&self, m: &Module, w: f32, h: f32, cx: &Context<Self>) -> Div {
        let guide = GuideLayout::fit(w, h);
        let k = guide.k;
        let left = guide.cx - 44. * k;
        let top = guide.cy - 28. * k;
        let mut scene = div()
            .absolute()
            .inset_0()
            .child(at(left, top, 88. * k, 56. * k).child(plate::enlarged_board(k, None)));
        let live = m
            .values
            .guides
            .filter(|r| !r.stale && self.view.online())
            .map(|r| r.value);
        let mask = live.unwrap_or(Guides::OFF);
        let enabled = self.view.io_enabled()
            && m.values.permits_control()
            && m.profile.supports(Action::SetGuides(mask));
        for row_index in 0..plate::LED_ROWS.len() {
            let (_, y) = guide.center(0, row_index);
            scene = scene.child(at(left - 19., y - 9., 33., 18.).child(text(
                if row_index == 0 { "后排" } else { "前排" },
                11.5,
                SUB,
            )));
            for col in 0..30 {
                let bit = row_index * 30 + col;
                let lit = mask.get() & (1u64 << bit) != 0;
                let (x, _) = guide.center(col, row_index);
                let d = plate::PITCH * k;
                let base = at(x - d / 2., y - d / 2., d, d)
                    .flex()
                    .items_center()
                    .justify_center()
                    .rounded(px(3.))
                    .child(dot(
                        (d * 0.65).min(13.),
                        if lit { 0xffab60 } else { 0x4c5a63 },
                    ));
                let button = clickable(
                    cx,
                    ("guide", bit),
                    base,
                    Intent::Send(Request::ToggleGuide(m.target, bit as u8)),
                    enabled,
                )
                .when(enabled, |b| {
                    b.hover(|s| s.bg(rgb(SELECT)).border_1().border_color(rgb(ACCENT)))
                });
                scene = scene.child(button);
                if col == 0 || (col + 1) % 5 == 0 {
                    let index_y = if row_index == 0 { y - 27. } else { y + 10. };
                    scene = scene.child(
                        at(x - 10., index_y, 20., 16.)
                            .flex()
                            .justify_center()
                            .child(mono((col + 1).to_string(), 10., MUTED)),
                    );
                }
            }
        }
        scene.child(at(0., h - 34., w, 22.).flex().justify_center().child(text(
            if live.is_some() {
                "点击灯位切换亮灭  ·  指引灯与 GPIO 接线独立"
            } else {
                "暂无有效灯位回读  ·  可切换到开发板预览"
            },
            12.,
            SUB,
        )))
    }
}

impl GuideLayout {
    pub(super) fn placement(w: f32, h: f32) -> Self {
        Self {
            cx: w / 2.,
            cy: h / 2. - 21.,
            k: ((w - 83.) / 88.).min((h - 178.) / 66.).clamp(3., 8.5),
        }
    }

    fn point(&self, x_mm: f32, y_mm: f32) -> (f32, f32) {
        (
            self.cx + (x_mm - 53.) * self.k,
            self.cy + (y_mm - 57.) * self.k,
        )
    }

    pub(super) fn pin_center(&self, board: DevKitC, p: Landing) -> (f32, f32) {
        let (_, cy) = plate::devkit_center(board);
        let x = plate::FIRST + f32::from(p.column - 1) * plate::PITCH;
        self.point(x, cy + if p.led < 30 { -12.7 } else { 12.7 })
    }
}

struct PinTip(Landing);
impl Render for PinTip {
    fn render(&mut self, _: &mut Window, _: &mut Context<Self>) -> impl IntoElement {
        let p = self.0;
        col()
            .px(px(11.))
            .py(px(7.))
            .rounded(px(7.))
            .bg(rgb(INK))
            .border_1()
            .border_color(rgb(EDGE))
            .gap(px(3.))
            .child(mono(
                format!("{}  {}  →  {}", p.pin, p.pin.label(), p.hole()),
                12.,
                TEXT,
            ))
            .child(text(
                p.free_hole().map_or_else(
                    || "本侧需转接".into(),
                    |h| {
                        format!(
                            "{h} 孔心距板边 {:.2} mm，建议用细线",
                            f64::from(DevKitC::EXPOSED_EDGE_UM) / 1_000.
                        )
                    },
                ),
                11.5,
                SUB,
            ))
    }
}

fn placement_controls(cx: &Context<Studio>, board: DevKitC, pin: Option<HeaderPin>) -> Div {
    let change = |b| Intent::Guides(GuideView::Placement(b, pin));
    let shift = |first| DevKitC::new(first, board.rows, board.usb).ok();
    let prev = shift(board.first() - 1);
    let next = shift(board.first() + 1);
    let (rows, other_rows) = match board.rows {
        Rows::AI => ("孔排  A / I", Rows::BJ),
        Rows::BJ => ("孔排  B / J", Rows::AI),
    };
    let (usb, other_end) = match board.usb {
        UsbEnd::Right => ("USB 朝右", UsbEnd::Left),
        UsbEnd::Left => ("USB 朝左", UsbEnd::Right),
    };
    let mut across = board;
    across.rows = other_rows;
    let mut rotated = board;
    rotated.usb = other_end;
    row()
        .gap(px(9.))
        .child(button(
            cx,
            "shift-left",
            "",
            Some(Mark::Back),
            Look::Normal,
            change(prev.unwrap_or(board)),
            prev.is_some(),
        ))
        .child(mono(
            format!("{:02} – {:02}", board.first(), board.last()),
            12.,
            TEXT,
        ))
        .child(button(
            cx,
            "shift-right",
            "",
            Some(Mark::Right),
            Look::Normal,
            change(next.unwrap_or(board)),
            next.is_some(),
        ))
        .child(split(16.))
        .child(
            button(
                cx,
                "change-rows",
                rows,
                None,
                Look::Normal,
                change(across),
                true,
            )
            .w(px(91.)),
        )
        .child(
            button(
                cx,
                "rotate",
                usb,
                Some(Mark::Usb),
                Look::Normal,
                change(rotated),
                true,
            )
            .w(px(108.)),
        )
}

impl Studio {
    // All gestures except Apply are local. A guide write is a replacement of
    // all 60 bits. It never changes a GPIO mode or asserts a pin.
    fn placement(
        &self,
        m: &Module,
        board: DevKitC,
        focus: Option<HeaderPin>,
        w: f32,
        h: f32,
        cx: &Context<Self>,
    ) -> Div {
        let g = GuideLayout::placement(w, h);
        let k = g.k;
        let d = plate::PITCH * k;
        let left = g.cx - 44. * k;
        let top = g.cy - 28. * k;
        let plan = board.mask(focus);
        let live = m
            .values
            .guides
            .filter(|r| !r.stale && self.view.online())
            .map(|r| r.value);
        let apply = Action::SetGuides(plan);
        let enabled =
            self.view.io_enabled() && m.values.permits_control() && m.profile.supports(apply);
        let same = live == Some(plan);
        let mut scene = div()
            .absolute()
            .inset_0()
            .child(
                at(0., 7., w, 32.)
                    .flex()
                    .justify_center()
                    .child(placement_controls(cx, board, focus)),
            )
            .child(at(left, top, 88. * k, 56. * k).child(plate::enlarged_board(k, Some(board))));
        let (x, y) = plate::devkit_center(board);
        let (rf_x, rf_y) = g.point(
            x + if board.usb == UsbEnd::Right {
                -12.
            } else {
                12.
            },
            y,
        );
        scene = scene.child(
            at(rf_x - 11. * k, rf_y - 7., 22. * k, 14.)
                .flex()
                .items_center()
                .justify_center()
                .child(heavy("ESP32", (k * 2.6).clamp(9., 18.), 0x46565a)),
        );
        for bank in 0..2 {
            let row = match (board.rows, bank) {
                (Rows::AI, 0) => "A",
                (Rows::AI, _) => "I",
                (Rows::BJ, 0) => "B",
                (Rows::BJ, _) => "J",
            };
            let (_, pin_y) = g.point(53., y + if bank == 0 { -12.7 } else { 12.7 });
            scene = scene.child(at(left - 14., pin_y - 9., 16., 18.).child(mono(row, 12., ACCENT)));
            for index in 0..30 {
                let (x, y) = g.center(index, bank);
                let bit = 1u64 << (bank * 30 + index);
                let selected = plan.get() & bit != 0;
                let lit = live.is_some_and(|mask| mask.get() & bit != 0);
                let lamp = at(x - d * 0.44, y - d * 0.44, d * 0.88, d * 0.88)
                    .flex()
                    .justify_center()
                    .items_center()
                    .rounded_full()
                    .when(selected, |r| r.border_1().border_color(rgb(ACCENT)))
                    .child(dot(
                        (d * 0.53).min(11.),
                        if lit {
                            0xffab60
                        } else if live.is_none() {
                            EDGE
                        } else {
                            0x52606a
                        },
                    ));
                scene = scene.child(lamp);
                let picked = focus.is_some() && selected;
                let nearby = focus.is_some_and(|f| {
                    let p = board.locate(f);
                    usize::from(p.led) / 30 == bank && index.abs_diff(usize::from(p.column - 1)) < 2
                });
                if picked || (!nearby && (index == 0 || (index + 1) % 5 == 0)) {
                    scene = scene.child(
                        at(x - 10., if bank == 0 { y - 25. } else { y + 8. }, 20., 16.)
                            .flex()
                            .justify_center()
                            .child(mono(
                                (index + 1).to_string(),
                                10.,
                                if picked { ACCENT } else { MUTED },
                            )),
                    );
                }
            }
        }
        for p in board.positions() {
            let (x, y) = g.pin_center(board, p);
            let chosen = focus == Some(p.pin);
            let select = Intent::Guides(GuideView::Placement(board, (!chosen).then_some(p.pin)));
            let base = at(x - d * 0.5, y - d * 0.5, d, d)
                .flex()
                .items_center()
                .justify_center()
                .rounded(px(2.))
                .when(chosen, |v| v.bg(rgb(ACCENT)))
                .child(
                    dot(d * 0.67, if chosen { INK } else { 0xdfbd78 })
                        .flex()
                        .items_center()
                        .justify_center()
                        .child(dot(d * 0.34, if chosen { ACCENT } else { 0x283334 })),
                );
            scene = scene.child(
                clickable(cx, ("devkit-pin", usize::from(p.led)), base, select, true)
                    .tooltip(move |_, cx| cx.new(|_| PinTip(p)).into())
                    .hover(|v| v.bg(rgb(0x4c938e))),
            );
            if chosen && p.free_row.is_some() {
                let y = g.cy + if p.led < 30 { -5.5 } else { 5.5 } * d;
                scene = scene.child(
                    at(x - d * 0.47, y - d * 0.47, d * 0.94, d * 0.94)
                        .rounded_full()
                        .border_2()
                        .border_color(rgb(0x008987)),
                );
            }
        }
        let (title, detail) = match focus {
            Some(pin) => {
                let p = board.locate(pin);
                (
                    format!("{}   {}   →   {}", pin, pin.label(), p.hole()),
                    p.free_hole().map_or_else(
                        || "本侧无外露孔，需转接".into(),
                        |hole| format!("外露孔 {hole} · 建议细线"),
                    ),
                )
            }
            None => (
                "38 针插位预览".into(),
                match board.rows {
                    Rows::BJ => "A 排外露，J 排侧需转接",
                    Rows::AI => "J 排外露，A 排侧需转接",
                }
                .into(),
            ),
        };
        let step = |forward| {
            let p = match focus {
                Some(pin) => pin.step(forward),
                None if forward => Header::J2.pins().next().unwrap(),
                None => Header::J3.pins().last().unwrap(),
            };
            Intent::Guides(GuideView::Placement(board, Some(p)))
        };
        let footer = row()
            .w_full()
            .gap(px(9.))
            .child(
                col()
                    .gap(px(2.))
                    .child(heavy(title, 14., TEXT))
                    .child(text(detail, 12., SUB)),
            )
            .child(gap())
            .child(button(
                cx,
                "prev-pin",
                "",
                Some(Mark::Back),
                Look::Quiet,
                step(false),
                true,
            ))
            .child(button(
                cx,
                "next-pin",
                "",
                Some(Mark::Right),
                Look::Quiet,
                step(true),
                true,
            ))
            .child(button(
                cx,
                "all-pins",
                "全部排针",
                None,
                Look::Quiet,
                Intent::Guides(GuideView::Placement(board, None)),
                focus.is_some(),
            ))
            .when(same, |f| {
                f.child(
                    row()
                        .w(px(121.))
                        .h(px(32.))
                        .flex_none()
                        .justify_center()
                        .rounded(px(7.))
                        .bg(rgb(SELECT))
                        .gap(px(7.))
                        .child(dot(6., GOOD))
                        .child(heavy("灯位一致", 12.5, GOOD)),
                )
            })
            .when(!same, |f| {
                f.child(
                    button(
                        cx,
                        "apply-guides",
                        if focus.is_some() {
                            "仅亮此灯"
                        } else {
                            "点亮 38 灯"
                        },
                        Some(Mark::Guides),
                        Look::Accent,
                        Intent::Send(Request::Invoke(m.target, apply)),
                        enabled,
                    )
                    .w(px(121.)),
                )
            });
        let margin = ((w - 500.) * 0.5).clamp(17., 105.);
        let gap_um = board.antenna_margin_um();
        let guidance = if gap_um < 0 {
            let direction = if board.usb == UsbEnd::Right {
                "右"
            } else {
                "左"
            };
            text(
                format!(
                    "天线超出面包板 {:.2} mm · 建议{direction}移",
                    -f64::from(gap_um) / 1_000.
                ),
                11.5,
                ORANGE,
            )
        } else {
            text("点击排针定位，灯位不代表接通", 11.5, SUB)
        };
        scene
            .child(
                at(margin, h - 60., w - 2. * margin, 51.)
                    .flex()
                    .items_center()
                    .child(footer),
            )
            .child(
                at(0., h - 88., w, 18.)
                    .flex()
                    .items_center()
                    .justify_center()
                    .gap(px(6.))
                    .child(dot(7., ACCENT))
                    .child(text("预览", 11.5, SUB))
                    .child(split(12.))
                    .child(dot(7., if live.is_some() { 0xffab60 } else { QUIET }))
                    .child(text(
                        if live.is_some() {
                            "控制器回读"
                        } else {
                            "回读未知"
                        },
                        11.5,
                        SUB,
                    ))
                    .child(split(12.))
                    .child(guidance),
            )
    }
}

#[cfg(test)]
mod tests {
    use super::{DevKitC, GuideLayout, Rows, UsbEnd};

    // Independent of the renderer and of the chosen window scale. The second
    // half of this chain is checked by mechanical/layout.py against the PCB.
    #[test]
    fn devkit_hit_targets_and_mask_bits_match_the_mechanical_insert_and_lenses() {
        let source: serde_json::Value =
            serde_json::from_str(include_str!("../../../mechanical/interface.json")).unwrap();
        let io = &source["io"];
        let bb = &io["breadboard"];
        let leds = &io["guide_leds"];
        let mm = |n: &serde_json::Value| n.as_f64().unwrap() as f32;
        assert_eq!(bb["columns"], 30);
        assert_eq!(bb["terminal_rows"], 10);
        assert_eq!(leds["columns"], 30);
        let pitch = mm(&bb["pitch"]);
        let col0 = mm(&bb["center"][0]) - 14.5 * pitch;
        let mid = mm(&bb["center"][1]);
        let close = |a: f32, b: f32| assert!((a - b).abs() < 0.001, "{a} vs {b}");
        close(DevKitC::INSERT_WIDTH_UM as f32 / 1000., mm(&bb["size"][0]));
        close(pitch, mm(&leds["pitch"]));
        close(col0, mm(&leds["first_x"]));
        for (w, h) in [(534., 404.), (770., 497.5), (1800., 900.)] {
            let g = GuideLayout::placement(w, h);
            for start in 1..=12 {
                for rows in [Rows::AI, Rows::BJ] {
                    for end in [UsbEnd::Left, UsbEnd::Right] {
                        let board = DevKitC::new(start, rows, end).unwrap();
                        for p in board.positions() {
                            let x = col0 + f32::from(p.column - 1) * pitch;
                            let y = mid
                                + match p.row {
                                    'A' => -5.5,
                                    'B' => -4.5,
                                    'I' => 4.5,
                                    'J' => 5.5,
                                    r => panic!("unexpected hole row {r}"),
                                } * pitch;
                            let (a, b) = g.pin_center(board, p);
                            close(a, w / 2. + (x - mm(&bb["center"][0])) * g.k);
                            close(b, g.cy + (y - mid) * g.k);
                            let bit = board.mask(Some(p.pin)).get().trailing_zeros() as usize;
                            let (c, d) = g.center(bit % 30, bit / 30);
                            close(a, c);
                            close(
                                d,
                                g.cy + (mm(&leds["rows_y"][usize::from(y > mid)]) - mid) * g.k,
                            );
                            assert!(a > 0. && a < w && d > 39. && d < h - 88.);
                        }
                    }
                }
            }
        }
    }
}
