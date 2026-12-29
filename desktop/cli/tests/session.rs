use serde_json::{Value, json};
use std::{
    io::{BufRead, BufReader, Write},
    process::{Child, Command, Output, Stdio},
    thread,
    time::{Duration, Instant},
};

const IO_UID: &str = "10000000000000000000000000000002";

fn command(args: &[&str]) -> Command {
    let mut cmd = Command::new(env!("CARGO_BIN_EXE_g1ctl"));
    cmd.arg("session")
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    cmd
}

fn batch(args: &[&str], data: &str, ok: bool) -> Vec<Value> {
    let mut child = command(args).spawn().unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(data.as_bytes())
        .unwrap();
    let output = child.wait_with_output().unwrap();
    assert_eq!(output.status.success(), ok, "{args:?} {output:?}");
    assert_eq!(output.stderr.is_empty(), ok, "{output:?}");
    let results: Vec<Value> = String::from_utf8(output.stdout)
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    for (i, item) in results.iter().enumerate() {
        assert_eq!(item["line"], i + 1);
        assert_eq!(item["ok"], item.get("result").is_some());
        assert_ne!(item["ok"], item.get("error").is_some());
    }
    results
}

#[test]
fn offline_layout_round_trips_through_one_session_without_driving_pins() {
    let plan = |args: &[&str], ok| {
        let out = Command::new(env!("CARGO_BIN_EXE_g1ctl"))
            .arg("layout")
            .args(args)
            .output()
            .unwrap();
        assert_eq!(out.status.success(), ok, "{args:?} {out:?}");
        if ok {
            serde_json::from_slice::<Value>(&out.stdout).unwrap()
        } else {
            Value::Null
        }
    };
    let full = plan(&[], true);
    assert_eq!(full["pins"].as_array().unwrap().len(), 38);
    assert!(full["focus"].is_null());
    assert_eq!(full["preview_only"], true);
    let f = plan(&["--pin", "J3.14"], true);
    assert_eq!(
        f["focus"],
        json!({"pin":"J3.14","label":"IO0","hole":"B19","free_hole":"A19","led_bit":18})
    );
    assert_eq!(f["mask"], "0x000000000040000");
    let r = plan(
        &[
            "--usb", "left", "--rows", "ai", "--first", "12", "--pin", "J2.1",
        ],
        true,
    );
    assert_eq!(r["focus"]["hole"], "A30");
    assert!(r["focus"]["free_hole"].is_null());
    for args in [
        ["--pin", "IO0"],
        ["--first", "13"],
        ["--rows", "aj"],
        ["--usb", "top"],
        ["--serial", "/nonexistent/g1/must-not-open"],
    ] {
        plan(&args, false);
    }
    let commands = [
        json!({"op":"guides","addr":2,"mask":full["mask"]}),
        json!({"op":"read","addr":2}),
        json!({"op":"guides","addr":2,"mask":f["mask"]}),
        json!({"op":"read","addr":2}),
        json!({"op":"stop"}),
    ]
    .map(|line| format!("{line}\n"))
    .concat();
    let items = batch(&[], &commands, true);
    assert_eq!(items.len(), 5);
    for (i, v) in [(1, full), (3, f)] {
        let observed = &items[i]["result"]["telemetry"];
        assert_eq!(observed["guides"]["value"], v["mask"]);
        let pins = observed["pins"].as_array().unwrap();
        assert_eq!(pins.len(), 8);
        assert!(pins.iter().all(|p| p["mode"]["value"] == "HighImpedance"));
    }
}

