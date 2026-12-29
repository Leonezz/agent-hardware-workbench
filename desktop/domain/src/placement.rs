//! Alignment of the 38-pin ESP32-DevKitC V4 with the removable G1 BB400.
//! https://dl.espressif.com/dl/schematics/esp32_devkitc_v4_dimensions.pdf
//! https://docs.espressif.com/projects/esp-dev-kits/en/latest/esp32/esp32-devkitc/user_guide.html
//!
//! Top view, G1's GPIO header at the rear, columns increase to the right.
//! These are planned locations only. An LED gives a bank and a column, never
//! evidence of physical contact, an available GPIO or a safe voltage.
use crate::Guides;
use serde::Serialize;
use std::{fmt, str::FromStr};
use thiserror::Error;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Error)]
pub enum LayoutError {
    #[error("ESP32-DevKitC V4 占用 19 列，起始列应为 1…12")]
    FirstColumn,
    #[error("请使用排针位置 J2.1…J2.19 或 J3.1…J3.19")]
    Pin,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
pub enum Header {
    J2,
    J3,
}

impl Header {
    // Espressif header designators, numbered from antenna to USB.
    pub fn pins(self) -> impl Iterator<Item = HeaderPin> {
        (1..=19).map(move |number| HeaderPin {
            header: self,
            number,
        })
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
pub struct HeaderPin {
    pub header: Header,
    number: u8,
}
impl fmt::Display for HeaderPin {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{:?}.{}", self.header, self.number)
    }
}
impl FromStr for HeaderPin {
    type Err = LayoutError;
    fn from_str(s: &str) -> Result<Self, Self::Err> {
        let (header, digits) = s.split_once('.').ok_or(LayoutError::Pin)?;
        let header = match header {
            "J2" => Header::J2,
            "J3" => Header::J3,
            _ => return Err(LayoutError::Pin),
        };
        if !digits.bytes().all(|x| x.is_ascii_digit()) || digits.starts_with('0') {
            return Err(LayoutError::Pin);
        }
        let number = digits.parse::<u8>().map_err(|_| LayoutError::Pin)?;
        if !(1..=19).contains(&number) {
            return Err(LayoutError::Pin);
        }
        Ok(Self { header, number })
    }
}
impl HeaderPin {
    /// Cycle in silk-screen order through both headers, including duplicate
    /// signals (e.g. GND). A signal name is not a unique location.
    pub fn step(self, forward: bool) -> Self {
        match (self.number, forward) {
            (19, true) | (1, false) => Self {
                header: match self.header {
                    Header::J2 => Header::J3,
                    Header::J3 => Header::J2,
                },
                number: if forward { 1 } else { 19 },
            },
            _ => Self {
                number: if forward {
                    self.number + 1
                } else {
                    self.number - 1
                },
                ..self
            },
        }
    }

