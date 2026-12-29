#!/usr/bin/env bash
# 默认执行 --check-artifacts，用已编译的 g1ctl 验证交付物，无需 Rust。
# --rebuild-check 用本机依赖缓存、公钥和源代码离线重建、逐字节比对。
# 上述两种检查均不生成密钥、不改交付物、不打开设备。
# 只有显式传 --default 或 --bench-io 才重新生成临时密钥并替换对应样机包。
# 依赖已安装的 rustup target add riscv32imc-unknown-none-elf
# 以及 rustup component add llvm-tools-preview、OpenSSL、xxd 和 Python 3。
set -euo pipefail
cd "$(dirname "$0")/.."
exercise_host() {
    # Run the same CLI used by the desktop distribution. Each invocation opens
    # a new simulator, with the build's public key and the actual target binary.
    # Do not open a serial device or use the synthetic --demo image in this test.
    python3 - "$@" <<'PY'
from pathlib import Path
import hashlib, json, subprocess, sys, tempfile

ctl, folder, *other_keys = (Path(arg).resolve() for arg in sys.argv[1:])
key = folder / "public.hex"
candidate = folder / "app-2.g1up"

def invoke(*args, public=key, reject=None):
    proc = subprocess.run([ctl, "--public-key", public, *args],
                          capture_output=True, timeout=30)
    if reject is not None:
        # An OS error, panic or invalid CLI syntax must not count as rejection.
        if proc.returncode != 1 or proc.stdout or not json.loads(proc.stderr).get("error"):
            raise SystemExit(f"expected g1ctl to reject {reject}: {proc!r}")
        print(f"PASS g1ctl rejected {reject}")
        return
    if proc.returncode:
        raise SystemExit(f"g1ctl {args!r}: {proc.stderr.decode()}")
    return json.loads(proc.stdout)

def verify_package(version):
    image = (folder / f"app-{version}.bin").read_bytes()
    summary = invoke("verify", folder / f"app-{version}.g1up")
    if not (summary["verified"] and summary["version"] == version
            and summary["board_id"] == int.from_bytes(b"G1V3", "little")
            and summary["image_len"] == len(image)
            and summary["sha256"] == hashlib.sha256(image).hexdigest()):
        raise SystemExit(f"signed package mismatch: {summary!r}")
    return summary

# Each simulation starts at the confirmed version 1. Only a successful
# confirmation can make version 2 permanent. Rollback needs a second reboot.
verify_package(1)
summary = verify_package(2)
length = summary["image_len"]
for addr in (1, 2):
    for flag, phase, stable, reboots in [
        ("--confirm", "confirmed", 2, 1), ("--rollback", "rolled_back", 1, 2)
    ]:
        data = invoke("ota", str(addr), "--image", candidate, flag)
        result, traffic = data["result"], data["traffic"]
        device = result["device"]
        if not (data["simulated"] and not data["bench_io_requested"]
                and result["target"]["addr"] == addr and result["phase"] == phase
                and result["reboot_ack"] == [True] * reboots and result["package"] == summary
                and device["phase"] == "Idle" and device["candidate"] == device["next_offset"] == 0
                and device["confirmed"] == device["running"] == stable
                and result["chunks"] == (length + 239) // 240
                and traffic["invalid"] == traffic["discarded"] == traffic["events_lost"] == 0):
            raise SystemExit(f"g1ctl simulated OTA mismatch: {data!r}")
        print(f"PASS g1ctl offline addr={addr} image={length} chunks={result['chunks']} {phase}={stable}")

for other in other_keys:
    invoke("ota", "1", "--image", candidate, "--confirm", public=other, reject="other profile key")
invoke("ota", "2", "--image", folder / "app-1.g1up", "--confirm", reject="same version")
with tempfile.TemporaryDirectory() as tmp:
    copy = Path(tmp) / "invalid.g1up"
    payload = bytearray(candidate.read_bytes())
    copy.write_bytes(payload[:-1])
    invoke("verify", copy, reject="truncated package")
    payload[-1] ^= 1
    copy.write_bytes(payload)
    invoke("ota", "2", "--image", copy, "--confirm", reject="damaged image")
PY
}

