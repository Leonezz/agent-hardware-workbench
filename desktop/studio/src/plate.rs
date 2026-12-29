//! Orthographic 1U faceplates. Coordinates in mm share the rear-left datum
//! with mechanical/interface.json. Core and I/O have real cutouts. The empty
//! carrier and light sensor use schematic symbols for their simulated cards.
use g1_domain::placement::{DevKitC, Rows, UsbEnd};
use g1_domain::{Card, Guides, Side};
use gpui::{prelude::*, *};

pub const BODY: f32 = 106.;
pub const FIRST: f32 = 16.17;
pub const PITCH: f32 = 2.54;
pub const LED_ROWS: [f32; 2] = [25.5, 88.5];
const SHELL: u32 = 0x50595d;
const ETCH: u32 = 0x899493;
const BOARD: u32 = 0xf4f3ee;

pub fn gradient(angle: f32, from: u32, to: u32) -> Background {
    linear_gradient(
        angle,
        linear_color_stop(rgb(from), 0.),
        linear_color_stop(rgb(to), 1.),
    )
}
struct Plate<'a> {
    window: &'a mut Window,
    origin: Point<Pixels>,
    k: f32,
}
impl Plate<'_> {
    fn rect(&mut self, b: [f32; 4], r: f32, bg: impl Into<Background>) {
        let [x, y, w, h] = b;
        let start = self.origin + point(px(self.k * x), px(self.k * y));
        let size = size(px(self.k * w), px(self.k * h));
        self.window.paint_quad(
            fill(
                Bounds {
                    origin: start,
                    size,
                },
                bg,
            )
            .corner_radii(px(self.k * r)),
        );
    }
    fn dot(&mut self, x: f32, y: f32, d: f32, c: u32) {
        self.rect([x - d / 2., y - d / 2., d, d], d / 2., rgb(c));
    }
    fn housing(&mut self) {
        self.rect([0., 1.9, 106., 106.], 8.5, gradient(180., 0x8d979a, SHELL));
        self.rect(
            [0., 0., 106., 106.],
            8.5,
            gradient(150., 0xf5f4ee, 0x929da2),
        );
        self.rect(
            [0.6, 0.6, 104.8, 104.8],
            8.1,
            gradient(160., 0xe2e4e1, 0xb9c0c0),
        );
        for x in [9.5, 96.5] {
            for y in [9.5, 96.5] {
                self.dot(x, y + 0.3, 4.2, 0xf2f3ee);
                self.dot(x, y, 4.05, 0x4c575b);
                self.dot(x, y, 1.4, 0x303639);
            }
        }
    }
    fn core(&mut self, active: [bool; 4]) {
        for x in [24., 52.] {
            self.rect([x - 6., 18.5, 12., 6.1], 3., rgb(0xfaf9f3));
            self.rect([x - 6., 18., 12., 6.1], 3., rgb(0x929b9f));
            self.rect([x - 5.4, 18.55, 10.8, 4.9], 2.4, rgb(0x33383d));
            self.rect([x - 3.6, 20.5, 7.2, 1.1], 0.55, rgb(0x838789));
        }
        self.dot(81., 21.4, 15.1, 0xf0f2ed);
        self.dot(81., 21., 15.1, 0x51585a);
        self.dot(81., 21., 13.6, 0xea5426);
        self.dot(81., 20.7, 12.5, 0xfc7141);
        self.rect([78.6, 18.3, 4.8, 4.8], 0.6, rgb(0xfff2eb));
        self.dot(53., 57., 22.5, ETCH);
        self.dot(53., 57., 21.7, 0xcbd1cf);
        self.rect([42., 56.8, 22., 0.4], 0., rgb(ETCH));
        self.rect([52.8, 46., 0.4, 22.], 0., rgb(ETCH));
        self.rect([48.5, 52.5, 9., 9.], 2., rgb(SHELL));
        self.rect([49.1, 53.1, 7.8, 7.8], 1.6, rgb(0xc2c9c8));
        for dx in [-1.5, 1.5] {
            for dy in [-1.5, 1.5] {
                self.dot(53. + dx, 57. + dy, 1.15, SHELL);
            }
        }
        for ((x, y), lit) in [(53., 46.), (64., 57.), (53., 68.), (42., 57.)]
            .into_iter()
            .zip(active)
        {
            self.dot(x, y, 3.2, 0x68817f);
            self.dot(x, y, 2.5, if lit { 0x48cb5d } else { SHELL });
            if lit {
                self.dot(x, y, 1.6, 0xdcffd9);
            }
        }
        self.rect([16., 83., 74., 0.35], 0., rgb(0xafb7b6));
    }
    fn breadboard(&mut self) {
        self.rect([10.3, 29.1, 85.4, 55.9], 2., rgb(0x697577));
        self.rect([10.8, 29.8, 84.4, 54.7], 1.8, rgb(0xbec2c0));
        self.rect([11., 29.9, 84., 54.2], 1.6, rgb(BOARD));
        self.rect([11.3, 55.9, 83.4, 2.2], 0.3, rgb(0xd8d8d3));
        self.rect([11.3, 55.9, 83.4, 0.5], 0.2, rgb(0xb2b5b0));
        for side in [-1., 1.] {
            let rail = 57. + side * 17.6;
            self.rect([11.3, rail, 83.4, 0.5], 0., rgb(0xd3d2cd));
            for (dist, color) in [(24.75, 0xdd897b), (18.3, 0x7faccf)] {
                self.rect([15.7, 57. + side * dist, 74.6, 0.35], 0., rgb(color));
            }
            for col in 0..30 {
                let x = FIRST + PITCH * col as f32;
                for r in 0..5 {
                    self.hole(x, 57. + side * (1.5 + r as f32) * PITCH);
                }
                if col % 6 < 5 {
                    for r in [8. * PITCH, 9. * PITCH] {
                        self.hole(x + 1.27, 57. + side * r);
                    }
                }
            }
        }
    }
    // Top view. The board edge, header spacing and antenna extension follow
    // Espressif's dimension drawing. Component artwork is for orientation.
    fn devkit(&mut self, board: DevKitC) {
        let (mx, my) = devkit_center(board);
        let sign = if board.usb == UsbEnd::Right { 1. } else { -1. };
        let x = |offset: f32| mx + offset * sign;
        let y = |offset: f32| my + offset * sign;
        let part = |u: f32, v: f32, w: f32, h: f32| [x(u) - w * 0.5, y(v) - h * 0.5, w, h];
        self.rect(part(0., sign * 0.6, 48.5, 28.0), 1.0, rgba(0x24343b55));
        self.rect(part(0., 0., 48.26, 27.94), 0.8, rgb(0x296468));
        self.rect(
            part(0., 0., 47.8, 27.5),
            0.65,
            gradient(115., 0x1e464a, 0x122f35),
        );
        // Antenna and RF can. Orient by the antenna, USB shell and BOOT/EN pair.
        self.rect(part(-15., 0., 30.34, 18.), 0.2, rgb(0x12373b));
        for i in 0..6 {
            let a = -7.5 + 2.6 * i as f32;
            self.rect(part(-26.6, a, 4.1, 0.48), 0.06, rgb(0xb1a173));
            self.rect(
                part(if i % 2 == 0 { -28.4 } else { -24.8 }, a + 1.3, 0.5, 2.6),
                0.04,
                rgb(0xb1a173),
            );
        }
        for i in 0..15 {
            let u = -22.7 + i as f32 * 1.5;
            for v in [-9., 9.] {
                self.rect(part(u, v, 0.72, 1.4), 0.1, rgb(0xbdaf90));
            }
        }
        self.rect(part(-12., 0., 23.1, 17.9), 0.65, rgb(0x778484));
        self.rect(
            part(-12., 0., 22.5, 17.35),
            0.55,
            gradient(145., 0xe3e8e4, 0xa6b2b1),
        );
        self.rect(part(5., 1.4, 4.6, 6.2), 0.2, rgb(0x0c151b));
        self.rect(part(5., -2.7, 3.5, 2.), 0.2, rgb(0x93a4a3));
        for u in [2., 3.7, 6.3, 8.] {
            self.rect(part(u, -6.7, 1., 2.1), 0.1, rgb(0xb2ac99));
        }
        for i in 0..6 {
            for v in [-2.9, 2.9] {
                self.rect(
                    part(11.6 + i as f32 * 0.8, v, 0.36, 1.45),
                    0.05,
                    rgb(0xa5b3af),
                );
            }
            self.rect(part(2. + i as f32 * 2., 7.7, 1.1, 2.), 0.1, rgb(0xb2ac99));
        }
        self.rect(part(13.6, 0., 5.5, 5.5), 0.25, rgb(0x101a20));
        self.dot(x(12.), y(-1.55), 0.7, 0x919d9a);
        for v in [-8., 8.] {
            self.rect(part(20., v, 5., 3.8), 0.4, rgb(0x93a19c));
            self.dot(x(20.), y(v), 2.4, 0x1c2629);
        }
        self.rect(
            part(21.8, 0., 6.2, 7.6),
            0.4,
            gradient(160., 0xf4f5ef, 0x99a4a6),
        );
        self.rect(part(24.5, 0., 0.5, 7.55), 0.15, rgb(0x606c6c));
    }
    fn hole(&mut self, x: f32, y: f32) {
        self.rect([x - 0.53, y - 0.53, 1.06, 1.06], 0.18, rgb(0x9b9e9d));
        if self.k > 2.6 {
            self.rect([x - 0.27, y - 0.27, 0.54, 0.54], 0.1, rgb(0x595f5e));
        }
    }
    fn io(&mut self, mask: Guides) {
        self.rect([39.1, 7.9, 27.8, 5.2], 0.6, rgb(ETCH));
        self.rect([39.7, 8.4, 26.6, 4.2], 0.4, rgb(0x303639));
        for i in 0..10 {
            self.rect(
                [53. + (i as f32 - 4.5) * PITCH - 0.65, 9.85, 1.3, 1.3],
                0.1,
                rgb(0x0e1215),
            );
        }
        self.breadboard();
        for (row, y) in LED_ROWS.into_iter().enumerate() {
            for i in 0..30 {
                let x = FIRST + i as f32 * PITCH;
                let lit = mask.get() & (1u64 << (row * 30 + i)) != 0;
                self.dot(x, y, 1.5, if lit { 0xff8627 } else { 0x647271 });
                if lit {
                    self.dot(x, y, 0.7, 0xffdeb2);
                }
            }
        }
    }
    fn empty(&mut self) {
        self.rect(
            [18., 25., 70., 55.],
            3.8,
            gradient(150., 0x8e999b, 0xe6e8e4),
        );
        self.rect(
            [18.65, 25.65, 68.7, 53.7],
            3.2,
            gradient(160., 0xbac3c3, 0xcbd1d0),
        );
        self.rect([36., 34., 34., 7.], 0.8, rgb(0x515e60));
        for pin in 0..12 {
            for y in [36.3, 38.7] {
                self.dot(39.8 + pin as f32 * 2.4, y, 1.18, 0xd6b87b);
            }
        }
        self.rect([46., 59., 14., 1.], 0.5, rgb(ETCH));
        self.rect([52.5, 52.5, 1., 14.], 0.5, rgb(ETCH));
        for x in [23., 83.] {
            for y in [30., 75.] {
                self.dot(x, y, 2.2, ETCH);
            }
        }
    }
    fn light(&mut self) {
        for (size, color) in [
            (42.8, 0xdfe5df),
            (41., 0x8b9798),
            (38.6, 0x435054),
            (34., 0x212b30),
            (28., 0x4a5d60),
            (27., 0x162428),
            (19., 0x263e41),
            (14., 0x354f51),
            (9., 0x609c9c),
            (6., 0x769e9b),
        ] {
            self.dot(53., 50., size, color);
        }
        self.dot(48., 44., 4., 0x8fb3af);
        self.dot(44., 47., 1.6, 0x78a19f);
        self.rect([44., 78., 18., 1.4], 0.7, rgb(0x819393));
        self.rect([46., 78., 14., 1.4], 0.7, rgb(0x98eeea));
        for x in [21., 85.] {
            self.dot(x, 50., 2.2, ETCH);
        }
    }
}

