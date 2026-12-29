"""Build the G2S E32 review project with the KiCad 10 Python interpreter.

G2 is only read. Its unmodified positions remain authoritative for unchanged
parts. G2S uses its own routing and a small placement override table.
"""
import argparse
import csv
import json
import math
import shutil
import tempfile
from pathlib import Path

import build
import build_g2
import g2_sheets
import schematic
from check_kicad import digest, require, run
from design import base_g2, base_g2s

HW = build.HW
DEST = HW / 'output' / 'g2s'
TABLE = HW / 'design' / 'base_g2s_layout.csv'


def drawings(c, folder):
    title, flows, notes = g2_sheets.overview(c)
    c.overview = ('G2S   /   Four independent paths, one observation window', flows,
                  ['Review candidate only. U309 starts the observation. U356 ends it. Each face remembers any interruption.',
                   'Bench with physical power inhibited. Test dips, delayed contacts, cross-coupling, ID timing and unplug before use.',
                   notes[2]])
    titles = {
        'Bias and supervision': 'U309 starts observation at 3.07 V plus the CT delay. U356 is a second timer. Its 2.79 V threshold does not authorize power.',
        'Voltage qualification': 'U310 serves N and W. U400 serves S and E. Four separate references, eight continuous comparators. Check pickup and leakage.',
        'Intake election': 'U367 and U378 clear on interruption. U329 requires a closed address before enable. U324 holds it closed until capture resets.',
        'Identity before power': 'The four reader switches are on the Links sheets, channel 3. U1002 and the ID responders remain in the cold domain.',
    }
    c.sections = [(name, titles.get(name, note), sections) for name, note, sections in g2_sheets.sections(c)]
    folder.mkdir(parents=True, exist_ok=True)
    build_g2.contact_table(folder)
    nets = build.netinfo(c, folder)
    require(all(len(v) >= 2 for v in nets.values()), 'single terminal net')
    sheets, pages = schematic.generate(c, folder, build.idof)
    build_g2.project(c, folder, pages)
    run(folder, 'sch', 'export', 'pdf', '-o', folder/'base-schematic.pdf', folder/'base.kicad_sch')
    return nets, sheets


def configure(c, table=TABLE):
    base = base_g2.circuit()
    build_g2.configure(base)
    for key in ('locks', 'tail_envelopes', 'body_dimensions', 'model_overrides', 'thermal', 'power_planes'):
        setattr(c, key, getattr(base, key))
    c.silk_labels = [(x, y, text.replace('G2 ', 'G2S '), *rest) for x, y, text, *rest in base.silk_labels]
    with table.open() as f:
        rows = list(csv.DictReader(f))
    overrides = {row['ref']: row for row in rows}
    require(len(rows) == len(overrides) and set(overrides) <= set(c.parts) - c.locks, 'invalid G2S placement override')
    for ref, p in c.parts.items():
        if ref in overrides:
            r = overrides[ref]
            p.x, p.y, p.rot, p.side = float(r['x_mm']), float(r['y_mm']), int(r['rotation']), r['side']
            require(not p.rot % 90 and p.side in ('F','B'), ('illegal orientation', ref))
        else:
            old = base.parts[ref]
            p.x, p.y, p.rot, p.side = old.x, old.y, old.rot, old.side
        p.fixed = True


def generate(folder, copper=None, table=TABLE):
    c = base_g2s.circuit()
    configure(c, table)
    nets, sheets = drawings(c, folder)
    if copper:
        shutil.copyfile(copper, folder/'base.kicad_pcb')
    build.layout(c, folder, nets, 10, sheets, argparse.Namespace(reuse_copper=bool(copper), session=None, dsn=None))
    return c


def packing(model):
    """Use exactly the same component envelopes as the placement checker."""
    import pcbnew as k
    build.k = k
    board = k.BOARD()
    _, boxes, _ = build.prepare(model, board)
    area = {'F': 0., 'B': 0.}
    for ref, ((x0, y0, x1, y1), _) in boxes.items():
        part = model.parts[ref]
        if not part.dnp and ref != 'J7' and not ref.startswith(('TP', 'H')):
            area[part.side] += (x1-x0) * (y1-y0)
    return dict(front_mm2=round(area['F'], 4), back_mm2=round(area['B'], 4),
                total_mm2=round(sum(area.values()), 4))