target=riscv32imc-unknown-none-elf
build_board() {
    # 仅用于不接板的交叉编译检查。生产必须另行提供 USB ID 和公钥。
    G1_VERIFY_KEY_HEX="$(cat "$1")" G1_USB_VID=1209 G1_USB_PID=0001 G1_BUILD_NUMBER="$2" \
        cargo build --manifest-path firmware/board/Cargo.toml --locked --release \
            --target "$target" --bins --features "$3" --target-dir "$board_target"
}

rebuild_profile() {
    local dir=$1 features=$2 stage
    for stage in 1 2; do
        build_board "$dir/public.hex" "$stage" "$features"
        "$llvm/llvm-objcopy" -O binary "$src/g1-boot" "$tmp/boot.bin"
        "$llvm/llvm-objcopy" -O binary "$src/g1-app" "$tmp/app.bin"
        cmp "$dir/boot.bin" "$tmp/boot.bin"
        cmp "$dir/app-$stage.bin" "$tmp/app.bin"
        echo "PASS $dir build=$stage boot.bin app-$stage.bin"
    done
    # Recreate the exact programmed bytes and exercise the device-side
    # memory model with the original signatures. No signing key is needed.
    local factory="$tmp/${dir##*/}-factory"
    cargo run --release --locked --manifest-path firmware/Cargo.toml --features sim --example factory -- \
        "$dir/public.hex" "$tmp/boot.bin" "$dir/app-1.g1up" "$factory" "$dir/app-2.g1up"
    cmp "$dir/factory/ch32-0x08000000.bin" "$factory/ch32-0x08000000.bin"
    cmp "$dir/factory/w25-0x000000.bin" "$factory/w25-0x000000.bin"
    echo "PASS $dir factory CH32 + W25"
}

check_profiles() {
    local profile dir other features
    for profile in bench bench-io; do
        dir="firmware/artifacts/$profile"
        if [ "$profile" = bench ]; then
            features=""; other=bench-io
        else
            features=bench-io; other=bench
        fi
        ( cd "$dir" && shasum -a 256 --check SHA256SUMS )
        if [ "$1" = --rebuild-check ]; then
            rebuild_profile "$dir" "$features"
        fi
        exercise_host "$ctl" "$dir" "firmware/artifacts/$other/public.hex"
    done
}

usage() {
    echo "usage: ./firmware/verify.sh [--check-artifacts|--rebuild-check|--default|--bench-io]"
    echo "  --check-artifacts    默认。校验两套交付物，用 desktop/dist/g1ctl 或 G1CTL 做离线升级测试"
    echo "  --rebuild-check      离线重建 CLI、固件及工厂镜像，校验交付物和升级流程，保留原密钥与签名"
    echo "  --default            生成新临时密钥，替换 bench 样机包"
    echo "  --bench-io           生成新临时密钥，替换 bench-io 样机包"
}
if [ "$#" -eq 0 ]; then
    set -- --check-artifacts
elif [ "$#" -gt 1 ]; then
    usage >&2; exit 2
fi
case "$1" in
    -h|--help) usage; exit 0 ;;
    --default) features=""; out=firmware/artifacts/bench ;;
    --bench-io) features=bench-io; out=firmware/artifacts/bench-io ;;
    --check-artifacts)
        ctl=${G1CTL:-desktop/dist/g1ctl}
        check_profiles "$1"
        exit 0 ;;
    --rebuild-check) ;;
    *) usage >&2; exit 2 ;;
esac
llvm="$(rustc --print sysroot)/lib/rustlib/$(rustc -vV | sed -n 's/^host: //p')/bin"
if [ ! -x "$llvm/llvm-objcopy" ]; then
    echo "rustup component add llvm-tools-preview" >&2; exit 1
fi
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
if [ "${1:-}" = --rebuild-check ]; then
    export CARGO_NET_OFFLINE=true CARGO_TARGET_DIR="$tmp/target"
