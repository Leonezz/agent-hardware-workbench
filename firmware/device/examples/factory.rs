//! 离线工装。制备前对公钥、两段映像、镜像摘要与签名交叉核对。
//! cargo run --example factory -- <公钥.hex> <boot.bin> <app.g1up> <新输出目录>
//! 使用 --features sim 可再传第二个包，在内存里完整验证试运行、回退、确认。
//! cargo run --example factory -- identities <Core UID> <子板 UID> <卡 UID> <新输出目录>
//! 三个 UID 必须来自工厂分配，均为 32 位 hex。此命令不操作烧录器。
use g1_device::update::{APP_START, JOURNAL, PAGE, Trust, factory_record};
use g1_wire::ota::{MANIFEST_LEN, Manifest};
use sha2::{Digest, Sha256};
use std::{env, fs, path::Path};

/// 用真实烧录字节重算 qingke-rt 的 JAL 和 AUIPC/ADDI 地址。
/// 避免 ELF 按物理 Flash 地址链接，CPU 却从零地址别名执行，启动时 sp 落到 RAM 外。
fn check_entry(image: &[u8], origin: u32) {
    let word = |i: usize| u32::from_le_bytes(image[i..i + 4].try_into().unwrap());
    let jump = word(0);
    assert_eq!(jump & 0xfff, 0x06f, "入口需为 JAL x0,handle_reset");
    let offset = ((jump >> 31) << 20)
        | (jump & 0xff000)
        | ((jump >> 20 & 1) << 11)
        | ((jump >> 21 & 0x3ff) << 1);
    assert!(
        offset >= 4 && offset as usize + 16 <= image.len(),
        "复位入口超出映像"
    );
    let load_address = |pc: u32, reg: u32| {
        let hi = word(pc as usize);
        let lo = word(pc as usize + 4);
        assert_eq!(hi & 0xfff, (reg << 7) | 0x17, "预期 AUIPC");
        assert_eq!(lo & 0xfffff, (reg << 15) | (reg << 7) | 0x13, "预期 ADDI");
        (origin + pc)
            .wrapping_add(hi & 0xfffff000)
            .wrapping_add_signed((lo as i32) >> 20)
    };
    let gp = load_address(offset, 3);
    let sp = load_address(offset + 8, 2);
    assert!((0x2000_0000..0x2001_0000).contains(&gp), "gp 不在 RAM");
    assert_eq!(sp, 0x2001_0000, "初始 sp 与 64 KiB RAM 不匹配");
    println!(
        "入口 {origin:#010x} → {:#010x}，gp={gp:#010x}，sp={sp:#010x}",
        origin + offset
    );
}

fn package(path: &str, trust: &Trust, key: &[u8; 32]) -> (Manifest, Vec<u8>) {
    let bytes = fs::read(path).expect("读取 G1UP");
    assert!(bytes.len() > MANIFEST_LEN, "G1UP 太短");
    let m = Manifest::decode(&bytes[..MANIFEST_LEN]).expect("清单错误");
    trust.verify(&m).expect("验签失败");
    let bin = &bytes[MANIFEST_LEN..];
    assert_eq!(bin.len(), m.image_len as usize, "映像长度不一致");
    assert_eq!(<[u8; 32]>::from(Sha256::digest(bin)), m.sha256, "摘要错误");
    assert!(bin.windows(32).any(|b| b == key), "应用未嵌入预期公钥");
    check_entry(bin, APP_START);
    (m, bin.to_vec())
}

fn identities(values: &[String]) {
    use g1_device::identity::{BaseId, IoCard};
    assert_eq!(values.len(), 4, "需传入 3 个 UID 和一个新目录");
    let mut ids = [[0u8; 16]; 3];
    for (value, id) in values[..3].iter().zip(&mut ids) {
        assert!(
            value.len() == 32 && value.bytes().all(|b| b.is_ascii_hexdigit()),
            "需要 128 位 UID"
        );
        *id = std::array::from_fn(|i| u8::from_str_radix(&value[i * 2..i * 2 + 2], 16).unwrap());
    }
    let [root, base, card] = ids;
    assert!(
        root != base && root != card && base != card,
        "UID 不允许重复"
    );
    let mut a = [255; 4096];
    let mut b = [255; 4096];
    let mut c = [255; 256];
    a[..32].copy_from_slice(&BaseId::record(root).expect("Core UID 无效"));
    b[..32].copy_from_slice(&BaseId::record(base).expect("子板 UID 无效"));
    c[..64].copy_from_slice(&IoCard::new(card).expect("卡 UID 无效").record());
    let out = Path::new(&values[3]);
    fs::create_dir(out).expect("只能写到新目录");
    for (name, bytes) in [
        ("core-bid1-0x54.bin", &a[..]),
        ("base-bid1-0x54.bin", &b[..]),
        ("io-fid1-0x50.bin", &c[..]),
    ] {
        fs::write(out.join(name), bytes).unwrap();
    }
}
fn main() {
    let args: Vec<_> = env::args().collect();
    if args.get(1).is_some_and(|a| a == "identities") {
        identities(&args[2..]);
        return;
    }
    assert!(
        args.len() == 5 || cfg!(feature = "sim") && args.len() == 6,
        "参数应为 公钥.hex boot.bin app.g1up 新输出目录 [试运行包]"
    );
    let hex = fs::read_to_string(&args[1]).expect("读取公钥");
    let hex = hex.trim();
    assert!(
        hex.len() == 64 && hex.is_ascii(),
        "需要 32 字节十六进制公钥"
    );
    let key: [u8; 32] =
        std::array::from_fn(|i| u8::from_str_radix(&hex[2 * i..2 * i + 2], 16).expect("公钥 hex"));
    let trust = Trust::new(key).expect("无效验签公钥");
    let loader = fs::read(&args[2]).expect("读取 boot.bin");
    assert!(!loader.is_empty() && loader.len() <= APP_START as usize);
    check_entry(&loader, 0);
    assert!(
        loader.windows(32).any(|b| b == key),
        "启动程序未嵌入预期公钥"
    );
    let (m, app) = package(&args[3], &trust, &key);
    let mut flash = vec![0xff; 256 * 1024];
    flash[..loader.len()].copy_from_slice(&loader);
    flash[APP_START as usize..][..app.len()].copy_from_slice(&app);
    flash[JOURNAL[1] as usize..][..PAGE].copy_from_slice(&factory_record(m));
    #[cfg(feature = "sim")]
    if let Some(path) = args.get(5) {
        let (candidate, image) = package(path, &trust, &key);
        exercise(&trust, m, &app, &flash, candidate, &image);
    }
    let out = Path::new(&args[4]);
    fs::create_dir(out).expect("只能写到新目录");
    fs::write(out.join("ch32-0x08000000.bin"), &flash).unwrap();
    fs::write(out.join("w25-0x000000.bin"), &app).unwrap();
    println!(
        "已核对公钥与签名。boot={} B，app={} B，版本={}，内部闪存镜像={} B，NOR 槽 A={} B",
        loader.len(),
        app.len(),
        m.version,
        flash.len(),
        app.len()
    );
}

