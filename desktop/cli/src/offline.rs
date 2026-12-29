use anyhow::{Context, Result};
use ed25519_dalek::SigningKey;
use g1_domain::placement::{DevKitC, HeaderPin, Landing};
use g1_host::release::{TrustAnchor, VerifiedRelease, hex, read_bounded, read_key, sign};
use g1_wire::ota::MAX_IMAGE;
use serde_json::{Value, json};
use std::{fs::OpenOptions, io::Write, path::Path};
use zeroize::Zeroizing;

pub fn layout(board: DevKitC, focus: Option<HeaderPin>) -> Value {
    fn mapping(p: Landing) -> Value {
        json!({
            "pin": p.pin.to_string(), "label": p.pin.label(), "hole": p.hole(),
            "free_hole": p.free_hole(), "led_bit": p.led,
        })
    }
    let mm = |um: u16| f64::from(um) / 1_000.;
    let examples = [1_200, 2_350, 2_540].map(|width| {
        json!({
            "housing_width_mm":mm(width), "gap_um":DevKitC::housing_gap_um(width),
        })
    });
    json!({
        "model":"ESP32-DevKitC V4", "carrier":"G1 IO-8 BB400", "preview_only":true,
        "pitch_mm":mm(DevKitC::PITCH_UM), "header_spacing_mm":mm(DevKitC::SPAN_UM),
        "mechanical":{
            "pcb_mm":[mm(DevKitC::LENGTH_UM),mm(DevKitC::WIDTH_UM)],
            "antenna_overhang_mm":mm(DevKitC::ANTENNA_OVERHANG_UM),
            "antenna_to_insert_edge_um":board.antenna_margin_um(),
            "antenna_beyond_insert":board.antenna_margin_um()<0,
            "free_hole_center_to_pcb_edge_mm":mm(DevKitC::EXPOSED_EDGE_UM),
            "nominal_gaps":examples,
        },
        "first":board.first(), "last":board.last(),
        "rows":board.rows, "usb":board.usb,
        "mask":board.mask(focus), "focus":focus.map(|pin| mapping(board.locate(pin))),
        "pins":board.positions().map(mapping).collect::<Vec<_>>(),
        "note":"俯视，GPIO 排针朝后。null 表示该侧无外露同列孔。外露孔优先用细线。间隙按居中塑壳计算，未计公差。灯位只区分前后和列，不代表接通或允许驱动。"
    })
}

pub fn summary(release: &VerifiedRelease) -> Value {
    let m = release.manifest();
    json!({"board_id":m.board_id,"version":m.version,"image_len":m.image_len,
        "sha256":hex(&m.sha256),"verified":true})
}
pub fn pack(input: &Path, key: &Path, version: u32, output: &Path) -> Result<Value> {
    let bytes = read_bounded(input, MAX_IMAGE).context("读取映像失败")?;
    let seed = Zeroizing::new(read_key(key).context("读取签名密钥失败")?);
    let signing = SigningKey::from_bytes(&seed);
    let package = sign(&signing, version, &bytes)?;
    let public = signing.verifying_key().to_bytes();
    let release = VerifiedRelease::verify(&package, TrustAnchor::new(public)?)?;
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(output)
        .with_context(|| format!("输出路径已存在或不能创建 {}", output.display()))?;
    if let Err(e) = file.write_all(&package).and_then(|_| file.sync_all()) {
        drop(file);
        let _ = std::fs::remove_file(output);
        return Err(e.into());
    }
    let mut result = summary(&release);
    result["public_key"] = json!(hex(&public));
    result["output"] = json!(output);
    Ok(result)
}

// U7, STUSB4500 DS12499 rev 8, tables 16–18. The NVM has five 8-byte
// sectors. These addresses are offsets into a dump, NOT I2C registers.
// Bit locations: SparkFun_STUSB4500.cpp read() and getters, and ST's
// clarification of VBUS_DISCH_DISABLE (see the G1 engineering record).
// Do not import a vendor example image over a unit's private trim fields.
struct NvmField {
    name: &'static str,
    address: u8,
    mask: u8,
    bits: u8,
}
impl NvmField {
    const fn new(name: &'static str, address: u8, mask: u8, bits: u8) -> Self {
        assert!(address >= 0xc0 && address <= 0xe7 && mask != 0 && bits & !mask == 0);
        Self {
            name,
            address,
            mask,
            bits,
        }
    }
    fn index(&self) -> usize {
        usize::from(self.address - 0xc0)
    }
}

const PDO2_50MV: u16 = 20_000 / 50;
const PD_FIELDS: &[NvmField] = &[
    NvmField::new("VBUS_DISCH_DISABLE", 0xc9, 0x20, 0),
    NvmField::new("SNK_USB_COMM_CAPABLE", 0xda, 0x01, 0),
    NvmField::new("SNK_PDO_NUMB", 0xda, 0x06, 2 << 1),
    NvmField::new("SNK_UNCONS_POWER", 0xda, 0x08, 0),
    NvmField::new("I_SNK_PDO1", 0xda, 0xf0, 1 << 4),
    NvmField::new("I_SNK_PDO2", 0xdc, 0x0f, 11),
    NvmField::new("V_SNK_PDO2[1:0]", 0xe0, 0xc0, ((PDO2_50MV & 3) << 6) as u8),
    NvmField::new("V_SNK_PDO2[9:2]", 0xe1, 0xff, (PDO2_50MV >> 2) as u8),
    NvmField::new("POWER_OK_CFG", 0xe4, 0x60, 2 << 5),
    NvmField::new("POWER_ONLY_ABOVE_5V", 0xe6, 0x08, 0x08),
    NvmField::new("REQ_SRC_CURRENT", 0xe6, 0x10, 0),
];

