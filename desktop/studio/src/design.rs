//! Native GPUI layout primitives and line icons.
use super::{Intent, Studio};
use g1_domain::Card;
use gpui::{prelude::*, *};

pub const INK: u32 = 0x111519;
pub const CANVAS: u32 = 0x11161a;
pub const SURFACE: u32 = 0x191e23;
pub const RAIL: u32 = 0x181d21;
pub const CARD: u32 = 0x21272d;
pub const HOVER: u32 = 0x2a333b;
pub const LINE: u32 = 0x30373f;
pub const EDGE: u32 = 0x3a444d;
pub const TEXT: u32 = 0xe9edef;
pub const SUB: u32 = 0xaeb9c2;
pub const MUTED: u32 = 0x8996a1;
pub const QUIET: u32 = 0x687682;
pub const ACCENT: u32 = 0x6bdddb;
pub const SELECT: u32 = 0x1b383c;
pub const STROKE: u32 = 0x315658;
pub const GOOD: u32 = 0x7ad8a7;
pub const AMBER: u32 = 0xeaba74;
pub const ORANGE: u32 = 0xff8858;
pub const ALERT: u32 = 0xff846f;

pub fn row() -> Div {
    div().flex().flex_row().items_center().min_w_0()
}
pub fn col() -> Div {
    div().flex().flex_col().min_w_0().min_h_0()
}
pub fn gap() -> Div {
    div().flex_1()
}
pub fn rule() -> Div {
    div().w_full().h(px(1.)).flex_none().bg(rgb(LINE))
}
pub fn split(h: f32) -> Div {
    div().w(px(1.)).h(px(h)).flex_none().bg(rgb(LINE))
}
pub fn text(s: impl Into<SharedString>, sz: f32, color: u32) -> Div {
    let s = s.into();
    div()
        .text_size(px(sz))
        .line_height(px((sz * 1.45).round()))
        .text_color(rgb(color))
        .whitespace_nowrap()
        .child(s)
}
pub fn mono(s: impl Into<SharedString>, sz: f32, color: u32) -> Div {
    text(s, sz, color).font_family("Menlo")
}
pub fn heavy(s: impl Into<SharedString>, sz: f32, color: u32) -> Div {
    text(s, sz, color).font_weight(FontWeight::SEMIBOLD)
}
pub fn hint(s: impl Into<SharedString>, color: u32) -> Div {
    let s = s.into();
    div()
        .text_size(px(12.))
        .line_height(px(19.))
        .text_color(rgb(color))
        .child(s)
}
pub fn dot(d: f32, color: u32) -> Div {
    div().flex_none().size(px(d)).rounded_full().bg(rgb(color))
}
pub fn block() -> Div {
    col()
        .rounded(px(9.))
        .border_1()
        .border_color(rgb(LINE))
        .bg(rgb(CARD))
}
pub fn metric(label: &'static str, value: impl Into<SharedString>) -> Div {
    row()
        .w_full()
        .justify_between()
        .gap(px(10.))
        .child(text(label, 12., MUTED))
        .child(mono(value, 12., TEXT).truncate())
}
pub fn section(title: &'static str) -> Div {
    heavy(title, 13., TEXT).flex_none()
}