pub fn face(card: Card, active: [bool; 4], mask: Guides) -> impl IntoElement {
    canvas(
        |_, _, _| (),
        move |b, _, window, _| {
            let mut p = Plate {
                origin: b.origin,
                k: f32::from(b.size.width) / BODY,
                window,
            };
            p.housing();
            match card {
                Card::Core => p.core(active),
                Card::Gpio => p.io(mask),
                Card::Empty => p.empty(),
                Card::Light => p.light(),
                _ => {}
            }
        },
    )
    .absolute()
    .inset_0()
}
pub fn devkit_center(board: DevKitC) -> (f32, f32) {
    let x = FIRST + (f32::from(board.first()) + 8.) * PITCH;
    let y = 57. + if board.rows == Rows::AI { -0.5 } else { 0.5 } * PITCH;
    (x, y)
}

pub fn enlarged_board(k: f32, board: Option<DevKitC>) -> impl IntoElement {
    canvas(
        |_, _, _| (),
        move |b, _, window, _| {
            let mut plate = Plate {
                origin: b.origin - point(px(9. * k), px(29. * k)),
                k,
                window,
            };
            plate.breadboard();
            if let Some(board) = board {
                plate.devkit(board);
            }
        },
    )
    .w(px(88. * k))
    .h(px(56. * k))
    .flex_none()
}
pub fn direction(side: Side) -> &'static str {
    match side {
        Side::N => "N",
        Side::E => "E",
        Side::S => "S",
        Side::W => "W",
    }
}
