//! Connection editor. Scanning only enumerates names. The transport is opened
//! by an explicit Apply command on the worker. Key files are never auto-trusted.
use crate::{Channel, Config, GuideView, Intent, Request, Studio, design::*};
use gpui::{prelude::*, *};
use std::path::PathBuf;

pub(super) struct Choice {
    draft: Config,
    ports: Option<Result<Vec<PathBuf>, String>>,
}
#[derive(Clone)]
pub(super) enum Change {
    Toggle,
    Rescan,
    Simulation,
    Serial(PathBuf),
    PickKey,
    ClearKey,
    Apply,
}
impl Studio {
    pub(super) fn change_source(&mut self, change: Change, cx: &mut Context<Self>) {
        if matches!(change, Change::Toggle) {
            if self.source.take().is_some() {
                return;
            }
            if self.view.update_busy() {
                return;
            }
            self.source = Some(Choice {
                draft: Config {
                    channel: self.view.channel.clone(),
                    public_key: self.view.key_file.clone(),
                },
                ports: None,
            });
            self.guides = GuideView::Topology;
        }
        let Some(choice) = &mut self.source else {
            return;
        };
        match change {
            Change::Toggle | Change::Rescan => {
                self.scan_id = self.scan_id.wrapping_add(1);
                let scan = self.scan_id;
                choice.ports = None;
                let lookup = cx
                    .background_executor()
                    .spawn(async { g1_runtime::available_ports().map_err(|e| e.to_string()) });
                cx.spawn(async move |this, cx| {
                    let result = lookup.await;
                    let _ = this.update(cx, |s, cx| {
                        if s.scan_id == scan
                            && let Some(choice) = &mut s.source
                        {
                            choice.ports = Some(result);
                            cx.notify();
                        }
                    });
                })
                .detach();
            }
            Change::PickKey => {
                let picker = cx.prompt_for_paths(PathPromptOptions {
                    files: true,
                    directories: false,
                    multiple: false,
                    prompt: Some("选择受信发布公钥".into()),
                });
                let origin = self.scan_id;
                cx.spawn(async move |this, cx| {
                    let result = picker.await;
                    let _ = this.update(cx, |s, cx| {
                        if s.scan_id != origin {
                            return;
                        }
                        match result {
                            Ok(Ok(Some(files))) => {
                                if let Some(choice) = &mut s.source {
                                    choice.draft.public_key = files.into_iter().next();
                                }
                            }
                            Ok(Ok(None)) => {}
                            Ok(Err(e)) => s.prompt_error = Some(e.to_string()),
                            Err(_) => s.prompt_error = Some("文件选择器已断开".into()),
                        }
                        cx.notify();
                    });
                })
                .detach();
            }
            Change::ClearKey => choice.draft.public_key = None,
            Change::Serial(path) => {
                let baud = match self.view.channel {
                    Channel::Serial { baud, .. } => baud,
                    _ => 1_000_000,
                };
                choice.draft.channel = Channel::Serial { path, baud };
            }
            Change::Simulation => choice.draft.channel = Channel::Simulation,
            Change::Apply => {
                if self.view.update_busy() {
                    return;
                }
                let config = choice.draft.clone();
                self.send(Request::Switch(config));
                if self.prompt_error.is_none() {
                    self.source = None;
                    self.panel = crate::Panel::Controls;
                }
            }
        }
    }
    pub(super) fn connection_editor(&self, choice: &Choice, cx: &Context<Self>) -> Div {
        let sim = choice.draft.channel.simulated();
        let item = |id, title: String, glyph, checked: bool, change| {
            let base = row()
                .w_full()
                .px(px(11.))
                .h(px(40.))
                .flex_none()
                .gap(px(9.))
                .rounded(px(6.))
                .bg(rgb(if checked { SELECT } else { CARD }))
                .border_1()
                .border_color(rgb(if checked { STROKE } else { LINE }))
                .child(icon(glyph, 16., if checked { ACCENT } else { SUB }))
                .child(
                    text(title, 12., if checked { ACCENT } else { TEXT })
                        .truncate()
                        .flex_1(),
                )
                .when(checked, |r| r.child(icon(Mark::Check, 15., ACCENT)));
            clickable(cx, ("source-item", id), base, Intent::Source(change), true)
                .hover(|s| s.border_color(rgb(MUTED)))
        };
        let mut list = col()
            .id("available-serial-ports")
            .overflow_y_scroll()
            .gap(px(5.))
            .max_h(px(166.));
        list = match &choice.ports {
            None => list.child(text("正在读取串口列表…", 12., MUTED)),
            Some(Err(message)) => list.child(hint(message.clone(), ALERT)),
            Some(Ok(paths)) if paths.is_empty() => {
                list.child(hint("未发现串口。接入 Core HOST 接口后请刷新。", MUTED))
            }
            Some(Ok(paths)) => {
                for (i, p) in paths.iter().enumerate() {
                    let selected =
                        matches!(&choice.draft.channel,Channel::Serial{path,..} if path==p);
                    list = list.child(item(
                        i + 1,
                        p.display().to_string(),
                        Mark::Usb,
                        selected,
                        Change::Serial(p.clone()),
                    ));
                }
                list
            }
        };
        let mut source = col()
            .gap(px(13.))
            .flex_none()
            .child(section("数据来源"))
            .child(item(
                0,
                "离线模拟 · 四节点".into(),
                Mark::Core,
                sim,
                Change::Simulation,
            ))
            .child(
                row()
                    .justify_between()
                    .child(text("USB 串口", 12., MUTED))
                    .child(
                        button(
                            cx,
                            "rescan",
                            "刷新",
                            Some(Mark::Refresh),
                            Look::Quiet,
                            Intent::Source(Change::Rescan),
                            choice.ports.is_some(),
                        )
                        .h(px(26.)),
                    ),
            )
            .child(list)
            .child(hint(
                "请只选择 Core 的 HOST 口。刷新列表不会打开设备。",
                SUB,
            ))
            .child(rule())
            .child(section("受信发布公钥"));
        if let Some(key) = &choice.draft.public_key {
            source = source.child(
                row()
                    .w_full()
                    .gap(px(9.))
                    .child(icon(Mark::File, 16., SUB))
                    .child(
                        text(
                            key.file_name()
                                .unwrap_or_default()
                                .to_string_lossy()
                                .into_owned(),
                            12.5,
                            TEXT,
                        )
                        .truncate()
                        .flex_1(),
                    )
                    .child(button(
                        cx,
                        "clear-key",
                        "移除",
                        None,
                        Look::Quiet,
                        Intent::Source(Change::ClearKey),
                        true,
                    )),
            );
        } else {
            source = source.child(hint(
                if sim {
                    "未选公钥时，仅可使用本次模拟生成的示例固件。"
                } else {
                    "不指定公钥也可连接，升级功能将不可用。"
                },
                MUTED,
            ));
        }
        source = source
            .child(button(
                cx,
                "pick-key",
                "选择公钥文件",
                Some(Mark::File),
                Look::Normal,
                Intent::Source(Change::PickKey),
                true,
            ))
            .child(hint(
                "支持 32 字节原始值或 64 位十六进制文本。请勿选择私钥文件。",
                MUTED,
            ));
        col()
            .size_full()
            .child(
                row()
                    .h(px(67.))
                    .flex_none()
                    .px(px(20.))
                    .justify_between()
                    .border_b_1()
                    .border_color(rgb(LINE))
                    .child(heavy("连接设置", 17., TEXT))
                    .child(button(
                        cx,
                        "close-source",
                        "关闭",
                        Some(Mark::Close),
                        Look::Quiet,
                        Intent::Source(Change::Toggle),
                        true,
                    )),
            )
            .child(
                col()
                    .id("connection-editor")
                    .overflow_y_scroll()
                    .p(px(20.))
                    .flex_1()
                    .child(source),
            )
            .child(
                col()
                    .gap(px(11.))
                    .p(px(18.))
                    .flex_none()
                    .border_t_1()
                    .border_color(rgb(LINE))
                    .child(hint("开始新会话会清空当前模拟数据与事件记录。", SUB))
                    .child(button(
                        cx,
                        "switch-source",
                        if sim {
                            "开始新模拟"
                        } else {
                            "连接所选串口"
                        },
                        Some(if sim { Mark::Play } else { Mark::Usb }),
                        Look::Accent,
                        Intent::Source(Change::Apply),
                        !self.view.update_busy(),
                    )),
            )
    }
}