#[derive(Clone, Copy)]
pub enum Mark {
    Logo,
    Core,
    Io,
    Base,
    Light,
    Refresh,
    Stop,
    Locate,
    Power,
    Topology,
    Console,
    File,
    Read,
    Plus,
    Minus,
    Play,
    Pause,
    Check,
    Undo,
    Close,
    Usb,
    Guides,
    Back,
    Right,
    Down,
    Up,
    Clock,
    Alert,
    Upload,
    Chevron,
}
impl Mark {
    pub fn card(card: Card) -> Self {
        match card {
            Card::Core => Self::Core,
            Card::Gpio => Self::Io,
            Card::Light => Self::Light,
            _ => Self::Base,
        }
    }
    fn paths(self) -> &'static str {
        match self {
            Self::Logo => {
                r#"<path stroke-width="2.6" d="M2.4 12 5.6 6M6.2 15.5 12.6 3.6M10.7 18.9 18 5.4M16.1 20.2 22 9.4"/>"#
            }
            Self::Core => {
                r#"<rect x="5" y="5" width="14" height="14" rx="3"/><rect x="9" y="9" width="6" height="6" rx="1"/><path d="M9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3"/>"#
            }
            Self::Io => {
                r#"<rect x="2" y="5" width="20" height="14" rx="3"/><path stroke-width="2.4" d="M6.5 9.2v.1m3.6-.1v.1m3.7-.1v.1m3.7-.1v.1m-11 5.4v.1m3.6-.1v.1m3.7-.1v.1m3.7-.1v.1"/>"#
            }
            Self::Base => r#"<path d="m12 3 10 5-10 5L2 8Zm-10 9 10 5 10-5M2 16l10 5 10-5"/>"#,
            Self::Light => {
                r#"<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"/>"#
            }
            Self::Refresh => r#"<path d="M20 9H15m5-5v5a8.5 8.5 0 1 0 .1 6"/>"#,
            Self::Stop => {
                r#"<rect x="3" y="3" width="18" height="18" rx="5"/><rect x="8" y="8" width="8" height="8" rx="1" fill="black" stroke="none"/>"#
            }
            Self::Locate => {
                r#"<circle cx="12" cy="12" r="7"/><circle cx="12" cy="12" r="2.5"/><path d="M12 2v3m0 14v3M2 12h3m14 0h3"/>"#
            }
            Self::Power => r#"<path d="M14 2 4 14h7l-1 8 10-12h-7Z"/>"#,
            Self::Topology => {
                r#"<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>"#
            }
            Self::Console => r#"<path d="m4 6 6 6-6 6m8 0h8"/>"#,
            Self::File => r#"<path d="M6 3h8l5 5v13H6zM14 3v6h5M9 13h7m-7 4h5"/>"#,
            Self::Read => r#"<path d="M2 12h5l3-8 4 16 3-8h5"/>"#,
            Self::Plus => r#"<path d="M5 12h14M12 5v14"/>"#,
            Self::Minus => r#"<path d="M5 12h14"/>"#,
            Self::Play => r#"<path d="m7 4 13 8-13 8Z"/>"#,
            Self::Pause => r#"<path stroke-width="3.5" d="M8 5v14m8-14v14"/>"#,
            Self::Check => r#"<path d="m4 13 5 5L20 6"/>"#,
            Self::Undo => r#"<path d="M9 5 3 11l6 6M3 11h11a6 6 0 0 1 6 6v2"/>"#,
            Self::Close => r#"<path d="m5 5 14 14M5 19 19 5"/>"#,
            Self::Usb => {
                r#"<path d="M12 20V4m-3 2 3-4 3 4M5 9v4l7 4m7-8v2l-7 3"/><circle cx="5" cy="8" r="1.4"/><rect x="17.5" y="6" width="3" height="3"/><circle cx="12" cy="20" r="1.5"/>"#
            }
            Self::Guides => {
                r#"<rect x="2" y="5" width="20" height="14" rx="3"/><path d="M6 9h2m3 0h2m3 0h2M6 15h2m3 0h2m3 0h2"/>"#
            }
            Self::Back => r#"<path d="M20 12H4m6-6-6 6 6 6"/>"#,
            Self::Right => r#"<path d="M5 12h14m-6-6 6 6-6 6"/>"#,
            Self::Down => r#"<path d="M12 5v14m-6-6 6 6 6-6"/>"#,
            Self::Chevron => r#"<path d="m6 9 6 6 6-6"/>"#,
            Self::Up => r#"<path d="M12 19V5m-6 6 6-6 6 6"/>"#,
            Self::Clock => r#"<circle cx="12" cy="12" r="9"/><path d="M12 7v6l4 2"/>"#,
            Self::Alert => r#"<path d="m12 3 10 17H2ZM12 9v4m0 3v.2"/>"#,
            Self::Upload => r#"<path d="M12 16V3m-5 5 5-5 5 5M4 15v5h16v-5"/>"#,
        }
    }
}
pub fn icon(mark: Mark, d: f32, color: u32) -> Svg {
    let raw = format!(
        r#"<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="black" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round">{}</svg>"#,
        mark.paths()
    );
    svg()
        .data(raw.as_bytes())
        .size(px(d))
        .flex_none()
        .text_color(rgb(color))
}

pub fn clickable(
    cx: &Context<Studio>,
    id: impl Into<ElementId>,
    base: Div,
    intent: Intent,
    enabled: bool,
) -> Stateful<Div> {
    let base = base.id(id);
    if !enabled {
        return base.opacity(0.42);
    }
    base.cursor_pointer()
        .active(|style| style.opacity(0.72))
        .on_click(cx.listener(move |this, _, window, cx| {
            cx.stop_propagation();
            this.act(intent.clone(), window, cx);
        }))
}

#[derive(Clone, Copy)]
pub enum Look {
    Normal,
    Accent,
    Stop,
    Danger,
    Quiet,
}
pub fn button(
    cx: &Context<Studio>,
    id: impl Into<ElementId>,
    title: &'static str,
    glyph: Option<Mark>,
    look: Look,
    intent: Intent,
    enabled: bool,
) -> Stateful<Div> {
    let (bg, fg, edge, hover) = match look {
        Look::Normal => (CARD, TEXT, EDGE, HOVER),
        Look::Accent => (ACCENT, INK, ACCENT, 0x91efed),
        Look::Stop => (ORANGE, INK, ORANGE, 0xffa380),
        Look::Danger => (0x382926, ORANGE, 0x664335, 0x523229),
        Look::Quiet => (SURFACE, SUB, LINE, CARD),
    };
    let base = row()
        .justify_center()
        .gap(px(7.))
        .flex_none()
        .rounded(px(7.))
        .h(px(32.))
        .px(px(if title.is_empty() { 8. } else { 12. }))
        .bg(rgb(bg))
        .border_1()
        .border_color(rgb(edge))
        .when_some(glyph, |this, g| this.child(icon(g, 15., fg)))
        .when(!title.is_empty(), |this| this.child(heavy(title, 12.5, fg)));
    clickable(cx, id, base, intent, enabled).when(enabled, |b| b.hover(move |s| s.bg(rgb(hover))))
}
