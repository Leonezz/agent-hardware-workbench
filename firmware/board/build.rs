//! 两个独立链接的映像使用同一公钥。构建环境只接受公钥，不读取签名种子。
use std::{env, fs, path::PathBuf};
fn field(name: &str) -> String {
    println!("cargo:rerun-if-env-changed={name}");
    env::var(name).unwrap_or_else(|_| {
        panic!("请显式提供 {name}，或用 firmware/verify.sh --rebuild-check 离线复验样机固件")
    })
}
fn main() {
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let build = field("G1_BUILD_NUMBER")
        .parse::<u32>()
        .expect("构建号应为非零 u32");
    assert!(build > 0);
    println!("cargo:rustc-env=G1_BUILD_NUMBER={build}");
    let key = field("G1_VERIFY_KEY_HEX");
    assert!(
        key.len() == 64 && key.bytes().all(|c| c.is_ascii_hexdigit()),
        "期望 32 字节公钥的 hex"
    );
    let bytes: Vec<u8> = (0..64)
        .step_by(2)
        .map(|i| u8::from_str_radix(&key[i..i + 2], 16).unwrap())
        .collect();
    fs::write(out.join("issuer.bin"), bytes).unwrap();
    for name in ["G1_USB_VID", "G1_USB_PID"] {
        let id = u16::from_str_radix(&field(name), 16).expect("需 16 位十六进制 USB ID");
        assert!(!matches!(id, 0 | 0xffff));
        println!("cargo:rustc-env={name}={id}");
    }
    // qingke-rt 的 link.x 固定 INCLUDE memory.x。先按二进制选择内存区。
    fs::write(
        out.join("memory.x"),
        "/* see the preceding per-image script */\n",
    )
    .unwrap();
    println!("cargo:rustc-link-search={}", out.display());
    // CPU 从 0 地址别名取第一条指令。复位入口用 AUIPC 建立 sp/gp，
    // 必须按执行地址链接。烧录器和 HAL 的物理闪存地址仍为 0x0800_0000。
    for (bin, origin, kib) in [("g1-boot", 0, 64), ("g1-app", 0x0001_0000, 160)] {
        let layout = format!(
            r#"
MEMORY {{
    FLASH (rx) : ORIGIN = {origin:#010x}, LENGTH = {kib}K
    RAM (rwx) : ORIGIN = 0x20000000, LENGTH = 64K
}}
REGION_ALIAS("REGION_TEXT", FLASH);
REGION_ALIAS("REGION_RODATA", FLASH);
REGION_ALIAS("REGION_DATA", RAM);
REGION_ALIAS("REGION_BSS", RAM);
REGION_ALIAS("REGION_HEAP", RAM);
REGION_ALIAS("REGION_STACK", RAM);
_hart_stack_size = 16K;
"#
        );
        fs::write(out.join(format!("{bin}.x")), layout).unwrap();
        println!("cargo:rustc-link-arg-bin={bin}=-T{bin}.x");
        println!("cargo:rustc-link-arg-bin={bin}=-Tlink.x");
    }
}
