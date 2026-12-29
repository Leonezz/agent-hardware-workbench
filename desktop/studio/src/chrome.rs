use crate::{Intent, Layout, Studio, design::*};
use g1_domain::Address;
use g1_runtime::{LinkState, Module, Request, Tone};
use gpui::{prelude::*, *};

pub fn module_color(m: &Module, online: bool) -> u32 {
    if !online {
        QUIET
    } else if m.has_fault() {
        ALERT
    } else if m.values.state.is_none_or(|v| v.stale) {
        AMBER
    } else if m.values.state.is_some_and(|v| v.value.operable()) {
        GOOD
    } else {
        SUB
    }
}

impl Studio {
    pub(super) fn header(&self, l: Layout, cx: &Context<Self>) -> Div {
        let sim = self.view.channel.simulated();
        let source = if sim {
            "离线模拟".into()
        } else {
            self.view.channel.label()
        };
        let live = self.view.online();
        row()
            .w_full()
            .h(px(l.header))
            .flex_none()
            .px(px(21.))
            .gap(px(13.))
            .bg(rgb(SURFACE))
            .border_b_1()
            .border_color(rgb(LINE))
            .child(icon(Mark::Logo, 30., ACCENT))
            .child(heavy("G1 Studio", 20., TEXT))
            .child(div().mx(px(4.)).child(split(19.)))
            .child(text("模块工作台", 14., SUB))
            .child(gap())
            .child(
                clickable(
                    cx,
                    "source-selector",
                    row()
                        .gap(px(7.))
                        .max_w(px(if l.w < 1180. { 225. } else { 305. }))
                        .px(px(10.))
                        .h(px(27.))
                        .rounded(px(6.))
                        .border_1()
                        .border_color(rgb(if sim { 0x504331 } else { STROKE }))
                        .bg(rgb(if sim { 0x302a22 } else { SELECT }))
                        .child(icon(
                            if sim { Mark::Core } else { Mark::Usb },
                            14.,
                            if sim { AMBER } else { ACCENT },
                        ))
                        .child(text(source, 12., if sim { AMBER } else { ACCENT }).truncate())
                        .child(icon(Mark::Chevron, 13., if sim { AMBER } else { ACCENT })),
                    Intent::Source(crate::source::Change::Toggle),
                    !self.view.update_busy()
                        && self.view.run_signal != g1_host::RunSignal::Requested,
                )
                .hover(|s| s.border_color(rgb(SUB))),
            )
            .child(
                row()
                    .gap(px(7.))
                    .child(dot(6., if live { GOOD } else { AMBER }))
                    .child(text(
                        match &self.view.state {
                            LinkState::Online => format!("{} 个模块", self.view.modules.len()),
                            LinkState::Opening => "正在连接".into(),
                            LinkState::Rebooting => "等待重启".into(),
                            LinkState::Disconnected(_) => "连接中断".into(),
                        },
                        12.5,
                        SUB,
                    )),
            )
            .child(split(22.))
            .child(
                button(
                    cx,
                    "refresh",
                    "重新枚举",
                    Some(Mark::Refresh),
                    Look::Normal,
                    Intent::Send(Request::Refresh),
                    !self.view.update_busy(),
                )
                .h(px(35.)),
            )
            .child(
                button(
                    cx,
                    "stop-all",
                    "停止全部",
                    Some(Mark::Stop),
                    Look::Stop,
                    Intent::Stop,
                    true,
                )
                .h(px(35.)),
            )
    }
    pub(super) fn rail(&self, l: Layout, cx: &Context<Self>) -> Div {
        let mut rows = col().gap(px(4.)).px(px(10.)).pb(px(8.));
        for module in self.view.modules.values() {
            let selected = self.view.selected == Some(module.target);
            let code = module.label();
            let fg = if selected { ACCENT } else { SUB };
            let base = row()
                .h(px(if l.top() < 500. { 53. } else { 61. }))
                .px(px(12.))
                .gap(px(11.))
                .flex_none()
                .border_1()
                .border_color(rgb(if selected { STROKE } else { RAIL }))
                .rounded(px(8.))
                .bg(rgb(if selected { SELECT } else { RAIL }))
                .child(icon(Mark::card(module.profile.fitted_card()), 19., fg))
                .child(
                    col()
                        .gap(px(2.))
                        .child(heavy(
                            module.title(),
                            13.5,
                            if selected { ACCENT } else { TEXT },
                        ))
                        .child(mono(code, 10.5, if selected { 0x92c8c7 } else { MUTED })),
                )
                .child(gap())
                .child(dot(6., module_color(module, self.view.online())));
            let enabled = self.view.online() && (!self.view.update_busy() || selected);
            let btn = clickable(
                cx,
                ("module", module.target.addr.get() as usize),
                base,
                Intent::Select(module.target),
                enabled,
            );
            rows = rows.child(btn.when(!selected && enabled, |v| {
                v.hover(|s| s.bg(rgb(CARD)).border_color(rgb(LINE)))
            }));
        }
        col()
            .h_full()
            .w(px(l.rail))
            .flex_none()
            .bg(rgb(RAIL))
            .border_r_1()
            .border_color(rgb(LINE))
            .child(
                row()
                    .h(px(49.))
                    .px(px(20.))
                    .gap(px(9.))
                    .flex_none()
                    .child(heavy("模块列表", 13., TEXT))
                    .child(mono(format!("{:02}", self.view.modules.len()), 11., MUTED)),
            )
            .child(
                col()
                    .id("module-list")
                    .overflow_y_scroll()
                    .flex_1()
                    .child(rows),
            )
            .child(self.supply(l))
    }
    fn supply(&self, l: Layout) -> Div {
        let core = self.view.modules.get(&Address::ROOT);
        let voltage = core.and_then(|m| m.values.voltage_mv);
        let current = core.and_then(|m| m.values.current_ma);
        let valid = self.view.online()
            && voltage.is_some_and(|v| !v.stale)
            && current.is_some_and(|v| !v.stale);
        let (watts, volts, amps) = if let Some((v, i)) = voltage.zip(current).filter(|_| valid) {
            (
                format!("{:.2}", f64::from(v.value.0) * f64::from(i.value.0) / 1e6),
                format!("{:.2} V", f64::from(v.value.0) / 1e3),
                format!("{} mA", i.value.0),
            )
        } else {
            ("—".into(), "— V".into(), "— mA".into())
        };
        col()
            .flex_none()
            .p(px(if l.top() < 505. { 13. } else { 17. }))
            .child(
                block()
                    .p(px(14.))
                    .gap(px(7.))
                    .child(
                        row()
                            .gap(px(7.))
                            .child(icon(Mark::Power, 15., ACCENT))
                            .child(text("主控输入", 12., SUB)),
                    )
                    .child(
                        row()
                            .items_baseline()
                            .gap(px(6.))
                            .child(mono(watts, 25., TEXT))
                            .child(mono("W", 13., MUTED)),
                    )
                    .child(
                        row()
                            .gap(px(10.))
                            .child(mono(volts, 11.5, SUB))
                            .child(split(11.))
                            .child(mono(amps, 11.5, SUB)),
                    ),
            )
    }
    pub(super) fn events(&self, l: Layout, cx: &Context<Self>) -> Div {
        let mut entries = col();
        let filter = self.only_alerts;
        let mut count = 0;
        for record in self
            .view
            .logs
            .iter()
            .filter(|e| !filter || matches!(e.tone, Tone::Caution | Tone::Error))
        {
            count += 1;
            let t = record.elapsed_ms;
            let time = format!("{:02}:{:02}.{:03}", t / 60_000, (t / 1000) % 60, t % 1000);
            let src = record
                .source
                .map(|a| format!("#{:02}", a.get()))
                .unwrap_or_else(|| "HOST".into());
            let color = match record.tone {
                Tone::Normal => MUTED,
                Tone::Good => ACCENT,
                Tone::Caution => AMBER,
                Tone::Error => ALERT,
            };
            let warning = matches!(record.tone, Tone::Error | Tone::Caution);
            entries = entries.child(
                row()
                    .w_full()
                    .min_h(px(27.))
                    .py(px(3.))
                    .flex_none()
                    .gap(px(12.))
                    .child(mono(time, 11., MUTED).w(px(78.)).flex_none())
                    .child(mono(src, 11., SUB).w(px(40.)).flex_none())
                    .child(mono(record.kind, 11., color).w(px(72.)).flex_none())
                    .child(
                        hint(record.message.clone(), if warning { color } else { SUB }).flex_1(),
                    ),
            );
        }
        if count == 0 {
            entries = entries.child(
                text(
                    if filter {
                        "暂无警告或错误"
                    } else {
                        "等待模块响应…"
                    },
                    12.,
                    MUTED,
                )
                .my(px(12.)),
            );
        }
        let toggle = clickable(
            cx,
            "events-filter",
            row()
                .gap(px(6.))
                .h(px(28.))
                .px(px(8.))
                .rounded(px(5.))
                .child(icon(
                    if filter { Mark::Back } else { Mark::Alert },
                    13.,
                    if filter { AMBER } else { MUTED },
                ))
                .child(text(
                    if filter {
                        "全部事件"
                    } else {
                        "仅看异常"
                    },
                    11.5,
                    if filter { AMBER } else { MUTED },
                )),
            Intent::Filter,
            true,
        )
        .hover(|s| s.bg(rgb(HOVER)));
        col()
            .w_full()
            .h(px(l.log))
            .flex_none()
            .bg(rgb(RAIL))
            .border_t_1()
            .border_color(rgb(LINE))
            .child(
                row()
                    .h(px(43.))
                    .px(px(20.))
                    .gap(px(8.))
                    .flex_none()
                    .child(icon(Mark::Console, 16., SUB))
                    .child(heavy("事件记录", 13., TEXT))
                    .child(gap())
                    .child(toggle),
            )
            .child(
                col()
                    .id(if filter { "issues" } else { "events" })
                    .overflow_y_scroll()
                    .flex_1()
                    .px(px(21.))
                    .pb(px(8.))
                    .child(entries),
            )
    }
    pub(super) fn status(&self, l: Layout) -> Div {
        let s = &self.view;
        let stats = s.traffic;
        let err = self.prompt_error.as_ref().or(match &s.state {
            LinkState::Disconnected(e) => Some(e),
            _ => None,
        });
        let base = row()
            .h(px(l.footer))
            .w_full()
            .flex_none()
            .px(px(18.))
            .gap(px(14.))
            .bg(rgb(INK))
            .border_t_1()
            .border_color(rgb(LINE));
        if let Some(error) = err {
            return base
                .child(icon(Mark::Alert, 14., ALERT))
                .child(text(error.clone(), 12., ALERT).truncate());
        }
        let (session, revision) = s
            .topology
            .as_ref()
            .map(|t| {
                let g = t.generation();
                (
                    format!("S{:04}", g.session.get()),
                    format!("R{:02}", g.topology_rev.get()),
                )
            })
            .unwrap_or_else(|| ("S—".into(), "R—".into()));
        let losses = stats.invalid + stats.discarded + stats.events_lost;
        base.child(mono("NB v1", 11., SUB))
            .child(split(11.))
            .child(mono(session, 11., MUTED))
            .child(mono(revision, 11., MUTED))
            .child(split(11.))
            .child(text(
                if s.channel.simulated() {
                    "本机回环 · 未连接物理设备"
                } else {
                    match s.run_signal {
                        g1_host::RunSignal::Requested => "USB · 已申请台架 RUN · 操作页可撤回",
                        g1_host::RunSignal::Withdrawn => "USB · 8N1 · DTR 低",
                        _ => "USB · DTR 不可控 · 仅诊断和停止",
                    }
                },
                11.,
                if s.run_signal == g1_host::RunSignal::Requested {
                    AMBER
                } else {
                    MUTED
                },
            ))
            .child(gap())
            .child(mono(
                format!("TX {}   RX {}", stats.tx_frames, stats.rx_frames),
                11.,
                MUTED,
            ))
            .child(split(11.))
            .child(mono(
                format!("RTT {:.2} ms", stats.last_roundtrip_us as f64 / 1000.),
                11.,
                MUTED,
            ))
            .child(split(11.))
            .child(text(
                format!("丢弃 {losses}"),
                11.,
                if losses == 0 { MUTED } else { ALERT },
            ))
    }
}
