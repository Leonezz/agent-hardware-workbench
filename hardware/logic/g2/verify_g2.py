#!/usr/bin/env python3
"""Verify both G2 RTL profiles in temporary files. Requires Icarus and Yosys.

No device access, FPGA programming, vendor mapping or bitstream generation.
Use --report PATH for a machine-readable summary. The default simulation
scales millisecond timers. SAT and synthesis always use the 12 MHz constants.
"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


HERE = Path(__file__).resolve().parent
SOURCES = ("guard_g2.v", "test_guard_g2.sv", "verify_g2.py",
           "guard_g2.adc", "guard_g2.sdc", "ef2_pins.csv")


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def run(work, *cmd):
    env = dict(os.environ, YOWASP_MOUNT="/=" + str(work))
    task = subprocess.run(cmd, cwd=work, env=env, text=True, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    require(task.returncode == 0, f"{' '.join(cmd)}\n{task.stdout[-4500:]}")
    return task.stdout


def yosys(work, *commands):
    return run(work, "yosys", "-Q", "-p", "; ".join(commands))


def pins(work):
    # Inspect port widths and enables before synthesis. Core analysis below
    # keeps input, output and OE separate from the technology-specific pads.
    yosys(work, "read_verilog -defer guard_g2.v", "hierarchy -check -top guard_g2",
          "proc", "write_json ports.json")
    top = json.loads((work / "ports.json").read_text())["modules"]["guard_g2"]
    ports = top["ports"]
    bits = {name if len(p["bits"]) == 1 else f"{name}[{i}]": p["direction"]
            for name, p in ports.items() for i in range(len(p["bits"]))}
    assignments = re.findall(r"^set_pin_assignment \{([^{}]+)\} \{LOCATION=P(\d+);",
                             (work / "guard_g2.adc").read_text(), re.M)
    locations = dict(assignments)
    with (work / "ef2_pins.csv").open() as f:
        rows = [row for row in csv.DictReader(f) if row["rtl_port"]]
    require(len(bits) == len(assignments) == len(rows) == len(set(locations.values())) == 96
            and set(bits) == set(locations) == {r["rtl_port"] for r in rows},
            "RTL / ADC / EF2 pin set mismatch or duplicate pads")
    for row in rows:
        port = row["rtl_port"]
        role = row["electrical"]
        direction = {"bidirectional": "inout", "tri_state": "output"}.get(role, role)
        require(locations[port] == row["pin"] and bits[port] == direction, f"pin mismatch {port}")
    sdc = (work / "guard_g2.sdc").read_text()
    require(locations["clk"] == "126" and
            re.search(r"^create_clock -name clk -period 83\.333 \[get_ports \{clk\}\]", sdc, re.M),
            "expected the 12 MHz reference on P126")

    core = top["cells"]["u"]["connections"]
    for name, port in ports.items():
        if name != "miso":
            require(port["bits"] == core[name.replace("_pin", "_i")], f"pad connection {name}")
    muxes = [c["connections"] for c in top["cells"].values() if c["type"] == "$mux"]
    drivers = {m["Y"][0]: (m["S"][0], m["B"][0]) for m in muxes if m["A"] == ["z"]}
    expected = {ports["miso"]["bits"][0]: (core["miso_oe"][0], core["miso_d"][0])}
    for line, oe, data in (("run", "down", "run_d"), ("sync", "down", "sync_local"),
                           ("trig", "down", "trigger_out"), ("health", "up", "health_d"),
                           ("event", "up", "event_d")):
        for i, pad in enumerate(ports[line + "_pin"]["bits"]):
            expected[pad] = (core[oe][i], core[data][i if line == "trig" else 0])
    require(len(muxes) == len(drivers) == 21 and drivers == expected, "sideband / MISO OE mapping")
    return dict(ports=len(bits), tri_state_pads=len(drivers), clock_pin=126, period_ns=83.333)


def simulate(work, power, ticks, smoke=False):
    bench = f"bench{power}_{int(smoke)}"
    run(work, "iverilog", "-g2012", "-Wall", "-s", "test_guard_g2",
        f"-Ptest_guard_g2.FIT_POWER={power}", f"-Ptest_guard_g2.TICKS_PER_MS={ticks}",
        f"-Ptest_guard_g2.CLOCK_SMOKE={int(smoke)}",
        "-o", bench, "guard_g2.v", "test_guard_g2.sv")
    log = run(work, "vvp", bench)
    matched = re.search(rf"^PASS FIT_POWER={power} clocks_per_ms={ticks} frames=(\d+) checks=(\d+)$", log, re.M)
    require(matched, log[-1500:])
    return dict(FIT_POWER=power, test="clock_smoke" if smoke else "fault_matrix",
                clocks_per_ms=ticks, frames=int(matched[1]), checks=int(matched[2]))


def synthesize(work, power):
    target = f"core{power}.json"
    yosys(work, "read_verilog guard_g2.v", f"hierarchy -check -top guard_g2_core -chparam FIT_POWER {power}",
          "synth -flatten -top guard_g2_core -lut 4", "check -assert", "stat", f"write_json {target}")
    core = json.loads((work / target).read_text())["modules"]["guard_g2_core"]
    cells = core["cells"].values()
    counts = Counter(c["type"] for c in cells)
    flops = [c for c in cells if "DFF" in c["type"]]
    require(len(flops) + counts["$lut"] + counts["$scopeinfo"] == len(cells)
            and len(flops) and counts["$lut"], f"unaccounted cell types {counts}")
    require(all(c["connections"]["C"] == core["ports"]["clk"]["bits"] for c in flops),
            "unexpected register clock")
    tied = 0
    for name, width in (("export_main", 4), ("export_aux", 4), ("rx_kill", 4), ("enable5", 1)):
        signals = core["ports"][name]["bits"]
        if power:
            require(len(signals) == width and all(isinstance(b, int) for b in signals), f"missing {name}")
        else:
            require(signals == ["0"] * width, f"{name} must be tied low")
            tied += width
    return dict(FIT_POWER=power, generic_LUT4=counts["$lut"], flip_flops=len(flops),
                literal_safe_zero_bits=tied)


def prove(work, power, clocked):
    flags = "-D G2_CLOCKED" if clocked else ""
    commands = [f"read_verilog -formal -sv {flags} guard_g2.v",
                f"hierarchy -check -top guard_g2_core -chparam FIT_POWER {power}",
                "proc", "flatten", "async2sync" if clocked else "chformal -lower",
                "opt_clean", "check -assert", "select -assert-none t:$assume t:$dlatch",
                "select -assert-any t:$*ff*", "select -assert-min 15 t:$assert", "stat"]
    if clocked:
        commands.append("sat -verify -prove-asserts -tempinduct -seq 1 -maxsteps 8 -timeout 90 -show-ports")
    else:
        commands += ["cutpoint t:$*ff*", "opt_clean", "select -assert-none t:$*ff*",
                     "sat -verify -prove-asserts -show-ports"]
        witnesses = ["permit_out"] + (["export_main", "export_aux", "rx_kill", "enable5"] if power else [])
        commands += [f"sat -falsify -prove {signal} 0" for signal in witnesses]
        local = ["enable3", "permit_out", "up"] + (["rx_kill", "enable5"] if power else [])
        commands += [f"sat -falsify -set fault_n 0 -prove {signal} 0" for signal in local]
    log = yosys(work, *commands)
    count = int(re.search(r"^\s*(\d+)\s+\$assert$", log, re.M)[1])
    row = dict(FIT_POWER=power, method="induction" if clocked else "combinational", assertions=count)
    if clocked:
        require(count >= 70 and "Induction step proven: SUCCESS!" in log, log[-1500:])
        row["induction_length"] = int(re.findall(r"Base case for induction length (\d+) proven", log)[-1])
    else:
        require("SAT proof finished - no model found: SUCCESS!" in log, log[-1500:])
        row["free_state_nonzero_witnesses"] = witnesses
        row["extension_off_nonzero_witnesses"] = local
    return row


def verify(work, ticks):
    for name in SOURCES:
        shutil.copyfile(HERE / name, work / name)
    jobs = {"pins": [(pins,)], "simulation": [(simulate, 0, ticks), (simulate, 1, ticks),
                                              (simulate, 1, 12000, True)],
            "synthesis": [(synthesize, p) for p in (0, 1)],
            "rtl_proofs": [(prove, p, clocked) for p in (0, 1) for clocked in (False, True)]}
    report = dict(target="EF2L15LG144B", default_FIT_POWER=0, nominal_clock_Hz=12000000)
    with ThreadPoolExecutor(max_workers=3) as pool:
        pending = {key: [pool.submit(fn, work, *args) for fn, *args in tasks] for key, tasks in jobs.items()}
        for key, futures in pending.items():
            report[key] = [f.result() for f in futures]
    report["pins"] = report["pins"][0]
    report["versions"] = {tool: next(line for line in run(work, tool, "-V").splitlines()
                                      if line.startswith(("Yosys ", "Icarus ")))
                          for tool in ("iverilog", "vvp", "yosys")}
    report["source_sha256"] = {name: hashlib.sha256((work / name).read_bytes()).hexdigest() for name in SOURCES}
    require(all((work / name).read_bytes() == (HERE / name).read_bytes() for name in SOURCES),
            "inputs changed during the run")
    report["scope"] = [
        "Pin-level RTL simulation uses the indicated clocks per millisecond and 24 guard clocks per SCK.",
        "Generic core synthesis and SAT use 12000 clocks/ms. The 21 pad tri-states are checked before synthesis.",
        "PWR_FAULT_N denotes extension readiness. Tests distinguish loss of outgoing power from loss of the local or parent supply.",
        "Free-state SAT witnesses establish satisfiability only. Induction uses two-state async2sync with unrestricted inputs.",
        "No TD device mapping, placement, timing closure, bitstream, analog, metastability or board validation.",
    ]
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--simulation-ticks", type=int, choices=(128, 512, 12000), default=128)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="guard-g2-") as directory:
        result = json.dumps(verify(Path(directory).resolve(), args.simulation_ticks), indent=2) + "\n"
    if args.report:
        args.report.write_text(result)
    print(result, end="")