type Nvm = [u8; 40];

fn load_nvm(path: &Path) -> Result<Nvm> {
    let bytes = read_bounded(path, 40)?;
    let dump: Nvm = bytes
        .try_into()
        .map_err(|_| anyhow::anyhow!("需要恰好 40 字节的原始 NVM 备份"))?;
    // Both states of the discharge mask are admissible before configuration.
    anyhow::ensure!(
        dump[9] & !0x20 == 0x40,
        "不识别的 0xC9 固定位，请核对器件版本和文件格式"
    );
    Ok(dump)
}

fn expected_nvm(mut image: Nvm) -> Nvm {
    for f in PD_FIELDS {
        let byte = &mut image[f.index()];
        *byte = (*byte & !f.mask) | f.bits;
    }
    image
}

fn check_readback(expected: &Nvm, observed: &Nvm) -> Result<()> {
    let diff = expected
        .iter()
        .zip(observed)
        .enumerate()
        .filter(|(_, (wanted, got))| wanted != got)
        .map(|(i, (wanted, got))| format!("0x{:02X} 需 {wanted:02X}，读到 {got:02X}", 0xc0 + i))
        .collect::<Vec<_>>();
    anyhow::ensure!(diff.is_empty(), "U7 回读与预期不符，{}", diff.join(" / "));
    Ok(())
}

pub fn pd_profile(before: Option<&Path>, readback: Option<&Path>) -> Result<Value> {
    let fields = PD_FIELDS
        .iter()
        .map(|f| {
            json!({
                "name":f.name,"address":format!("0x{:02X}",f.address),
                "mask":format!("0x{:02X}",f.mask),"bits":format!("0x{:02X}",f.bits)
            })
        })
        .collect::<Vec<_>>();
    let mut result = json!({
        "part":"STUSB4500","board":"G1 Core","reference":"U7","i2c":"0x28",
        "image_bytes":40,"range":"0xC0..0xE7","fields":fields,
        "sink_pdos":[{"mv":5000,"ma":500},{"mv":20000,"ma":3000}],
        "readback_verified":false,"device_access":false,
        "scope":"仅比较同一颗芯片的配置。保留其余字段，仍需核对工厂备份、实测协商、放电和输入保护。"
    });
    if let Some(path) = before {
        let original = load_nvm(path)?;
        let expected = expected_nvm(original);
        let changes = (0..original.len()).filter(|&i| original[i]!=expected[i]).map(|i| json!({
            "address":format!("0x{:02X}",0xc0+i),
            "before":format!("0x{:02X}",original[i]),"expected":format!("0x{:02X}",expected[i])
        })).collect::<Vec<_>>();
        result["changes"] = json!(changes);
        if let Some(after) = readback {
            check_readback(&expected, &load_nvm(after)?)?;
            result["readback_verified"] = json!(true);
        }
    } else {
        anyhow::ensure!(readback.is_none(), "回读比对需要同一颗 U7 的原始备份");
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn profile_preserves_every_unrelated_bit_and_rejects_each_single_bit_readback_error() {
        let mut mask = [0u8; 40];
        for f in PD_FIELDS {
            assert_eq!(mask[f.index()] & f.mask, 0);
            mask[f.index()] |= f.mask;
        }
        let mut expected_mask = [0; 40];
        for (i, m) in [
            (9, 0x20),
            (26, 0xff),
            (28, 0x0f),
            (32, 0xc0),
            (33, 0xff),
            (36, 0x60),
            (38, 0x18),
        ] {
            expected_mask[i] = m;
        }
        assert_eq!(mask, expected_mask);
        for n in 0..=255 {
            let from = [n; 40];
            let to = expected_nvm(from);
            assert_eq!(to, expected_nvm(to));
            for (i, byte) in to.iter().enumerate() {
                assert_eq!((n ^ byte) & !mask[i], 0);
            }
            assert_eq!(to[9] & 32, 0);
            assert_eq!(to[26], 0x14);
            assert_eq!(to[28] & 15, 11);
            assert_eq!((u16::from(to[33]) * 4 + u16::from(to[32] >> 6)) * 50, 20000);
            assert_eq!(to[36] & 0x60, 0x40);
            assert_eq!(to[38] & 0x18, 0x08);
        }
        let image = expected_nvm([0xa5; 40]);
        check_readback(&image, &image).unwrap();
        for i in 0..320 {
            let mut changed = image;
            changed[i / 8] ^= 1 << (i % 8);
            assert!(check_readback(&image, &changed).is_err());
        }
    }
}