fi
board_target=${CARGO_TARGET_DIR:-firmware/board/target}
src="$board_target/$target/release"
ctl="${CARGO_TARGET_DIR:-desktop/target}/debug/g1ctl"
if [ "${1:-}" = --rebuild-check ]; then
    cargo build --manifest-path desktop/Cargo.toml --locked -p g1ctl
    check_profiles "$1"
    exit 0
fi
export CARGO_NET_GIT_FETCH_WITH_CLI=true
cargo test --manifest-path protocol/Cargo.toml --locked
cargo test --manifest-path firmware/Cargo.toml --locked --release --features sim
cargo check --manifest-path firmware/Cargo.toml --locked --target "$target"
cargo build --manifest-path desktop/Cargo.toml --locked -p g1ctl
umask 077
mkdir -p "$tmp/build"
openssl genpkey -algorithm Ed25519 -outform DER -out "$tmp/key.der"
# RFC 8410 的无附加属性 PKCS#8 Ed25519 和 SubjectPublicKeyInfo 末尾各是 32 字节。
[ "$(wc -c < "$tmp/key.der")" -eq 48 ]
tail -c 32 "$tmp/key.der" > "$tmp/seed"
openssl pkey -in "$tmp/key.der" -inform DER -pubout -outform DER | tail -c 32 | xxd -p -c 32 > "$tmp/build/public.hex"
for stage in 1 2; do
    build_board "$tmp/build/public.hex" "$stage" "$features"
    if [ "$stage" = 1 ]; then
        cp "$src/g1-boot" "$tmp/build/g1-boot.elf"
        "$llvm/llvm-objcopy" -O binary "$src/g1-boot" "$tmp/build/boot.bin"
    fi
    cp "$src/g1-app" "$tmp/build/g1-app-$stage.elf"
    "$llvm/llvm-objcopy" -O binary "$src/g1-app" "$tmp/build/app-$stage.bin"
    "$ctl" pack --input "$tmp/build/app-$stage.bin" --key "$tmp/seed" --version "$stage" --output "$tmp/build/app-$stage.g1up"
    "$ctl" verify --public-key "$tmp/build/public.hex" "$tmp/build/app-$stage.g1up"
done
! cmp -s "$tmp/build/app-1.bin" "$tmp/build/app-2.bin" || exit 1
rm -f -- "$tmp/seed" "$tmp/key.der"
cargo run --release --locked --manifest-path firmware/Cargo.toml --features sim --example factory -- "$tmp/build/public.hex" "$tmp/build/boot.bin" "$tmp/build/app-1.g1up" "$tmp/build/factory" "$tmp/build/app-2.g1up" | tee "$tmp/build/entry.txt"
exercise_host "$ctl" "$tmp/build" | tee -a "$tmp/build/entry.txt"
(
    cd "$tmp/build"
    "$llvm/llvm-size" *.elf | tee sizes.txt
    "$llvm/llvm-objdump" -h *.elf > sections.txt
    "$llvm/llvm-objdump" -d --section=.init *.elf >> entry.txt
    for elf in *.elf; do
        "$llvm/llvm-objdump" -d --section=.text "$elf" | sed -n '1,18p' >> entry.txt
    done
    [ "$(wc -c < boot.bin)" -le 65536 ]
    [ "$(wc -c < app-1.bin)" -le 163840 ]
    [ "$(wc -c < app-2.bin)" -le 163840 ]
    shasum -a 256 *.elf *.bin *.g1up public.hex factory/*.bin sizes.txt entry.txt sections.txt > SHA256SUMS
    shasum -a 256 --check SHA256SUMS
)
# 只替换本脚本定义的构建物，保留目录中的其他内容。
mkdir -p "$out/factory"
cp "$tmp/build/factory/"*.bin "$out/factory/"
cp "$tmp/build/"*.elf "$tmp/build/"*.bin "$tmp/build/"*.g1up "$tmp/build/public.hex" "$tmp/build/"*.txt "$tmp/build/SHA256SUMS" "$out/"
echo "交叉构建与真实签名包回环已验证于 ${out}，尚未上板；临时签名种子已清理。"
