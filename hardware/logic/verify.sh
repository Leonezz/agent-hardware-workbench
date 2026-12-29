#!/usr/bin/env bash
# Requires Icarus, Yosys, nextpnr-ice40, IceStorm, the Rust toolchain and Python 3.
# No programming or hardware access. Only the non-exporting image is packaged.
set -euo pipefail
cd "$(dirname "$0")"
out=../output/guard
tmp="$(mktemp -d)"
trap 'rm -rf -- "$tmp"' EXIT
mkdir -p "$out"
export PYTHONDONTWRITEBYTECODE=1
(cd ..; python3 -m design.guard) > "$tmp/pins"
cmp guard.pcf "$tmp/pins"
cargo build -q --locked --manifest-path ../../firmware/Cargo.toml -p g1-device \
    --message-format=json > "$tmp/crates"
python3 - "$tmp" <<'PY'
import json,sys,subprocess
from pathlib import Path
tmp=Path(sys.argv[1])
artifacts=[(target["target"]["name"],Path(p)) for line in (tmp/"crates").read_text().splitlines()
           for target in [json.loads(line)] for p in target.get("filenames",[]) if p.endswith(".rlib")]
(lib,)=[p for name,p in artifacts if name=="g1_device"]
dependencies=sorted({"-Ldependency="+str(p.parent) for _,p in artifacts})
subprocess.run(["rustc","--edition=2024","-D","warnings","--extern","g1_device="+str(lib),
                *dependencies,"guard_oracle.rs","-o",str(tmp/"check")],check=True)
PY
for power in 0 1; do
    iverilog -g2012 "-Ptest_guard.FIT_POWER=$power" -s test_guard \
        -o "$tmp/t$power" guard.v test_guard.sv
    vvp "$tmp/t$power" > "$tmp/t$power.log" || { tail -12 "$tmp/t$power.log" >&2; exit 1; }
    awk '/^PASS /{print; ok=1} END{exit !ok}' "$tmp/t$power.log" | tee -a "$tmp/results"
done
"$tmp/check" "$tmp/t0.log" "$tmp/t1.log" | tee -a "$tmp/results"

