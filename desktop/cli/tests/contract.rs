use serde_json::Value;
use std::{fs, process::Command};

#[cfg(unix)]
#[test]
fn closed_consumer_does_not_panic_after_an_operation() {
    use std::os::unix::io::OwnedFd;
    use std::os::unix::net::UnixStream;
    let (sender, receiver) = UnixStream::pair().unwrap();
    drop(receiver);
    let out = Command::new(env!("CARGO_BIN_EXE_g1ctl"))
        .arg("discover")
        .stdout(OwnedFd::from(sender))
        .output()
        .unwrap();
    assert!(out.status.success() && out.stderr.is_empty(), "{out:?}");
}

fn run(args: &[&str], ok: bool) -> Value {
    let result = Command::new(env!("CARGO_BIN_EXE_g1ctl"))
        .args(args)
        .output()
        .unwrap();
    assert_eq!(result.status.success(), ok, "{args:?} {result:?}");
    serde_json::from_slice(if ok { &result.stdout } else { &result.stderr }).unwrap()
}
#[test]
fn planning_a_pin_distinguishes_an_exposed_hole_from_housing_clearance() {
    let plan = run(&["layout", "--pin", "J3.14"], true);
    assert_eq!(plan["preview_only"], true);
    assert_eq!(plan["focus"]["hole"], "B19");
    assert_eq!(plan["focus"]["free_hole"], "A19");
    assert_eq!(plan["mask"], "0x000000000040000");
    let fit = &plan["mechanical"];
    assert_eq!(fit["free_hole_center_to_pcb_edge_mm"], 1.27);
    assert_eq!(fit["nominal_gaps"][1]["gap_um"], 95);
    assert_eq!(fit["nominal_gaps"][2]["gap_um"], 0);
    assert_eq!(fit["antenna_to_insert_edge_um"], 10560);
    assert_eq!(fit["antenna_beyond_insert"], false);
    let edge = run(&["layout", "--usb", "left", "--first", "12"], true);
    assert_eq!(edge["mechanical"]["antenna_to_insert_edge_um"], -2140);
    assert_eq!(edge["mechanical"]["antenna_beyond_insert"], true);
    let flipped = run(&["layout", "--pin", "J3.14", "--usb", "left"], true);
    assert!(flipped["focus"]["free_hole"].is_null());
}