    pub fn label(self) -> &'static str {
        let labels = match self.header {
            Header::J2 => [
                "3V3", "EN", "VP", "VN", "IO34", "IO35", "IO32", "IO33", "IO25", "IO26", "IO27",
                "IO14", "IO12", "GND", "IO13", "D2", "D3", "CMD", "5V",
            ],
            Header::J3 => [
                "GND", "IO23", "IO22", "TX", "RX", "IO21", "GND", "IO19", "IO18", "IO5", "IO17",
                "IO16", "IO4", "IO0", "IO2", "IO15", "D1", "D0", "CLK",
            ],
        };
        labels[usize::from(self.number - 1)]
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum UsbEnd {
    Left,
    Right,
}

/// Only these two row pairs span ten pitches across the central gap.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
pub enum Rows {
    AI,
    BJ,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
pub struct DevKitC {
    first: u8,
    pub rows: Rows,
    pub usb: UsbEnd,
}
impl Default for DevKitC {
    fn default() -> Self {
        Self {
            first: 6,
            rows: Rows::BJ,
            usb: UsbEnd::Right,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Landing {
    pub pin: HeaderPin,
    pub row: char,
    pub column: u8,
    pub led: u8,
    /// Other exposed terminal in the same five-hole strip, if any.
    pub free_row: Option<char>,
}
impl Landing {
    pub fn hole(self) -> String {
        format!("{}{}", self.row, self.column)
    }
    pub fn free_hole(self) -> Option<String> {
        self.free_row.map(|r| format!("{}{}", r, self.column))
    }
}

impl DevKitC {
    // Nominal drawing dimensions, in µm. The exposed terminal shares the
    // five-hole strip. Its centre is only one pitch beyond the header pin.
    pub const PITCH_UM: u16 = 2_540;
    pub const SPAN_UM: u16 = 25_400;
    pub const WIDTH_UM: u16 = 27_940;
    pub const LENGTH_UM: u16 = 48_260;
    pub const ANTENNA_OVERHANG_UM: u16 = 6_040;
    pub const EXPOSED_EDGE_UM: u16 = Self::PITCH_UM - (Self::WIDTH_UM - Self::SPAN_UM) / 2;
    pub const INSERT_WIDTH_UM: i32 = 84_000;

    /// Along the pin rows. A negative value puts the antenna over the rim
    /// of the insert, irrespective of the clearance above the metal cover.
    pub fn antenna_margin_um(self) -> i32 {
        let pitch = i32::from(Self::PITCH_UM);
        let end_margin = (Self::INSERT_WIDTH_UM - 29 * pitch) / 2;
        let board_end = (i32::from(Self::LENGTH_UM) - 18 * pitch) / 2;
        let spare = match self.usb {
            UsbEnd::Right => self.first() - 1,
            UsbEnd::Left => 30 - self.last(),
        };
        end_margin + i32::from(spare) * pitch - board_end - i32::from(Self::ANTENNA_OVERHANG_UM)
    }

    /// Signed nominal gap to a housing centred on an exposed terminal.
    /// Negative means overlap. Round down to avoid hiding half a µm of overlap.
    /// Does not model tolerances, wire bend or an off-centre contact.
    pub fn housing_gap_um(width_um: u16) -> i32 {
        (2 * i32::from(Self::EXPOSED_EDGE_UM) - i32::from(width_um)).div_euclid(2)
    }

    pub fn new(first: u8, rows: Rows, usb: UsbEnd) -> Result<Self, LayoutError> {
        if !(1..=12).contains(&first) {
            return Err(LayoutError::FirstColumn);
        }
        Ok(Self { first, rows, usb })
    }

    pub fn first(self) -> u8 {
        self.first
    }
    pub fn last(self) -> u8 {
        self.first + 18
    }

    pub fn locate(self, pin: HeaderPin) -> Landing {
        let (rear, column) = match self.usb {
            UsbEnd::Right => (pin.header == Header::J3, self.first + pin.number - 1),
            UsbEnd::Left => (pin.header == Header::J2, self.last() + 1 - pin.number),
        };
        let (row, free_row) = match (self.rows, rear) {
            (Rows::AI, true) => ('A', None),
            (Rows::AI, false) => ('I', Some('J')),
            (Rows::BJ, true) => ('B', Some('A')),
            (Rows::BJ, false) => ('J', None),
        };
        let led = column - 1 + if rear { 0 } else { 30 };
        Landing {
            pin,
            row,
            column,
            led,
            free_row,
        }
    }

    pub fn positions(self) -> impl Iterator<Item = Landing> {
        [Header::J2, Header::J3]
            .into_iter()
            .flat_map(Header::pins)
            .map(move |p| self.locate(p))
    }

    /// Replace the guide mask only when a client explicitly sends SetGuides.
    pub fn mask(self, focus: Option<HeaderPin>) -> Guides {
        let bits = match focus {
            Some(pin) => 1u64 << self.locate(pin).led,
            None => self.positions().fold(0, |bits, p| bits | (1u64 << p.led)),
        };
        Guides::try_from(bits).expect("BB400 positions are confined to the 60 guide LEDs")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeSet;

    #[test]
    fn an_exposed_hole_does_not_imply_clearance_for_a_full_pitch_housing() {
        assert_eq!(DevKitC::EXPOSED_EDGE_UM, 1_270);
        assert_eq!(DevKitC::housing_gap_um(1_200), 670);
        assert_eq!(DevKitC::housing_gap_um(2_350), 95);
        assert_eq!(DevKitC::housing_gap_um(2_540), 0);
        assert_eq!(DevKitC::housing_gap_um(2_541), -1);
        assert_eq!(DevKitC::housing_gap_um(2_600), -30);
    }

    #[test]
    fn antenna_overhang_moves_with_the_antenna_not_the_usb_socket() {
        for rows in [Rows::AI, Rows::BJ] {
            for start in 1..=12 {
                let right = DevKitC::new(start, rows, UsbEnd::Right).unwrap();
                let left = DevKitC::new(13 - start, rows, UsbEnd::Left).unwrap();
                assert_eq!(right.antenna_margin_um(), left.antenna_margin_um());
                assert_eq!(right.antenna_margin_um() < 0, start == 1);
            }
        }
        assert_eq!(
            DevKitC::new(1, Rows::BJ, UsbEnd::Right)
                .unwrap()
                .antenna_margin_um(),
            -2140
        );
        assert_eq!(DevKitC::default().antenna_margin_um(), 10560);
    }

    #[test]
    fn all_48_placements_use_distinct_columns_per_bank_and_one_accessible_side() {
        for first in 1..=12 {
            for rows in [Rows::AI, Rows::BJ] {
                for end in [UsbEnd::Left, UsbEnd::Right] {
                    let d = DevKitC::new(first, rows, end).unwrap();
                    let positions: Vec<_> = d.positions().collect();
                    assert_eq!(positions.len(), 38);
                    assert_eq!(
                        positions
                            .iter()
                            .map(|p| p.led)
                            .collect::<BTreeSet<_>>()
                            .len(),
                        38
                    );
                    assert_eq!(
                        positions.iter().filter(|p| p.free_row.is_some()).count(),
                        19
                    );
                    for p in positions {
                        assert!((first..=first + 18).contains(&p.column));
                        assert_eq!(p.led % 30, p.column - 1);
                        assert_eq!(p.led < 30, matches!(p.row, 'A' | 'B'));
                        assert_eq!(d.mask(Some(p.pin)).get(), 1u64 << p.led);
                        assert_eq!(p.pin.to_string().parse(), Ok(p.pin));
                        assert_eq!(p.pin.step(true).step(false), p.pin);
                    }
                    let set = ((1u64 << 19) - 1) << (first - 1);
                    assert_eq!(d.mask(None).get(), set | (set << 30));
                }
            }
        }
    }

    #[test]
    fn rotating_exchanges_headers_and_reverses_numbering() {
        let mut d = DevKitC::default();
        let boot = "J3.14".parse::<HeaderPin>().unwrap();
        assert_eq!(boot.label(), "IO0");
        assert_eq!(boot.step(false).label(), "IO4");
        assert_eq!(boot.step(true).label(), "IO2");
        assert_eq!(
            "J3.19".parse::<HeaderPin>().unwrap().step(true).to_string(),
            "J2.1"
        );
        assert_eq!(d.locate(boot).hole(), "B19");
        assert_eq!(d.locate(boot).free_hole().as_deref(), Some("A19"));
        assert_eq!(d.locate("J2.1".parse().unwrap()).hole(), "J6");
        assert_eq!(d.locate("J2.19".parse().unwrap()).hole(), "J24");
        d.usb = UsbEnd::Left;
        assert_eq!(d.locate(boot).hole(), "J11");
        assert_eq!(d.locate(boot).free_hole(), None);
        d.rows = Rows::AI;
        assert_eq!(d.locate(boot).free_hole().as_deref(), Some("J11"));
        assert_eq!(d.locate("J2.1".parse().unwrap()).hole(), "A24");
    }

    #[test]
    fn pin_and_board_bounds_are_closed() {
        for s in [
            "19", "J1.3", "J2.0", "J3.20", "J2.03", "J2.+2", "J3.257", "J3.0.1",
        ] {
            assert!(s.parse::<HeaderPin>().is_err());
        }
        for col in [0, 13, 255] {
            assert_eq!(
                DevKitC::new(col, Rows::AI, UsbEnd::Right),
                Err(LayoutError::FirstColumn)
            );
        }
    }
}