def geometry(path):
    """Track totals include branches. They are not point-to-point delays."""
    import pcbnew as k
    from check_kicad import point_by_pin
    board = k.LoadBoard(str(path))
    parts = {f.GetReference(): f for f in board.GetFootprints()}
    nets = {s+'_'+suffix for s in 'NESW' for suffix in
            ('DRY_REF', 'MV', 'P_UV', 'ROLE_WIN', 'VALID', 'ID_BUS', 'ID_HOST', 'PILOT_N')}
    nets.update(('QUAL_START', 'DWELL_END', 'CAPTURE', 'DECODE_LE', 'OE_HOLD',
                 'VOTE_HELD', 'HOLD_LE', 'LE_DELAY', 'OE_DELAY', 'DECODE_OFF'))
    traces = {}
    for t in board.GetTracks():
        name = t.GetNetname()
        if name in nets:
            row = traces.setdefault(name, dict(trace_mm=0., vias=0))
            if t.GetClass() == 'PCB_VIA':
                row['vias'] += 1
            else:
                row['trace_mm'] += t.GetLength()/1e6
    for row in traces.values():
        row['trace_mm'] = round(row['trace_mm'], 3)
    bypass = {}
    for ref, cap in [('U310', 'C330'), ('U311', 'C331'), ('U400', 'C481'), ('U401', 'C483')]:
        if ref not in parts:
            continue
        fp = parts[ref]
        pin, = [p for p in fp.Pads() if p.GetNetname() == 'BOOT3V3']
        origin, _, _ = point_by_pin(fp, pin.GetNumber())
        xy, net, _ = point_by_pin(parts[cap], 1)
        require(net == 'BOOT3V3' and parts[cap].GetValue() == '100n 10V' and
                point_by_pin(parts[cap], 2)[1] == 'GND', ('comparator bypass', ref, cap))
        bypass[ref] = dict(capacitor=cap, projected_mm=round(math.dist(origin, xy), 4))
    return dict(traces=dict(sorted(traces.items())), bypass=bypass)


def audit(folder, c):
    import check_g2
    import check_g2s_logic
    import cost_g2s
    import g2s_budget
    from design import guard_g2

    old = base_g2.circuit()
    build_g2.configure(old)
    base = build_g2.DEST
    prior = json.loads((base/'validation.json').read_text())
    for filename in ('base.kicad_pcb', 'pins.csv', 'bom.csv'):
        require(digest(base/filename) == prior['sha256'][filename], ('G2 baseline changed', filename))
    guard = json.loads((base/'guard-validation.json').read_text())
    require(guard['default_FIT_POWER'] == 0 and guard['source_sha256'], 'unexpected guard image')
    for src, signature in guard['source_sha256'].items():
        require(digest(guard_g2.TARGET/src) == signature, ('rerun G2 guard tests', src))
    logic = check_g2s_logic.audit(old, c)
    cost = cost_g2s.write(old, c, folder)
    with tempfile.TemporaryDirectory() as tmp:
        discrete = base_g2s.circuit(arrays=False)
        other = cost_g2s.write(old, discrete, Path(tmp))
        cost['options']['without_arrays'] = dict(**other['delta'], fitted=other['g2s']['fitted'],
            scope='Schematic population and material sensitivity only. Needs a different layout.')
    data = check_g2.audit(folder, model=c, supply_fn=lambda dc: g2s_budget.screen(old, c, dc))
    # Saved reports encode tuples as lists. Compare the same representation
    # on both sides, retaining every endpoint, ordering and numeric value.
    for key, value, expected in (
            ('FPGA interconnect', data['guard_connections'], prior['guard_connections']),
            ('charge/discharge', data['transitions'], prior['transitions']),
            ('differential pairs', data['copper']['pairs'], prior['copper']['pairs'])):
        require(json.loads(json.dumps(value, allow_nan=False)) == expected, key+' changed')
    require(data['counts']['models']-1 == cost['g2s']['fitted'], 'assembled population mismatch')
    data.update(logic=logic, cost=cost,
        g2_inputs_sha256={name: digest(base/name) for name in ('validation.json','guard-validation.json')},
        price_table_sha256=digest(cost_g2s.PRICES),
        packing=dict(G2=packing(old), G2S=packing(c),
            scope='Core, two sides, sum of individual placement envelopes. Excludes TP, holes and J7. '
                  'Not usable area, board size, mask area or a board cost estimate.'),
        layout_review=dict(G2=geometry(base/'base.kicad_pcb'), G2S=geometry(folder/'base.kicad_pcb'),
            old_id_paths=prior['pilot_identity']['paths'], old_channels=prior['channel_review']['summary'],
            signal_sensitivity=g2s_budget.signals(prior['pilot_identity'], data['pilot_identity']),
            old_vias=prior['copper']['vias'],
            scope='Per-net planar copper, including branches. Review 75 mV reference pickup, ID '
                  'capacitance, common-mode failure and bypass paths before powered tests.'))
    (folder/'validation.json').write_text(json.dumps(data, indent=2, allow_nan=False, ensure_ascii=False)+'\n')
    return data


def refresh(copper):
    import assembly
    with tempfile.TemporaryDirectory(prefix='.g2s-', dir=DEST.parent) as work:
        folder = Path(work)
        c = generate(folder, copper)
        run(folder, 'pcb', 'drc', '--refill-zones', '--save-board', '-o', 'refill.rpt', 'base.kicad_pcb')
        data = audit(folder, c)
        assembly.generate(DEST.parent, folder/'assembly.html', g2s=folder)
        DEST.mkdir(exist_ok=True)
        for name in [*data['sha256'], 'validation.json', 'assembly.html']:
            (folder/name).replace(DEST/name)
        print('G2S', data['cost']['delta'], data['packing'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--fresh', type=Path, help='Create a new, unrouted G2S project.')
    source.add_argument('--routed', type=Path, help='Validate and import a routed G2S PCB.')
    args = parser.parse_args()
    if args.fresh:
        if args.fresh.exists():
            parser.error('use a new directory')
        generate(args.fresh.resolve())
    else:
        path = args.routed or DEST/'base.kicad_pcb'
        if not path.is_file() or path.suffix != '.kicad_pcb':
            parser.error('missing routed G2S PCB')
        refresh(path.resolve())