#[test]
fn simulation_is_explicit_and_side_effects_require_correct_intent() {
    let v = run(&["read", "4"], true);
    assert_eq!(v["simulated"], true);
    assert_eq!(v["result"]["telemetry"]["illuminance_mlx"]["value"], 38420);
    run(&["gpio", "2", "0", "pull-low"], false);
    run(&["gpio", "2", "0", "pull-low", "--allow-drive"], true);
    run(&["integration", "4", "15"], false);
    run(
        &[
            "--uid",
            "10000000000000000000000000000001",
            "integration",
            "4",
            "30",
        ],
        false,
    );
    run(&["--serial", "/nonexistent/g1/port", "read", "2"], false);
    let v = run(&["ota", "1", "--demo", "--rollback"], true);
    assert_eq!(v["result"]["phase"], "rolled_back");
}
#[test]
fn fixture_intent_is_checked_before_any_port_is_opened() {
    let physical = [
        "--serial",
        "/nonexistent/g1/would-never-open",
        "--uid",
        "10000000000000000000000000000002",
    ];
    for (command, expected) in [
        (&["--bench-io", "read", "1"][..], "--bench-io"),
        (&["gpio", "2", "3", "input"][..], "--bench-io"),
        (
            &["--bench-io", "gpio", "2", "3", "pull-low"][..],
            "--allow-drive",
        ),
        (&["ota", "2", "--demo"][..], "示例固件"),
    ] {
        let args = [&physical[..], command].concat();
        let out = run(&args, false);
        assert!(out["error"].as_str().unwrap().contains(expected), "{out}");
    }
}
#[test]
fn clear_fault_requires_physical_root_uid_and_separate_maintenance_intent() {
    let path = "/nonexistent/g1/must-not-open";
    let uid = "10000000000000000000000000000001";
    for args in [
        vec!["clear-fault", "1", "--maintenance"],
        vec!["--uid", uid, "clear-fault", "1", "--maintenance"],
        vec!["--serial", path, "clear-fault", "1", "--maintenance"],
        vec!["--serial", path, "--uid", uid, "clear-fault", "1"],
        vec![
            "--serial",
            path,
            "--uid",
            uid,
            "clear-fault",
            "2",
            "--maintenance",
        ],
        vec![
            "--serial",
            path,
            "--uid",
            uid,
            "--bench-io",
            "clear-fault",
            "1",
            "--maintenance",
        ],
    ] {
        let out = run(&args, false);
        assert!(
            out["error"]
                .as_str()
                .unwrap()
                .contains("clear-fault 1 --maintenance"),
            "{out}"
        );
    }
    let out = run(
        &[
            "--serial",
            path,
            "--uid",
            "01",
            "clear-fault",
            "1",
            "--maintenance",
        ],
        false,
    );
    assert!(out["error"].as_str().unwrap().contains("32 个十六进制字符"));
}
#[test]
fn pd_profile_is_offline_and_compares_the_whole_device_specific_dump() {
    let info = run(&["pd-profile"], true);
    assert_eq!(info["readback_verified"], false);
    assert_eq!(info["device_access"], false);
    assert_eq!(info["sink_pdos"][1]["mv"], 20000);
    assert!(info.get("changes").is_none());
    let root = std::env::temp_dir().join(format!("g1ctl-profile-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let before = root.join("before.bin");
    let after = root.join("after.bin");
    let args = [
        "pd-profile",
        "--before",
        before.to_str().unwrap(),
        "--readback",
        after.to_str().unwrap(),
    ];
    let mut raw = [0x55; 40];
    raw[9] = 0x60;
    raw[36] = 0x35;
    fs::write(&before, raw).unwrap();
    let plan = run(&args[..3], true);
    assert_eq!(plan["changes"].as_array().unwrap().len(), 7);
    assert_eq!(plan["readback_verified"], false);
    let mut programmed = raw;
    for (i, byte) in [
        (9, 0x40),
        (26, 0x14),
        (28, 0x5b),
        (32, 0x15),
        (33, 0x64),
        (36, 0x55),
        (38, 0x4d),
    ] {
        programmed[i] = byte;
    }
    fs::write(&after, programmed).unwrap();
    let response = run(&args, true);
    assert_eq!(response["readback_verified"], true);
    programmed[7] ^= 0x04;
    fs::write(&after, programmed).unwrap();
    assert!(
        run(&args, false)["error"]
            .as_str()
            .unwrap()
            .contains("0xC7")
    );
    for invalid in [
        vec![0xff; 40],
        vec![0; 40],
        raw[..39].to_vec(),
        vec![0x40; 41],
    ] {
        fs::write(&after, invalid).unwrap();
        run(&args, false);
    }
    assert!(
        run(&["--serial", "/nonexistent/g1/test", "pd-profile"], false)["error"]
            .as_str()
            .unwrap()
            .contains("离线命令")
    );
    assert_eq!(fs::read(&before).unwrap(), raw);
    fs::remove_dir_all(root).unwrap();
}
#[test]
fn pack_verify_transfer_and_reject_tampering_without_overwriting() {
    let root = std::env::temp_dir().join(format!("g1ctl-contract-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let path = |name: &str| root.join(name).to_string_lossy().to_string();
    let (seed, bin, pkg, pubkey) = (
        path("test.seed"),
        path("v2.bin"),
        path("v2.g1up"),
        path("test.pub"),
    );
    fs::write(&seed, [37; 32]).unwrap();
    fs::write(&bin, [126; 2015]).unwrap();
    let command = [
        "pack",
        "--input",
        &bin,
        "--version",
        "2",
        "--key",
        &seed,
        "--output",
        &pkg,
    ];
    let v = run(&command, true);
    let key = v["public_key"].as_str().unwrap();
    assert_eq!(key.len(), 64);
    fs::write(&pubkey, format!("{key}\n")).unwrap();
    run(&command, false);
    let verified = run(&["verify", &pkg, "--public-key", &pubkey], true);
    assert_eq!(verified["sha256"], v["sha256"]);
    assert_eq!(verified["image_len"], 2015);
    let updated = run(
        &[
            "ota",
            "2",
            "--image",
            &pkg,
            "--confirm",
            "--public-key",
            &pubkey,
        ],
        true,
    );
    assert_eq!(updated["result"]["device"]["confirmed"], 2);
    let reverted = run(
        &[
            "ota",
            "2",
            "--image",
            &pkg,
            "--rollback",
            "--public-key",
            &pubkey,
        ],
        true,
    );
    assert_eq!(reverted["simulated"], true);
    assert_eq!(reverted["result"]["phase"], "rolled_back");
    assert_eq!(reverted["result"]["device"]["confirmed"], 1);
    assert_eq!(reverted["result"]["device"]["running"], 1);
    assert_eq!(reverted["result"]["device"]["candidate"], 0);
    assert_eq!(reverted["result"]["chunks"], 9);
    let mut damaged = fs::read(&pkg).unwrap();
    damaged[113] ^= 1;
    fs::write(&pkg, &damaged).unwrap();
    run(&["verify", &pkg, "--public-key", &pubkey], false);
    run(
        &[
            "ota",
            "2",
            "--image",
            &pkg,
            "--rollback",
            "--public-key",
            &pubkey,
        ],
        false,
    );
    fs::remove_dir_all(&root).unwrap();
}
