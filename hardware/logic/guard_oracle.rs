//! Replay pin-level HDL traffic through the firmware codecs, without duplicating the firmware.
use g1_device::guard::{Feedback, Link, Plan, checksum};
use std::{env, fs};

fn frame(s: &str) -> [u8; 8] {
    assert_eq!(s.len(), 16);
    u64::from_str_radix(s, 16).unwrap().to_be_bytes()
}

fn main() {
    let mut accepted = 0;
    let mut rejected = 0;
    let mut replies = 0;
    let mut can_drive = 0;
    for path in env::args().skip(1) {
        let data = fs::read_to_string(path).unwrap();
        assert!(data.contains("PASS power_profile="));
        let mut link = Link::default();
        let mut invalid_crc = 0;
        let mut cold = 0;
        for line in data.lines().filter(|line| line.starts_with("EXCHANGE ")) {
            let mut f = line.split_ascii_whitespace().skip(1);
            let tx = frame(f.next().unwrap());
            let rx = frame(f.next().unwrap());
            // Replay the start-up sequence, including the one-frame delay.
            if cold < 4 {
                let plan = match cold {
                    0 | 1 => Plan::default(),
                    2 => Plan {
                        listen: 1,
                        tx: 1,
                        ..Plan::default()
                    },
                    _ => Plan {
                        run: true,
                        tree: 1,
                        listen: 1,
                        tx: 1,
                        ..Plan::default()
                    },
                };
                let state = link
                    .exchange(plan, |compiled| {
                        assert_eq!(compiled, tx);
                        Ok(rx)
                    })
                    .unwrap();
                assert_eq!(state.is_none(), cold == 0);
                if let Some(s) = state {
                    assert!(s.safe(true));
                    assert_eq!((s.present, s.parent, s.aux_dry, s.main_dry), (1, 0, 15, 15));
                }
                cold += 1;
            }

            let s = Feedback::decode(rx, rx[6]).unwrap();
            assert!(Feedback::decode(rx, rx[6].wrapping_add(1)).is_err());
            let mut bad = rx;
            bad[1] ^= 0x10;
            assert!(Feedback::decode(bad, rx[6]).is_err());
            assert_eq!(s.present, rx[2] & 15);
            assert_eq!(s.parent, rx[2] >> 4);
            assert_eq!(s.aux_fault, rx[3] >> 4);
            assert_eq!(s.aux_dry, rx[3] & 15);
            assert_eq!(s.main_out, rx[4] >> 4);
            assert_eq!(s.main_dry, rx[4] & 15);
            assert_eq!(s.run_in, rx[5] >> 4);
            assert_eq!(s.healthy, rx[5] & 15);
            if s.permitted {
                assert!(s.may_drive(false));
                can_drive += 1;
            }
            replies += 1;
            if checksum(&tx[..7]) != tx[7] {
                invalid_crc += 1;
                continue;
            }
            // Firmware intentionally implements a strict subset: no SYNC, TRIG, or 5V request.
            if tx[1] & 0xc2 != 0 {
                continue;
            }
            let p = Plan {
                f3v3: tx[1] & 1 != 0,
                release: tx[1] & 4 != 0,
                run: tx[1] & 8 != 0,
                permit: tx[1] & 16 != 0,
                clear: tx[1] & 32 != 0,
                main_out: tx[2] & 15,
                aux_out: tx[2] >> 4,
                listen: tx[3] & 15,
                tree: tx[3] >> 4,
                main_in: tx[4] & 15,
                tx: tx[4] >> 4,
            };
            match p.encode(tx[5]) {
                Ok(f) => {
                    assert_eq!(f, tx);
                    accepted += 1;
                }
                Err(_) => {
                    // Deliberately malformed slot authorization in test_guard.
                    assert_eq!(tx[1], 0x10);
                    rejected += 1;
                }
            }
        }
        assert_eq!(invalid_crc, 1);
        assert_eq!(cold, 4);
    }
    assert!(accepted > 0 && rejected > 0 && can_drive > 0);
    println!(
        "PASS rust_codec replies={replies} reencoded={accepted} rejected_invalid_plans={rejected} child_permitted={can_drive}"
    );
}