# Only guard.json is placed and packed. The separate power fixture netlist
# exists solely for the formal checks and is discarded with the temporary files.
(
    cp guard.v guard.pcf test_guard.sv guard_oracle.rs verify.sh "$tmp/"
    cd "$tmp"
    yosys -ql synth.log -p 'read_verilog -D SYNTHESIS -sv guard.v; chparam -set FIT_POWER 0 guard; synth_ice40 -top guard -json guard.json'
    yosys -ql fixture.log -p 'read_verilog -D SYNTHESIS -sv guard.v; hierarchy -top guard -chparam FIT_POWER 1; synth_ice40 -top guard -json fixture.json'
    python3 - <<'PY'
import json,re,subprocess
from pathlib import Path

def require(condition, detail):
    if not condition:
        raise SystemExit(detail)

def observe(netlist, power):
    # Add observation ports to a temporary copy. Leave every cell and all
    # connections intact. The original JSON goes directly to nextpnr.
    top=json.loads(Path(netlist).read_text())['modules']['guard']
    ports=top['ports']
    if not power:
        for name,width in [('intake',4),('export_main',4),('export_aux',4),('enable5',1)]:
            require(ports[name]==dict(direction='output',bits=['0']*width), name+' is not tied low')
    ios={}
    flops=[]
    for cell in top['cells'].values():
        link=cell['connections']
        if cell['type'].startswith('SB_DFF'):
            require(link['C']==ports['clk']['bits'], 'unexpected clock')
        if cell['type']=='SB_DFFR':
            flops.append(link)
        if cell['type']=='SB_IO':
            (pin,)=link['PACKAGE_PIN']
            require(pin not in ios and cell['parameters']['PIN_TYPE']=='101001', 'unexpected SB_IO')
            ios[pin]=link
    require(len(ios)==21, 'expected 20 side buffers and MISO')
    for name in ('run','health','sync','trig','event','miso'):
        pins=ports['miso' if name=='miso' else name+'_pin']['bits']
        for label,field in [('oe','OUTPUT_ENABLE'),('data','D_OUT_0')]:
            if label=='data' and name=='miso':
                continue
            tap=name+'_'+label
            ports[tap]=dict(direction='output', bits=[ios[pin][field][0] for pin in pins])
    if power:
        for rail in ('a','m'):
            bits=[b for i in range(4) for b in top['netnames'][f'dry_{rail}[{i}]']['bits']]
            require(len(bits)==64 and all(isinstance(b,int) for b in bits), 'missing dry counter')
            ports['count_'+rail]=dict(direction='output', bits=bits)
    # The first stage of each async-clear chain feeds only stage 2.
    first=[f for f in flops if f['D']==['1']]
    require(len(first)==1+8*power, 'missing ARM or MAIN/AUX reset synchronizers')
    for f in first:
        loads=[(c['type'],key,c['connections'].get('R')) for c in top['cells'].values()
               for key,bits in c['connections'].items()
               if c['port_directions'][key]=='input' and f['Q'][0] in bits]
        require(loads==[('SB_DFFR','D',f['R'])], 'first synchronizer stage has other fanout')
    Path('observed.json').write_text(json.dumps({'modules':{'guard':top}}))

def prove(power, mapped, clocked):
    stage='ice40' if mapped else 'rtl'
    mode='induction' if clocked else 'combinational'
    flags=f'-DGUARD_POWER={power}'
    probes='sampled lease side_s ctl owner tree primed root_owner fault cut_seen in_cmd out_cmd aux_cmd tx_cmd listen_cmd permit_latched frame_armed'
    if clocked:
        flags+=' -DGUARD_CLOCKED'
        probes+=' request crc_in echo nbits'
        if not mapped:
            flags+=' -DGUARD_INDUCTION'
            probes+=' dry_a_ok dry_m_ok'
    if mapped:
        flags+=' -DGUARD_MAPPED'
        if power and clocked:
            flags+=' -DGUARD_DRY_NETLIST'
        read='read_json observed.json; read_verilog -formal -defer -DNO_ICE40_DEFAULT_ASSIGNMENTS +/ice40/cells_sim.v'
    else:
        read=f'read_verilog -formal -sv -D SYNTHESIS {flags} guard.v; chparam -set FIT_POWER {power} guard'
    lines=[read, 'expose '+' '.join('guard/w:'+s for s in probes.split()),
           f'read_verilog -formal -sv -overwrite {flags} test_guard.sv',
           'hierarchy -simcheck -top guard_proof', 'proc', 'flatten -wb',
           'async2sync' if clocked else 'chformal -lower', 'opt_clean', 'check -assert',
           'select -assert-none t:$assume t:$dlatch', 'select -assert-any t:$*ff*',
           'select -assert-min 13 t:$assert', 'stat']
    witnesses=[]
    if clocked:
        lines+=['sat -verify -prove-asserts -tempinduct -seq 1 -maxsteps 8 -timeout 90 -show-ports']
    else:
        # Every register output, including async-reset flops, is independent.
        lines+=['cutpoint t:$*ff*', 'opt_clean', 'select -assert-none t:$*ff*',
                'sat -verify -prove-asserts -show-ports']
        witnesses=['permit_out']+(['intake','export_main','export_aux','enable5'] if power else [])
        lines+=[f'sat -falsify -prove {signal} 0' for signal in witnesses]
    Path('proof.ys').write_text('\n'.join(lines)+'\n')
    result=subprocess.run(['yosys','-Q','proof.ys'],text=True,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    log=result.stdout
    require(result.returncode==0, f'{stage} FIT_POWER={power} {mode}\n'+log[-3500:])
    count=int(re.search(r'^\s*(\d+)\s+\$assert$',log,re.M)[1])
    row=dict(stage=stage,FIT_POWER=power,method=mode,assert_cells=count)
    if clocked:
        require('Induction step proven: SUCCESS!' in log, 'missing induction result')
        row['induction_length']=int(re.findall(r'Base case for induction length (\d+) proven',log)[-1])
    else:
        require('SAT proof finished - no model found: SUCCESS!' in log, 'missing SAT result')
        row['free_state_nonzero_witnesses']=witnesses
    print('PASS',stage,'FIT_POWER='+str(power),mode,'assert_cells='+str(count),flush=True)
    return row

proofs=[]
for profile,name in enumerate(('guard.json','fixture.json')):
    observe(name,profile)
    for mapped in (False,True):
        for clocked in (False,True):
            proofs.append(prove(profile,mapped,clocked))
Path('proofs.json').write_text(json.dumps(proofs))
PY

    # Replay the packaged design with real timer constants, including the
    # library's bidirectional pin model. Compare every exchange and check.
    yosys -ql netlist.log -p 'read_json guard.json; write_verilog -noattr -noexpr mapped.v'
    iverilog -g2012 -DPACKAGED_TIMERS -s test_guard -o bench_rtl guard.v test_guard.sv
    iverilog -g2012 -DPACKAGED_TIMERS -DNO_ICE40_DEFAULT_ASSIGNMENTS -s test_guard \
        -o bench_cells "$(yosys-config --datdir)/ice40/cells_sim.v" mapped.v test_guard.sv
    for stage in bench_rtl bench_cells; do
        vvp "$stage" > "$stage.log" || { tail -12 "$stage.log" >&2; exit 1; }
    done
    cmp bench_rtl.log bench_cells.log
    awk '/^EXCHANGE /{n++} /^PASS /{print "PASS mapped_replay frames="n, $3; ok=1} END{exit !(ok&&n)}' \
        bench_cells.log | tee -a results

    nextpnr-ice40 --hx4k --package tq144 --freq 12 --seed 1 --json guard.json \
        --pcf guard.pcf --asc guard.asc --report place.json > place.log 2>&1 \
        || { tail -35 place.log >&2; exit 1; }
    icepack guard.asc g1-guard.bin
    python3 - <<'PY'
import json, hashlib, subprocess
from pathlib import Path
pnr=json.loads(Path('place.json').read_text())
(clk,)=pnr['fmax'].values()
if not clk['achieved']>=clk['constraint']==12:
    raise SystemExit('12 MHz timing constraint not met')
if pnr['utilization']['SB_IO']['used']!=len(Path('guard.pcf').read_text().splitlines()):
    raise SystemExit('pin count mismatch')
def ver(*cmd):
    return subprocess.check_output(cmd,stderr=subprocess.STDOUT,text=True).strip()
summary=dict(part='iCE40HX4K-TQ144', FIT_POWER=0, tests=Path('results').read_text().splitlines(),
             source_sha256={p:hashlib.sha256(Path(p).read_bytes()).hexdigest()
                for p in ['guard.v','guard.pcf','test_guard.sv','guard_oracle.rs','verify.sh','g1-guard.bin']},
             mapped_verilog_sha256=hashlib.sha256(Path('mapped.v').read_bytes()).hexdigest(),
             formal=dict(
                 runs=json.loads(Path('proofs.json').read_text()),
                 combinational='SAT, free pins and independent register outputs. Nonzero witnesses only show satisfiability, not reachability.',
                 induction='Initialized design, unrestricted sampled inputs, Yosys async2sync and temporal induction with proven base and step. No reduced timers.',
                 checks=[
                     'FIT_POWER=0 intake, export_main, export_aux and enable5 also checked as 13 literal zeros in guard.json.',
                     'Fault, stop, removal, role and power gating. Reset release requires 3V3 and card health. Permit additionally requires ARM and RUN.',
                     'Command masks, direction, staged MAIN after AUX, lease, invalid frame, sticky fault and fresh grant after ARM revocation.',
                     'RTL dry qualification requires 60000 counts plus two synchronization clocks. Fixture netlist checks counter progression and each new edge.',
                     'Mapped SB_IO enable and direction, MISO selection and first-stage ARM and dry synchronizer fanout.'],
                 limits='Two-state synchronous model with independent input buffers. CRC checked against captured accumulator. No proof of subclock timing, metastability, analog behavior, board faults or bitstream equivalence.'),
             bytes=Path('g1-guard.bin').stat().st_size, fmax_MHz=clk,
             resources_used={k:v['used'] for k,v in pnr['utilization'].items()},
             yosys=ver('yosys','-V'),nextpnr=ver('nextpnr-ice40','--version'))
Path('report.json').write_text(json.dumps(summary,indent=2)+'\n')
print('PASS',summary['part'],summary['bytes'],'bytes,',clk)
PY
)
cp "$tmp/g1-guard.bin" "$tmp/report.json" "$out/"