#[test]
fn interactive_readback_persists_but_open_drain_times_out_without_renewal() {
    let mut child = command(&[]).spawn().unwrap();
    let mut input = child.stdin.take().unwrap();
    let mut output = BufReader::new(child.stdout.take().unwrap());
    let mut request = |op: Value| {
        writeln!(input, "{op}").unwrap();
        let mut response = String::new();
        output.read_line(&mut response).unwrap();
        let v: Value = serde_json::from_str(&response).unwrap();
        assert_eq!(v["ok"], true, "{v}");
        assert_eq!(v["simulated"], true);
        assert_eq!(v["run_signal"], "Emulated");
        v["result"].clone()
    };
    assert_eq!(
        request(json!({"op":"discover"}))["profiles"]
            .as_array()
            .unwrap()
            .len(),
        4
    );
    let mask = "0x800000000000001";
    let set = request(json!({"op":"guides","addr":2,"mask":mask}));
    assert_eq!(set["guides"]["value"], mask);
    assert_eq!(set["target"]["uid"], IO_UID);
    let input_mode = request(json!({"op":"gpio","addr":2,"pin":3,"mode":"input"}));
    assert_eq!(input_mode["observed"]["mode"]["value"], "Input");
    let low = request(json!({"op":"gpio","addr":2,"pin":3,"mode":"pull-low","allow_drive":true}));
    assert_eq!(low["observed"]["level"]["value"], "Low");
    let read = json!({"op":"read","addr":2});
    let first = request(read.clone());
    assert_eq!(first["target"], set["target"]);
    assert_eq!(first["telemetry"]["pins"][3]["mode"]["value"], "OpenDrain");
    thread::sleep(Duration::from_millis(360));
    let after = request(read);
    assert_eq!(
        after["telemetry"]["pins"][3]["mode"]["value"],
        "HighImpedance"
    );
    assert_eq!(after["telemetry"]["guides"]["value"], mask);
    let release = request(json!({"op":"gpio","addr":2,"pin":3,"mode":"release"}));
    assert_eq!(release["observed"]["level"]["value"], "High");
    request(json!({"op":"gpio","addr":2,"pin":3,"mode":"hiz"}));
    request(json!({"op":"identify","addr":1,"ms":100}));
    request(json!({"op":"integration","addr":4,"ms":40}));
    assert_eq!(
        request(json!({"op":"read","addr":4}))["telemetry"]["exposure_ms"]["value"],
        40
    );
    request(json!({"op":"quit"}));
    assert!(child.wait().unwrap().success());
    assert!(output.fill_buf().unwrap().is_empty());
}

#[test]
fn stop_all_is_a_terminal_barrier_and_eof_has_no_unsolicited_output() {
    let replies = batch(
        &["--uid", IO_UID],
        concat!(
            "{\"op\":\"guides\",\"addr\":2,\"mask\":\"01\"}\n",
            "{\"op\":\"stop\"}\n",
            "{\"op\":\"gpio\",\"addr\":2,\"pin\":0,\"mode\":\"pull-low\",\"allow_drive\":true}\n"
        ),
        true,
    );
    assert_eq!(replies.len(), 2);
    let acks = replies[1]["result"]["acknowledged"].as_array().unwrap();
    assert_eq!(acks.len(), 4);
    assert_eq!(acks[0]["addr"], 4);
    assert_eq!(acks[3]["addr"], 1);
    let next = batch(&[], "{\"op\":\"read\",\"addr\":2}\n", true);
    assert_eq!(next.len(), 1);
    assert_eq!(
        next[0]["result"]["telemetry"]["guides"]["value"],
        "0x000000000000000"
    );
    assert!(batch(&[], "", true).is_empty());
}

