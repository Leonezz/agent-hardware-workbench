use g1_wire::*;
fn bytes(hex: &str) -> Vec<u8> {
    hex.split_ascii_whitespace()
        .map(|s| u8::from_str_radix(s, 16).unwrap())
        .collect()
}
fn header() -> Header {
    Header {
        kind: Kind::Request,
        flags: 0,
        hops: 4,
        src: 1,
        dst: 4,
        session: 1,
        topology_rev: 2,
        binding: 3,
        seq: 0x7d7e,
        endpoint: 1,
        opcode: opcode::GET,
    }
}

#[test]
fn document_vectors() {
    assert_eq!(crc32(b"123456789"), 0xcbf43926);
    let req = bytes(
        "7e 4e 42 01 02 00 04 02 00 01 00 04 00 01 00 00
00 02 00 00 00 03 00 00 00 7d 5e 7d 5d 00 00 01
00 03 00 01 00 5f c2 e4 3e 7e",
    );
    let rsp = bytes(
        "7e 4e 42 01 03 00 04 11 00 04 00 01 00 01 00 00
00 02 00 00 00 03 00 00 00 7d 5e 7d 5d 00 00 01
00 03 00 00 00 01 01 02 00 00 00 00 88 13 00 00
00 00 00 00 da d3 2b e5 7e",
    );
    let mut decoder = Decoder::new();
    let frames: Vec<_> = req
        .iter()
        .chain(&rsp)
        .filter_map(|&b| decoder.push(b).unwrap())
        .collect();
    assert_eq!(frames.len(), 2);
    assert_eq!(frames[0], Frame::new(header(), &[1, 0]).unwrap());
    assert_eq!(frames[1].header.kind, Kind::Response);
    assert_eq!(
        frames[1].body(),
        bytes("00 00 01 01 02 00 00 00 00 88 13 00 00 00 00 00 00")
    );
    let mut out = [0; MAX_WIRE];
    for (frame, expected) in frames.iter().zip([req, rsp]) {
        let n = frame.encode(&mut out).unwrap();
        assert_eq!(&out[..n], &expected);
        assert_eq!(frame.encode(&mut out[..n - 1]), Err(WireError::Capacity));
    }
}
#[test]
fn truncation_bad_escape_overflow_and_resync() {
    let mut d = Decoder::new();
    for b in [1, 2, 3, 0x7e, 0x7e, 0x7d] {
        assert_eq!(d.push(b), Ok(None));
    }
    assert_eq!(d.push(0x7e), Err(WireError::Escape));
    d.push(0x7d).unwrap();
    assert_eq!(d.push(0), Err(WireError::Escape));
    d.push(0x7e).unwrap();
    d.push(0x42).unwrap();
    assert_eq!(d.timeout(), Err(WireError::Timeout));
    assert_eq!(d.timeout(), Ok(()));
    d.push(0x7e).unwrap();
    for _ in 0..MAX_RAW {
        d.push(0).unwrap();
    }
    assert_eq!(d.push(0x33), Err(WireError::Length));
    d.push(0x42).unwrap();
    let data = [0x7e; MAX_BODY];
    let f = Frame::new(header(), &data).unwrap();
    let mut buf = [0; MAX_WIRE];
    let n = f.encode(&mut buf).unwrap();
    for &b in &buf[..n - 1] {
        assert_eq!(d.push(b), Ok(None));
    }
    assert_eq!(d.push(0x7e), Ok(Some(f)));
}
#[test]
fn every_single_bit_error_is_rejected() {
    let mut buf = [0; MAX_RAW];
    let f = Frame::new(header(), &[0x7d; MAX_BODY]).unwrap();
    let n = f.encode_raw(&mut buf).unwrap();
    assert_eq!(Frame::decode_raw(&buf), Ok(f.clone()));
    for i in 0..n * 8 {
        let mut bad = buf;
        bad[i / 8] ^= 1 << (i % 8);
        assert!(Frame::decode_raw(&bad).is_err());
    }
    for i in 0..n {
        assert!(Frame::decode_raw(&buf[..i]).is_err());
    }
    assert!(Frame::new(header(), &[0; 257]).is_err());
    for h in [
        Header {
            flags: 8,
            ..header()
        },
        Header {
            flags: 5,
            ..header()
        },
        Header {
            hops: 0,
            ..header()
        },
        Header {
            hops: 5,
            ..header()
        },
        Header {
            kind: Kind::Link,
            ..header()
        },
    ] {
        assert!(Frame::new(h, &[]).is_err());
    }
}
#[test]
fn all_legal_lengths_and_noisy_stream() {
    let mut seed = 0x47adf32u32;
    let mut random = || {
        seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
        (seed >> 24) as u8
    };
    let mut d = Decoder::new();
    let mut buf = [0; MAX_WIRE];
    for i in 0..=MAX_BODY {
        for _ in 0..2048 {
            let _ = d.push(random());
        }
        let _ = d.push(0x7e);
        let body: Vec<_> = (0..i).map(|_| random()).collect();
        let frame = Frame::new(header(), &body).unwrap();
        let n = frame.encode(&mut buf).unwrap();
        let frames: Vec<_> = buf[..n]
            .iter()
            .filter_map(|b| d.push(*b).unwrap())
            .collect();
        assert_eq!(frames, vec![frame]);
    }
}
#[test]
fn ota_envelope_has_single_canonical_layout() {
    use ota::*;
    let m = Manifest::new(BOARD_ID, 2, 0xff00, [1; 32], [3; 64]);
    assert_eq!(&m.signing_bytes()[..8], b"G1UPG1V3");
    assert_eq!(&m.encode()[..48], &m.signing_bytes());
    assert_eq!(Manifest::decode(&m.encode()), Ok(m));
    for i in 0..MANIFEST_LEN {
        assert!(Manifest::decode(&m.encode()[..i]).is_err());
    }
    let p = Progress {
        phase: Phase::Ready,
        next_offset: 0xff00,
        running: 1,
        confirmed: 1,
        candidate: 2,
    };
    assert_eq!(Progress::decode(&p.encode()), Ok(p));
    assert!(Progress::decode(&[255; 17]).is_err());
}

#[test]
fn maintenance_keepalive_is_an_eleven_byte_boot_bound_neighbor_record() {
    use g1_wire::link::{KeepAlive, MAINTENANCE};
    let k = KeepAlive {
        boot: 0x0807060504030201,
        state: MAINTENANCE,
        fault: 0x1234,
    };
    let b = k.encode();
    assert_eq!(b, [1, 2, 3, 4, 5, 6, 7, 8, 5, 0x34, 0x12]);
    assert_eq!(KeepAlive::decode(&b), Ok(k));
    assert!(KeepAlive::decode(&b[..10]).is_err());
    assert!(KeepAlive::decode(&[0; 11]).is_err());
}