#[cfg(feature = "sim")]
fn exercise(
    trust: &Trust,
    m: Manifest,
    active: &[u8],
    flash: &[u8],
    candidate: Manifest,
    image: &[u8],
) {
    use g1_device::{
        node::{Identity, Node},
        sim::Memory,
        update::{self, Boot, Updater},
    };
    use g1_wire::{
        Decoder, Frame, Header, Kind, MAX_WIRE,
        opcode::*,
        ota::{CHUNK_SIZE, Phase},
    };
    fn serial(f: &Frame) -> Frame {
        let mut decoder = Decoder::new();
        let mut buf = [0; MAX_WIRE];
        let n = f.encode(&mut buf).unwrap();
        buf[..n]
            .iter()
            .find_map(|&b| decoder.push(b).unwrap())
            .unwrap()
    }
    let mut store = Memory::with_factory(m, active);
    store.internal.copy_from_slice(flash);
    assert_eq!(
        update::boot(&mut store, trust),
        Ok(Boot::Confirmed(m.version))
    );
    let make_node = |store: &mut Memory, binding: u32| {
        let updater = Updater::load(store, trust.clone()).unwrap();
        Node::base(
            Identity::new(1, binding, 8, 1, [9; 16]).unwrap(),
            m.version,
            Some(updater),
            0,
        )
    };
    let mut node = make_node(&mut store, 1);
    let send = |node: &mut Node, store: &mut Memory, op: u16, b: &[u8]| {
        let h = Header {
            kind: Kind::Request,
            flags: 0,
            hops: 4,
            src: 1,
            dst: 1,
            session: 8,
            topology_rev: 1,
            binding: node.identity().binding(),
            seq: node.seq_floor() + 1,
            endpoint: 0,
            opcode: op,
        };
        let req = serial(&Frame::new(h, b).unwrap());
        let resp = serial(&node.exchange(store, &req, u64::from(h.seq)).unwrap());
        assert_eq!(&resp.body()[..2], &[0, 0], "NB op {op:#x}");
    };
    send(&mut node, &mut store, OTA_BEGIN, &candidate.encode());
    for (i, data) in image.chunks(CHUNK_SIZE).enumerate() {
        let mut b = ((i * CHUNK_SIZE) as u32).to_le_bytes().to_vec();
        b.extend_from_slice(data);
        send(&mut node, &mut store, OTA_CHUNK, &b);
    }
    send(&mut node, &mut store, OTA_FINISH, &[]);
    send(&mut node, &mut store, OTA_REBOOT, &[]);
    assert!(node.reset_requested());
    assert_eq!(
        update::boot(&mut store, trust),
        Ok(Boot::Trial(candidate.version))
    );
    let mut trial = make_node(&mut store, 2);
    assert_eq!(trial.progress().unwrap().phase, Phase::Trial);
    let mut rollback = store.clone();
    assert_eq!(
        update::boot(&mut rollback, trust),
        Ok(Boot::Reverted(m.version))
    );
    assert_eq!(
        &rollback.internal[APP_START as usize..][..active.len()],
        active
    );
    send(&mut trial, &mut store, OTA_CONFIRM, &[]);
    assert_eq!(
        update::boot(&mut store, trust),
        Ok(Boot::Confirmed(candidate.version))
    );
    assert_eq!(&store.internal[APP_START as usize..][..image.len()], image);
    println!(
        "NB v1 在内存闪存上通过 {} 块，试运行、回退及确认均通过。",
        image.len().div_ceil(CHUNK_SIZE)
    );
}