#[test]
fn invalid_lines_are_terminal_before_next_command_or_side_effect() {
    for op in [
        r#"{"op":"gpio","addr":2,"pin":0,"mode":"pull-low"}"#,
        r#"{"op":"gpio","addr":2,"pin":8,"mode":"input"}"#,
        r#"{"op":"guides","addr":2,"mask":"1000000000000000"}"#,
        r#"{"op":"guides","addr":2,"mask":1}"#,
        r#"{"op":"read","addr":2,"addr":1}"#,
        r#"{"op":"read","addr":1}"#,
        r#"{"op":"stop","addr":2}"#,
        r#"{"op":"ota","addr":2}"#,
        "{",
        &" ".repeat(2048),
    ] {
        let v = batch(
            &["--uid", IO_UID],
            &format!("{op}\n{{\"op\":\"stop\"}}\n"),
            false,
        );
        assert_eq!(v.len(), 1, "{op}");
        assert_eq!(v[0]["ok"], false);
    }
    let v = batch(&[], r#"{"op":"stop"}"#, false);
    assert!(v[0]["error"].as_str().unwrap().contains("换行"));
    let at_limit = format!("{:2047}\n", r#"{"op":"quit"}"#);
    assert_eq!(batch(&[], &at_limit, true).len(), 1);
}

fn bounded_exit(mut child: Child) -> Output {
    let until = Instant::now() + Duration::from_secs(4);
    while child.try_wait().unwrap().is_none() {
        if Instant::now() >= until {
            child.kill().unwrap();
            child.wait().unwrap();
            panic!("blocked pipe prevented shutdown");
        }
        thread::sleep(Duration::from_millis(10));
    }
    let out = child.wait_with_output().unwrap();
    assert!(!out.status.success());
    assert!(serde_json::from_slice::<Value>(&out.stderr).unwrap()["error"].is_string());
    out
}

#[test]
fn partial_request_and_unconsumed_output_have_a_deadline() {
    let mut child = command(&["--idle-ms", "150"]).spawn().unwrap();
    child
        .stdin
        .as_mut()
        .unwrap()
        .write_all(br#"{"op":"stop"}"#)
        .unwrap();
    let out = bounded_exit(child);
    assert!(out.stdout.is_empty());
    assert!(String::from_utf8(out.stderr).unwrap().contains("超时"));
    let mut child = command(&["--idle-ms", "150"]).spawn().unwrap();
    // More replies than a kernel pipe can hold, but the requests fit stdin.
    let data = "{\"op\":\"discover\"}\n".repeat(128);
    child
        .stdin
        .take()
        .unwrap()
        .write_all(data.as_bytes())
        .unwrap();
    let out = bounded_exit(child);
    assert!(!out.stdout.is_empty());
    assert!(String::from_utf8(out.stderr).unwrap().contains("超时"));
}

#[cfg(unix)]
#[test]
fn closed_consumer_is_a_session_failure() {
    use std::os::{fd::OwnedFd, unix::net::UnixStream};
    let (tx, rx) = UnixStream::pair().unwrap();
    drop(rx);
    let mut child = command(&[]).stdout(OwnedFd::from(tx)).spawn().unwrap();
    writeln!(child.stdin.as_mut().unwrap(), r#"{{"op":"read","addr":2}}"#).unwrap();
    bounded_exit(child);
}

#[cfg(unix)]
#[test]
fn explicit_serial_path_uses_pty_and_enforces_write_intent() {
    use g1_links::SimBridge;
    use g1_wire::{Decoder, MAX_WIRE, opcode};
    use serial2::SerialPort;
    use std::os::fd::OwnedFd;
    let (mut master, slave) = SerialPort::pair().unwrap();
    let tty = Command::new("tty")
        .stdin(OwnedFd::from(slave.try_clone().unwrap()))
        .output()
        .unwrap();
    assert!(tty.status.success());
    let path = String::from_utf8(tty.stdout).unwrap();
    let port = ["--serial", path.trim(), "--baud", "115200"];
    master.set_read_timeout(Duration::from_secs(4)).unwrap();
    let gateway = thread::spawn(move || {
        let mut buf = [0u8; 97];
        let mut sim = SimBridge::new([0; 32]);
        let mut decoder = Decoder::new();
        let mut stops = Vec::new();
        while let Ok(n) = master.read(&mut buf) {
            if n == 0 {
                break;
            }
            for &byte in &buf[..n] {
                let Some(frame) = decoder.push(byte).unwrap() else {
                    continue;
                };
                let header = frame.header;
                assert!(!matches!(header.opcode, opcode::CALL | opcode::SET));
                let response = sim.exchange(frame, 1).unwrap();
                if header.opcode == opcode::STOP {
                    stops.push(header.dst);
                    if stops.len() == 1 {
                        continue; // The STOP took effect, but its ACK was lost.
                    }
                }
                let mut wire = [0; MAX_WIRE];
                let len = response.encode(&mut wire).unwrap();
                master.write_all(&wire[..len]).unwrap();
            }
        }
        stops
    });
    let v = batch(
        &port,
        "{\"op\":\"read\",\"addr\":2}\n{\"op\":\"identify\",\"addr\":2,\"ms\":100}\n",
        false,
    );
    assert_eq!(v.len(), 2);
    assert_eq!(v[0]["simulated"], false);
    assert_eq!(v[0]["result"]["target"]["uid"], IO_UID);
    assert!(v[1]["error"].as_str().unwrap().contains("--uid"));
    let pin = [&port[..], &["--uid", IO_UID]].concat();
    let guides = "{\"op\":\"guides\",\"addr\":2,\"mask\":\"01\"}\n";
    let v = batch(&pin, guides, false);
    assert!(v[0]["error"].as_str().unwrap().contains("--bench-io"));
    let v = batch(&[&pin[..], &["--bench-io"]].concat(), guides, false);
    assert!(v[0]["error"].as_str().unwrap().contains("夹具"));
    assert_ne!(v[0]["run_signal"], "Requested");
    let v = batch(
        &pin,
        "{\"op\":\"stop\"}\n{\"op\":\"read\",\"addr\":2}\n",
        false,
    );
    assert_eq!(v.len(), 1);
    assert!(v[0]["error"].as_str().unwrap().contains("未确认停止"));
    drop(slave);
    assert_eq!(gateway.join().unwrap(), [4, 2, 3, 1]);
}
