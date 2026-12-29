use crate::{GuideView, Intent, Layout, Panel, Studio, chrome::module_color, design::*, plate};
use g1_domain::{
    Action, Card, Drive, Guides, IdentifyMs, IntegrationMs, Level, Mode, Pin, PortRole, Side,
};
use g1_host::{RunSignal, ota::DevicePhase};
use g1_runtime::{Module, Package, Phase, Request};
use gpui::{prelude::*, *};

impl Studio {
    pub(super) fn inspector(&self, l: Layout, cx: &Context<Self>) -> Div {
        let base = col()
            .h_full()
            .w(px(l.right))
            .flex_none()
            .bg(rgb(SURFACE))
            .border_l_1()
            .border_color(rgb(LINE));
        if let Some(choice) = &self.source {
            return base.child(self.connection_editor(choice, cx));
        }
        let Some(m) = self.view.selected_module() else {
            return base.child(
                col()
                    .flex_1()
                    .items_center()
                    .justify_center()
                    .gap(px(14.))
                    .child(icon(Mark::Locate, 28., QUIET))
                    .child(text("等待选择模块", 13., MUTED)),
            );
        };
        let t = m.target;
        let online = self.view.online();
        let color = module_color(m, online);
        let locate = Action::Identify(IdentifyMs::try_from(1200).unwrap());
        let head = row()
            .w_full()
            .px(px(20.))
            .h(px(83.))
            .gap(px(12.))
            .flex_none()
            .child(
                col().gap(px(5.)).child(heavy(m.title(), 18., TEXT)).child(
                    row()
                        .gap(px(8.))
                        .child(mono(m.label(), 11., SUB))
                        .child(split(11.))
                        .child(dot(5., color))
                        .child(text(
                            if !online {
                                "离线"
                            } else {
                                m.values.state.map_or("未读", |v| v.value.label())
                            },
                            11.5,
                            color,
                        )),
                ),
            )
            .child(gap())
            .child(
                button(
                    cx,
                    "locate",
                    "定位",
                    Some(Mark::Locate),
                    Look::Normal,
                    Intent::Send(Request::Invoke(t, locate)),
                    self.view.control_enabled() && m.profile.supports(locate),
                )
                .h(px(30.)),
            );
        let mut tabs = row()
            .w_full()
            .h(px(40.))
            .flex_none()
            .px(px(20.))
            .gap(px(22.))
            .border_b_1()
            .border_color(rgb(LINE));
        for (index, (id, title)) in [
            (Panel::Controls, "操作"),
            (Panel::Ports, "连接与端点"),
            (Panel::Firmware, "固件升级"),
        ]
        .into_iter()
        .enumerate()
        {
            let current = self.panel == id;
            let active = current || (id == Panel::Firmware && self.view.update_busy());
            let base = row()
                .h_full()
                .justify_center()
                .px(px(3.))
                .border_b_2()
                .border_color(rgb(if current { ACCENT } else { SURFACE }))
                .child(heavy(title, 12.5, if active { ACCENT } else { MUTED }));
            tabs = tabs.child(
                clickable(cx, ("tab", index), base, Intent::Inspect(id), true)
                    .hover(|s| s.bg(rgb(CARD))),
            );
        }
        let form = match self.panel {
            Panel::Controls => self.controls(m, cx),
            Panel::Ports => self.ports(m),
            Panel::Firmware => self.firmware(m, cx),
        };
        base.child(head)
            .child(tabs)
            .child(
                col()
                    .id(format!("inspector-{}-{:?}", m.target.addr, self.panel))
                    .flex_1()
                    .overflow_y_scroll()
                    .child(col().flex_none().p(px(20.)).gap(px(16.)).child(form)),
            )
            .when(self.panel == Panel::Controls, |panel| {
                panel.child(self.module_actions(m, cx))
            })
    }
    fn controls(&self, m: &Module, cx: &Context<Self>) -> Div {
        let v = &m.values;
        let mut body = col()
            .gap(px(if m.profile.card == Card::Gpio {
                12.
            } else {
                18.
            }))
            .flex_none();
        if m.has_fault() {
            body = body.child(
                block()
                    .p(px(13.))
                    .gap(px(6.))
                    .child(heavy("故障锁存", 14., ALERT))
                    .child(hint("输出已禁用。请先核对故障输入与硬件停止状态。", SUB)),
            );
        }
        body = body.child(match m.profile.card {
            Card::Light => self.light(m, cx),
            Card::Gpio => self.gpio(m, cx),
            Card::Core => self.core(),
            Card::Empty if m.profile.slot_uid.is_some() => self.fixture(m, cx),
            Card::Empty => block()
                .p(px(16.))
                .gap(px(10.))
                .child(icon(Mark::Base, 22., MUTED))
                .child(heavy("未安装功能卡", 14., TEXT))
                .child(hint(
                    "当前没有可操作的功能卡端点。可查看底板身份、连接与升级能力。",
                    SUB,
                )),
            Card::Unknown => hint("未识别功能卡。请在连接与端点中查看设备描述。", AMBER),
        });
        let voltage = v.voltage_mv.filter(|r| !r.stale).map_or_else(
            || "—".into(),
            |v| format!("{:.2} V", v.value.0 as f32 / 1000.),
        );
        let current = v
            .current_ma
            .filter(|r| !r.stale)
            .map_or_else(|| "—".into(), |v| format!("{} mA", v.value.0));
        let faults = v
            .faults
            .map_or_else(|| "—".into(), |f| format!("0x{:08X}", f.value));
        let mut health = col()
            .gap(px(11.))
            .child(
                row()
                    .gap(px(7.))
                    .child(section("供电与状态"))
                    .child(gap())
                    .child(text(
                        if self.view.online() {
                            "最后读回"
                        } else {
                            "历史读数"
                        },
                        11.,
                        MUTED,
                    )),
            )
            .child(
                row()
                    .w_full()
                    .gap(px(9.))
                    .child(
                        block()
                            .flex_1()
                            .p(px(13.))
                            .gap(px(6.))
                            .child(text("输入电压", 11.5, MUTED))
                            .child(mono(voltage, 16., TEXT)),
                    )
                    .child(
                        block()
                            .flex_1()
                            .p(px(13.))
                            .gap(px(6.))
                            .child(text("输入电流", 11.5, MUTED))
                            .child(mono(current, 16., TEXT)),
                    ),
            )
            .child(
                row()
                    .w_full()
                    .child(text("故障位", 12., MUTED))
                    .child(gap())
                    .child(mono(faults, 12., if m.has_fault() { ALERT } else { SUB })),
            );
        if let Some(node) = self
            .view
            .topology
            .as_ref()
            .and_then(|top| top.node(m.target.addr))
        {
            let supply = if let Some(parent) = node.parent {
                format!("#{:02}", parent.get())
            } else {
                "CORE".into()
            };
            health = health.child(metric("路由上游", supply));
        }
        body.child(rule()).child(health)
    }
    fn fixture(&self, m: &Module, cx: &Context<Self>) -> Div {
        let body = block()
            .p(px(15.))
            .gap(px(11.))
            .child(icon(Mark::Io, 22., AMBER))
            .child(heavy("槽卡待启用", 14., TEXT))
            .child(metric(
                "槽卡类型",
                format!("0x{:04X}", m.profile.slot_profile),
            ));
        let Some(offer) = self.view.fixture.filter(|f| f.peer() == m.target) else {
            return body.child(hint(
                "仅开放诊断。核对两块板的 BID1 身份、台架固件、IO8 槽卡和串口 DTR 支持后再枚举。",
                SUB,
            ));
        };
        let ready = self.view.control_enabled()
            && self.view.modules.values().all(|m| {
                !m.has_fault()
                    && m.device_update
                        .is_some_and(|u| u.phase == DevicePhase::Idle)
            });
        body.child(mono(offer.slot().to_string(), 11., SUB))
            .child(hint(
                "仅限两板各自供电、硬件开关就绪的台架。申请后会启用槽卡。正常结束请点「撤回 RUN」。驱动中急停或失联可能触发硬件锁存。",
                AMBER,
            ))
            .child(button(
                cx,
                "enable-fixture",
                "申请台架 RUN",
                Some(Mark::Power),
                Look::Accent,
                Intent::Send(Request::EnableFixture(offer)),
                ready,
            ))
    }
    fn module_actions(&self, m: &Module, cx: &Context<Self>) -> Div {
        let active = self.view.run_signal == RunSignal::Requested;
        row()
            .w_full()
            .flex_none()
            .px(px(20.))
            .py(px(14.))
            .border_t_1()
            .border_color(rgb(LINE))
            .gap(px(10.))
            .child(
                button(
                    cx,
                    "read-one",
                    "读回",
                    Some(Mark::Read),
                    Look::Normal,
                    Intent::Send(Request::Read(m.target)),
                    self.view.online(),
                )
                .flex_1(),
            )
            .child(
                button(
                    cx,
                    "stop-one",
                    if active { "撤回 RUN" } else { "停止模块" },
                    Some(Mark::Stop),
                    Look::Danger,
                    if active {
                        Intent::Send(Request::Refresh)
                    } else {
                        Intent::Send(Request::Invoke(m.target, Action::Stop))
                    },
                    self.view.online(),
                )
                .flex_1(),
            )
    }
    fn core(&self) -> Div {
        let topology = self.view.topology.as_ref();
        let active = topology.map_or(0, |t| t.links().iter().filter(|e| e.active).count());
        let spare = topology.map_or(0, |t| t.links().iter().filter(|e| !e.active).count());
        let hops = topology.map_or(0, |t| t.nodes().map(|n| n.hops).max().unwrap_or_default());
        block()
            .p(px(16.))
            .gap(px(13.))
            .child(section("网络概况"))
            .child(metric(
                "已枚举模块",
                format!("{:02}", self.view.modules.len()),
            ))
            .child(metric("工作链路", format!("{active:02}")))
            .child(metric("备用链路", format!("{spare:02}")))
            .child(metric("最远路由", format!("{hops} hops")))
    }
    fn light(&self, m: &Module, cx: &Context<Self>) -> Div {
        let reading = m.values.illuminance_mlx;
        let value = reading.map_or_else(
            || "—".into(),
            |r| format!("{:.3}", f64::from(r.value.0) / 1000.),
        );
        let label = if self.view.channel.simulated() {
            "模拟采样"
        } else {
            reading.map_or("不可用", |r| r.source.label())
        };
        let color = if !self.view.online() || reading.is_none_or(|r| r.stale) {
            AMBER
        } else {
            ACCENT
        };
        let duration = m
            .values
            .exposure_ms
            .filter(|r| !r.stale)
            .map(|r| r.value.get());
        let selectable = self.view.io_enabled() && m.values.permits_control();
        let adjust = |id, glyph, delta: i16| {
            let ms = duration.and_then(|n| IntegrationMs::try_from((n as i16 + delta) as u16).ok());
            let act = ms.map(Action::SetIntegration);
            let intent = act.map_or(Intent::CancelArm, |a| {
                Intent::Send(Request::Invoke(m.target, a))
            });
            button(
                cx,
                id,
                "",
                Some(glyph),
                Look::Normal,
                intent,
                selectable && act.is_some_and(|a| m.profile.supports(a)),
            )
        };
        let age = reading
            .and_then(|r| r.age_us)
            .map_or_else(|| "—".into(), |n| format!("{n} µs"));
        let tick = reading
            .and_then(|r| r.tick_us)
            .map_or_else(|| "—".into(), |n| format!("{:.3} s", n as f64 / 1e6));
        let card = block()
            .p(px(17.))
            .gap(px(12.))
            .child(
                row()
                    .gap(px(7.))
                    .child(icon(Mark::Light, 17., color))
                    .child(text("环境照度", 12.5, SUB))
                    .child(gap())
                    .child(text(label, 11.5, MUTED)),
            )
            .child(
                row()
                    .items_baseline()
                    .gap(px(9.))
                    .child(mono(value, 37., color))
                    .child(mono("lx", 16., SUB)),
            )
            .child(rule())
            .child(
                row()
                    .gap(px(7.))
                    .child(icon(Mark::Clock, 13., MUTED))
                    .child(mono(tick, 11., SUB))
                    .child(gap())
                    .child(text("采样年龄", 11., MUTED))
                    .child(mono(age, 11., SUB)),
            );
        col().gap(px(16.)).child(card).child(
            row()
                .w_full()
                .gap(px(8.))
                .child(col().gap(px(3.)).child(section("积分时间")).child(text(
                    "10–100 ms",
                    11.,
                    MUTED,
                )))
                .child(gap())
                .child(adjust("exposure-minus", Mark::Minus, -10))
                .child(
                    mono(
                        duration.map_or_else(|| "—".into(), |v| format!("{v} ms")),
                        13.,
                        TEXT,
                    )
                    .w(px(61.))
                    .text_center(),
                )
                .child(adjust("exposure-plus", Mark::Plus, 10)),
        )
    }
    fn gpio(&self, m: &Module, cx: &Context<Self>) -> Div {
        let enabled = self.view.io_enabled() && m.values.permits_control();
        let t = m.target;
        let mut list =
            col()
                .gap(px(3.))
                .child(row().child(section("数字引脚")).child(gap()).child(text(
                    "开漏 · 最长 300 ms",
                    11.,
                    MUTED,
                )));
        for pin in Pin::all() {
            let pin_state = m.values.pins[pin.get() as usize];
            let level = pin_state.level.filter(|r| !r.stale).map(|r| r.value);
            let mode = pin_state.mode.filter(|r| !r.stale).map(|r| r.value);
            let label = match level {
                Some(Level::High) => "1",
                Some(Level::Low) => "0",
                None => "–",
            };
            let mut line = row()
                .w_full()
                .gap(px(5.))
                .h(px(26.))
                .flex_none()
                .child(mono(format!("D{}", pin.get()), 12., SUB).w(px(22.)))
                .child(
                    mono(
                        label,
                        12.,
                        if level == Some(Level::Low) {
                            ORANGE
                        } else {
                            ACCENT
                        },
                    )
                    .w(px(13.)),
                );
            let choices = [
                ("高阻", Mode::HighImpedance),
                ("输入", Mode::Input),
                ("释放", Mode::OpenDrain),
            ];
            for (i, (title, value)) in choices.into_iter().enumerate() {
                let action = if value == Mode::OpenDrain && mode == Some(Mode::OpenDrain) {
                    Action::SetDrive(pin, Drive::Release)
                } else {
                    Action::SetMode(pin, value)
                };
                let active =
                    mode == Some(value) && !(value == Mode::OpenDrain && level == Some(Level::Low));
                let style = row()
                    .justify_center()
                    .h(px(25.))
                    .flex_1()
                    .rounded(px(4.))
                    .bg(rgb(if active { SELECT } else { CARD }))
                    .child(text(title, 11.5, if active { ACCENT } else { SUB }));
                let control = clickable(
                    cx,
                    ("mode", usize::from(pin.get()) * 3 + i),
                    style,
                    Intent::Send(Request::Invoke(t, action)),
                    enabled && m.profile.supports(action),
                );
                line = line.child(control.hover(|s| s.bg(rgb(HOVER))));
            }
            let active = mode == Some(Mode::OpenDrain) && level == Some(Level::Low);
            let low = row()
                .justify_center()
                .h(px(25.))
                .flex_1()
                .rounded(px(4.))
                .bg(rgb(if active { 0x593626 } else { CARD }))
                .child(text("拉低", 11.5, ORANGE));
            line = line.child(
                clickable(
                    cx,
                    ("arm", usize::from(pin.get())),
                    low,
                    Intent::Arm(t, pin),
                    enabled
                        && m.profile.supports(Action::SetDrive(pin, Drive::PullLow))
                        && m.profile.supports(Action::SetMode(pin, Mode::OpenDrain)),
                )
                .hover(|s| s.bg(rgb(0x503029))),
            );
            list = list.child(line);
            if self.armed == Some((t, pin)) {
                list = list.child(
                    row()
                        .flex_none()
                        .gap(px(6.))
                        .child(text(format!("拉低 D{}？", pin.get()), 12., ORANGE))
                        .child(gap())
                        .child(button(
                            cx,
                            "cancel-low",
                            "取消",
                            None,
                            Look::Quiet,
                            Intent::CancelArm,
                            true,
                        ))
                        .child(button(
                            cx,
                            "confirm-low",
                            "确认拉低",
                            None,
                            Look::Danger,
                            Intent::Send(Request::PullLow(t, pin)),
                            enabled,
                        )),
                );
            }
        }
        let current = m
            .values
            .guides
            .filter(|v| !v.stale && self.view.online())
            .map(|v| v.value);
        let mask = current.unwrap_or(Guides::OFF);
        let in_guide = self.guides != GuideView::Topology;
        let led = enabled && m.profile.supports(Action::SetGuides(mask));
        let lamps = col()
            .gap(px(10.))
            .child(
                row()
                    .child(section("面包板指引灯"))
                    .child(gap())
                    .child(mono(
                        current.map_or_else(
                            || "— / 60".into(),
                            |g| format!("{} / 60", g.get().count_ones()),
                        ),
                        12.,
                        SUB,
                    )),
            )
            .child(
                row()
                    .gap(px(8.))
                    .child(
                        button(
                            cx,
                            "guide-layout",
                            if in_guide {
                                "返回拓扑"
                            } else {
                                "编辑灯位"
                            },
                            Some(Mark::Guides),
                            Look::Normal,
                            Intent::Guides(if in_guide {
                                GuideView::Topology
                            } else {
                                GuideView::Manual
                            }),
                            true,
                        )
                        .flex_1(),
                    )
                    .child(button(
                        cx,
                        "guide-off",
                        "全部熄灭",
                        None,
                        Look::Quiet,
                        Intent::Send(Request::Invoke(t, Action::SetGuides(Guides::OFF))),
                        led && current != Some(Guides::OFF),
                    )),
            );
        col().gap(px(14.)).child(list).child(rule()).child(lamps)
    }
    fn ports(&self, m: &Module) -> Div {
        let t = m.target;
        let mut body = col().gap(px(13.)).child(section("四边连接"));
        if let Some(top) = &self.view.topology {
            for (index, s) in Side::ALL.into_iter().enumerate() {
                let adjacent = top.adjacent(t.addr, s);
                let (role, color) = match adjacent.map(|(_, r)| r) {
                    None => ("未连接", QUIET),
                    Some(PortRole::Parent) => ("上游链路", ACCENT),
                    Some(PortRole::Child) => ("下游链路", GOOD),
                    Some(PortRole::Spare) => ("备用链路", SUB),
                };
                let peer = adjacent
                    .and_then(|(a, _)| self.view.modules.get(&a))
                    .map_or_else(|| "—".into(), Module::label);
                body = body.child(
                    row()
                        .gap(px(9.))
                        .child(mono(plate::direction(s), 12., TEXT))
                        .child(text(s.label(), 12., MUTED))
                        .child(split(12.))
                        .child(mono(peer, 12., SUB))
                        .child(gap())
                        .child(text(role, 12., color)),
                );
                let rail = m.values.rails[index];
                for (name, voltage, current) in [
                    ("MAIN", rail.main_mv, rail.main_ua),
                    ("AUX", rail.aux_mv, rail.aux_ua),
                ] {
                    if voltage.is_some() || current.is_some() {
                        let mv = voltage
                            .filter(|r| !r.stale)
                            .map_or_else(|| "—".into(), |r| r.value.0.to_string());
                        let ua = current
                            .filter(|r| !r.stale)
                            .map_or_else(|| "—".into(), |r| r.value.0.to_string());
                        body = body.child(metric(name, format!("{mv} mV   {ua} µA")));
                    }
                }
            }
            if let Some(path) = top.route(t.addr) {
                let path = path
                    .iter()
                    .map(|addr| format!("#{:02}", addr.get()))
                    .collect::<Vec<_>>()
                    .join(" → ");
                body = body.child(metric("工作路由", path));
            }
        }
        body = body
            .child(rule())
            .child(section("实例身份"))
            .child(metric(
                "短地址 / 绑定代次",
                format!("#{:02} / {}", t.addr.get(), t.binding.get()),
            ))
            .child(metric(
                "会话 / 拓扑版本",
                format!(
                    "{} / {}",
                    t.generation.session.get(),
                    t.generation.topology_rev.get()
                ),
            ))
            .child(metric("能力版本", format!("r{}", m.profile.caps_rev.get())))
            .child(
                col()
                    .gap(px(4.))
                    .child(text("底板 UID", 12., MUTED))
                    .child(mono(t.uid.to_string(), 11.5, SUB)),
            );
        if let Some(card) = m.profile.card_uid {
            body = body.child(
                col()
                    .gap(px(4.))
                    .child(text("功能卡 UID", 12., MUTED))
                    .child(mono(card.to_string(), 11.5, SUB)),
            );
        }
        body = body.child(rule()).child(section("端点描述"));
        for ep in &m.profile.endpoints {
            let details = if ep.available {
                format!(
                    "{} 属性  ·  {} 命令",
                    ep.properties.len(),
                    ep.commands.len()
                )
            } else {
                "不可用".into()
            };
            body = body.child(
                row()
                    .gap(px(9.))
                    .child(mono(format!("{:03}", ep.id), 11., MUTED))
                    .child(
                        mono(
                            ep.name.clone(),
                            12.,
                            if ep.available { TEXT } else { QUIET },
                        )
                        .truncate(),
                    )
                    .child(gap())
                    .child(text(details, 11.5, MUTED)),
            );
        }
        body
    }
    fn firmware(&self, m: &Module, cx: &Context<Self>) -> Div {
        let target = m.target;
        let online = self.view.online();
        let trusted = self.view.public_key.is_some();
        let available = m.profile.ota && m.profile.compatible();
        let hardware = String::from_utf8(m.profile.board_id.to_le_bytes().to_vec())
            .ok()
            .filter(|v| v.bytes().all(|c| c.is_ascii_graphic()))
            .unwrap_or_else(|| format!("{:08X}", m.profile.board_id));
        let mut body = col()
            .gap(px(14.))
            .child(
                row()
                    .gap(px(9.))
                    .child(icon(Mark::Core, 16., ACCENT))
                    .child(section("设备固件"))
                    .child(gap())
                    .child(mono(format!("v{}", m.profile.firmware), 15., TEXT)),
            )
            .child(metric("硬件标识", hardware));
        if let Some(status) = m.device_update {
            body = body.child(metric("已确认版本", format!("v{}", status.confirmed)));
        }
        if !available {
            return body.child(hint(
                "此实例没有声明可用的 OTA 能力。请检查设备是否已配置受信发布公钥。",
                AMBER,
            ));
        }
        // A disconnected TTY has no DTR state. Keep the read-only recovery
        // and failure report on screen while the original UID is offline.
        let job = self
            .view
            .update
            .as_ref()
            .filter(|u| u.target == target || (!online && u.target.uid == target.uid));
        if !self.view.run_signal.allows_ota() && (online || job.is_none()) {
            return body.child(hint(
                if self.view.run_signal == RunSignal::Requested {
                    "请先在「操作」页点击「撤回 RUN」，待子板确认停止后再选择签名固件。"
                } else {
                    "当前串口不支持 DTR 控制，只能诊断和停止。"
                },
                AMBER,
            ));
        }
        if let Some(key) = &self.view.public_key {
            body = body.child(metric(
                if self.view.demo_enabled {
                    "临时模拟公钥"
                } else {
                    "受信公钥"
                },
                format!("{}…{}", &key[..12], &key[56..]),
            ));
        }
        body = body.child(rule());
        if job.is_none() {
            let mut choose = block()
                .p(px(15.))
                .gap(px(13.))
                .child(icon(Mark::File, 23., MUTED))
                .child(section("选择签名固件"));
            if self.view.demo_enabled {
                choose = choose
                    .child(hint(
                        "当前为离线模拟。示例包由本次启动生成的临时密钥签名，仅写入模拟存储。",
                        SUB,
                    ))
                    .child(button(
                        cx,
                        "demo-package",
                        "载入示例包",
                        Some(Mark::File),
                        Look::Accent,
                        Intent::Send(Request::Prepare(target, Package::Demo)),
                        online,
                    ));
            } else if trusted {
                choose=choose.child(hint("选取 .g1up 文件。发送前将校验目标板、版本、长度、SHA-256 摘要与 Ed25519 签名。",SUB))
                    .child(button(cx,"pick-package","选择 .g1up 文件",Some(Mark::File),Look::Accent,Intent::Pick(target),online));
            }
            if !trusted || self.view.demo_enabled {
                choose = choose.child(hint(
                    "使用外部签名包时，请先在顶部连接设置中选择受信公钥。",
                    MUTED,
                ));
            }
            body = body.child(choose);
            if let Some(device) = m.device_update
                && device.phase != DevicePhase::Idle
            {
                body = body.child(hint(
                    format!(
                        "检测到候选 v{}，恢复时请重新选择原签名包。",
                        device.candidate
                    ),
                    AMBER,
                ));
                if device.phase != DevicePhase::Trial {
                    body = body.child(button(
                        cx,
                        "abort-orphan",
                        "中止既有候选",
                        Some(Mark::Close),
                        Look::Danger,
                        Intent::Send(Request::Abort(target)),
                        online,
                    ));
                }
            }
            return body;
        }
        let u = job.unwrap();
        let pct = u.acknowledged as f32 / u.bytes.max(1) as f32;
        let color = match u.phase {
            Phase::Failed => ALERT,
            Phase::Paused | Phase::RolledBack | Phase::Aborted => AMBER,
            Phase::Confirmed => GOOD,
            _ => ACCENT,
        };
        let card = block()
            .p(px(15.))
            .gap(px(12.))
            .child(
                row()
                    .gap(px(8.))
                    .child(icon(Mark::File, 17., SUB))
                    .child(heavy(u.filename.clone(), 13., TEXT).truncate()),
            )
            .child(metric("目标版本", format!("v{} → v{}", u.prior, u.version)))
            .child(metric(
                "SHA-256",
                format!("{}…{}", &u.sha256[..10], &u.sha256[54..]),
            ))
            .child(rule())
            .child(
                row()
                    .child(heavy(u.phase.label(), 13., color))
                    .child(gap())
                    .child(mono(format!("{:.0}%", pct * 100.), 12., color)),
            )
            .child(
                div()
                    .w_full()
                    .h(px(6.))
                    .rounded_full()
                    .bg(rgb(EDGE))
                    .overflow_hidden()
                    .child(
                        div()
                            .w(relative(pct.clamp(0., 1.)))
                            .h_full()
                            .rounded_full()
                            .bg(rgb(color)),
                    ),
            )
            .child(mono(
                format!("{} / {} B", u.acknowledged, u.bytes),
                11.,
                SUB,
            ));
        body = body.child(card);
        if let Some(error) = &u.issue {
            body = body.child(hint(error.clone(), ALERT));
        }
        let btn = |id, title, mark, look, request| {
            button(
                cx,
                id,
                title,
                Some(mark),
                look,
                Intent::Send(request),
                online,
            )
        };
        let abort = || {
            btn(
                "abort-ota",
                "中止",
                Mark::Close,
                Look::Danger,
                Request::Abort(target),
            )
        };
        let controls = match u.phase {
            Phase::Verified => {
                let resume = m
                    .device_update
                    .is_some_and(|s| s.phase != DevicePhase::Idle);
                col()
                    .gap(px(12.))
                    .child(hint(
                        if resume {
                            "恢复时将核对设备候选包的完整签名清单。"
                        } else {
                            "开始后会先停止此模块的驱动。写入和校验完成后，需要单独启动试运行。"
                        },
                        SUB,
                    ))
                    .child(btn(
                        "write-ota",
                        if resume {
                            "核对并恢复升级"
                        } else {
                            "开始传输"
                        },
                        Mark::Upload,
                        Look::Accent,
                        Request::Transfer(target),
                    ))
                    .child(btn(
                        "remove-package",
                        "移除包",
                        Mark::Close,
                        Look::Quiet,
                        Request::Dismiss(target),
                    ))
            }
            Phase::Writing => col()
                .gap(px(12.))
                .child(hint("进度按设备已确认的字节计算。", SUB))
                .child(
                    row()
                        .gap(px(9.))
                        .child(
                            btn(
                                "pause-ota",
                                "暂停",
                                Mark::Pause,
                                Look::Normal,
                                Request::Pause(target),
                            )
                            .flex_1(),
                        )
                        .child(abort().flex_1()),
                ),
            Phase::Paused => col()
                .gap(px(12.))
                .child(btn(
                    "resume-ota",
                    "继续传输",
                    Mark::Play,
                    Look::Accent,
                    Request::Transfer(target),
                ))
                .child(abort()),
            Phase::Ready => col()
                .gap(px(12.))
                .child(hint(
                    "映像已封存。试运行后请在设备倒计时结束前确认，否则设备将回滚。",
                    SUB,
                ))
                .child(btn(
                    "boot-ota",
                    "重启并试运行",
                    Mark::Play,
                    Look::Accent,
                    Request::Boot(target),
                ))
                .child(abort()),
            Phase::Rebooting => col().child(hint(
                "正在重新枚举并比对 UID、启动实例与运行版本。不会重复发送重启。",
                AMBER,
            )),
            Phase::Trial => col()
                .gap(px(12.))
                .child(hint(
                    "已读回新启动实例。固件在 30 秒内未获确认会自动回滚。",
                    AMBER,
                ))
                .child(btn(
                    "confirm-ota",
                    "确认新版本",
                    Mark::Check,
                    Look::Accent,
                    Request::Confirm(target),
                ))
                .child(btn(
                    "rollback-ota",
                    "回滚到稳定版本",
                    Mark::Undo,
                    Look::Normal,
                    Request::Rollback(target),
                )),
            _ => col().child(btn(
                "dismiss-ota",
                "返回选包",
                Mark::Back,
                Look::Normal,
                Request::Dismiss(target),
            )),
        };
        body.child(controls)
    }
}
