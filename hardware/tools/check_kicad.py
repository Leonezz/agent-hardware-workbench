#!/usr/bin/env python3
"""Read real KiCad artifacts back, independent of the PCB generator's routing state.

Use the Python bundled with KiCad 10. Run with KCLI=/path/to/kicad-cli.
--report writes an audit record only if all requested checks pass.
Never saves the live PCB. The zone checks inspect its saved fill. DRC also refills
a temporary in-memory copy. Lengths are plan-view sums, not time-of-flight.
"""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from xml.etree import ElementTree

import pcbnew as k
from build import circuit, HW, GEO, KROOT, idof
import copper
import critical

CLI = os.environ.get('KCLI', 'kicad-cli')
NAMES = ('base', 'core', 'io')
MM = 1_000_000


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def run(folder, *args):
    proc = subprocess.run([CLI, *map(str, args)], cwd=folder, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if proc.returncode:
        raise RuntimeError((args, proc.returncode, proc.stdout[-2000:]))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rules(folder, name, tmp):
    sch, pcb = name + '.kicad_sch', name + '.kicad_pcb'
    xml, erc, drc = [tmp / (name + '.' + ext) for ext in ('xml', 'erc', 'drc')]
    config = json.loads((folder / (name + '.kicad_pro')).read_text())
    ds = config['board']['design_settings']
    require(not ds.get('drc_exclusions'), (name, 'excluded errors'))
    require(not any(val == 'ignore' for val in ds.get('rule_severities', {}).values()),
            (name, 'custom DRC ignores'))
    floor = {'min_hole_clearance': .20, 'min_hole_to_hole': .25,
             'min_copper_edge_clearance': .30, 'min_via_annular_width': .10,
             'min_track_width': .125 if name == 'io' else .10,
             'min_clearance': .125 if name == 'io' else .10}
    for rule, minimum in floor.items():
        require(ds['rules'].get(rule, 0) >= minimum, (name, rule, minimum))
    run(folder, 'sch', 'export', 'netlist', '--format', 'kicadxml', '-o', xml, sch)
    run(folder, 'sch', 'erc', '--severity-all', '--format', 'json', '-o', erc, sch)
    run(folder, 'pcb', 'drc', '--severity-all', '--all-track-errors', '--refill-zones',
        '--schematic-parity', '--format', 'json', '-o', drc, pcb)
    e, d = json.loads(erc.read_text()), json.loads(drc.read_text())
    issues = [v for s in e['sheets'] for v in s['violations']]
    tests = dict(erc=issues, drc=d['violations'], parity=d['schematic_parity'],
                 unconnected=d['unconnected_items'])
    for key, values in tests.items():
        require(not values, (name, key, len(values), values[:2]))
    return (ElementTree.parse(xml),
            dict(kicad=d['kicad_version'], schematic_pages=len(e['sheets']),
                 active_minima_mm={key: ds['rules'][key] for key in floor},
                 **{key: len(values) for key, values in tests.items()},
                 default_erc_ignores=[u['key'] for u in e.get('ignored_checks', [])],
                 default_drc_ignores=[u['key'] for u in d.get('ignored_checks', [])]))


def csv_records(folder, kind):
    with (folder / (kind + '.csv')).open(encoding='utf-8', newline='') as stream:
        return list(csv.DictReader(stream))


def position(point):
    return point.x / MM, point.y / MM


def point_by_pin(foot, pin):
    pad = foot.FindPadByNumber(str(pin))
    require(pad is not None, (foot.GetReference(), pin))
    return position(pad.GetPosition()), pad.GetNetname(), position(pad.GetDrillSize())


def named(n):
    return n.replace('{slash}', '/')


def model_path(uri, folder):
    """Resolve only the local board and KiCad library variables used by G1."""
    root = Path(os.environ.get('KICAD10_3DMODEL_DIR', KROOT / '3dmodels'))
    return Path(uri.replace('${KIPRJMOD}', str(folder)).replace('${KICAD10_3DMODEL_DIR}', str(root)))


def terminals(board, xml, folder, name, *, model=None):
    if model is None:
        model = circuit(name)
    footprints = {f.GetReference(): f for f in board.GetFootprints()}
    parts = {c.get('ref'): c for c in xml.findall('./components/comp')}
    bom = {row['ref']: row for row in csv_records(folder, 'bom')}
    places = {row['ref']: row for row in csv_records(folder, 'placement')}
    require(footprints.keys() == parts.keys() == model.parts.keys() == bom.keys() == places.keys(),
            (name, 'reference set changed'))
    xml_nodes, pcb_nodes = {}, {}
    for net in xml.findall('./nets/net'):
        for node in net.findall('node'):
            key = node.get('ref'), node.get('pin')
            require(key not in xml_nodes, ('duplicate symbol pin', key))
            xml_nodes[key] = named(net.get('name'))
    physical = models = 0
    fit = Counter()
    intended = {}
    for ref, part in model.parts.items():
        f, where, item = footprints[ref], places[ref], bom[ref]
        require(part.value == item['value'] == f.GetValue() == parts[ref].findtext('value'),
                (name, 'value', ref))
        require(part.fp == f.GetFPIDAsString() == item['footprint'] == parts[ref].findtext('footprint'),
                (name, 'footprint', ref))
        require(part.lcsc == item['lcsc'] and item['fitted'] == str(int(not part.dnp)),
                (name, 'BOM', ref))
        require(where['fitted'] == item['fitted'] and f.IsDNP() == part.dnp, (name, 'DNP', ref))
        for sku in ('core', 'io'):
            enabled = name in (sku, 'base') and not part.dnp
            if name == 'base' and ref == ('J7' if sku == 'core' else 'J8'):
                enabled = False
            require(item['fit_' + sku] == str(int(enabled)), (name, 'SKU', ref, sku))
            fit[sku] += int(enabled)
        expected_models = 0 if ref.startswith(('TP','H')) else 1
        require(len(f.Models()) == expected_models, (name, 'model count', ref))
        for solid in f.Models():
            path = model_path(solid.m_Filename, folder)
            require(path.is_file() and path.stat().st_size > 150, (name, 'missing STEP', ref, path))
            models += 1
        require(tuple(round(float(where[key]), 6) for key in ('anchor_x_mm', 'anchor_y_mm')) == position(f.GetPosition())
                and where['side'] + '.Cu' == f.GetLayerName()
                and abs(math.remainder(f.GetOrientationDegrees()-float(where['rot_deg']), 360)) < 1e-6,
                (name, 'placement', ref))
        for num, (signal, net) in part.pins.items():
            key = ref, num
            expected = net if net is not None else f'unconnected-({ref}-{signal}-Pad{num})'
            intended[key] = expected
        for pad in f.Pads():
            num = pad.GetNumber()
            # A thermal paste window is not a terminal. Split physical lands
            # sharing a number must carry the same pin function and same net.
            if not num:
                require(not pad.GetNetname(), (ref, 'anonymous pad has a net'))
                continue
            physical += 1
            key = ref, num
            label = named(pad.GetNetname())
            require(key in intended and intended[key] == label, ('pin drift', name, key, label))
            require(named(pad.GetPinFunction()) == part.pins[num][0] and
                    pad.GetPinType() == part.roles.get(num, 'passive'), ('role drift', ref, num))
            pcb_nodes[key] = label
    require(intended == xml_nodes == pcb_nodes, (
        name, 'xml / schematic / PCB', list(set(intended.items()) ^ set(xml_nodes.items()))[:8],
        list(set(intended.items()) ^ set(pcb_nodes.items()))[:8]))
    pins = {(r['ref'], r['pin']): r['net'] for r in csv_records(folder, 'pins')}
    real = {p: n for p, n in intended.items() if not n.startswith('unconnected-(')}
    require(pins == real, (name, 'pins.csv stale'))
    require(min(Counter(real.values()).values()) >= 2, (name, 'single-pin named net'))
    return footprints, dict(footprints=len(parts), nets=len(set(real.values())),
                            models=models, fitted_footprints=dict(fit),
                            physical_numbered_pads=physical, symbol_pins=len(intended),
                            nc=len(intended)-len(real))


def pair_specs(name):
    # A path may change net name at the AC-coupling or series resistor.
    if name == 'core':
        for legs in [('HOST_TX1', 'HUB_TX1'), ('HOST_TX2', 'HUB_TX2'), ('HOST_RX1',),
                     ('HOST_RX2',), ('HUB_P3_RX', 'NIC_TX'), ('HUB_P3_TX', 'NIC_RX')]:
            yield 'usb_ss', legs, 'PN', .01
        for prefix in ('HOST_D', 'HUB_FS_D', 'NIC_D', 'USB_D'):
            yield 'usb_2', (prefix,), 'PM', .06
        groups = ['MDI_', 'P4_']
    elif name == 'base':
        yield 'usb_2', ('USB_D', 'FS_D'), 'PM', .06
        groups = [f'P{p}MDI' for p in range(5)] + ['N_', 'E_', 'S_', 'W_', 'P4_']
    else:
        groups = []
    for prefix in groups:
        for lane in 'ABCD':
            yield 'mdi', (prefix+lane,), 'PN', .025


def differential(name, board, copper):
    rows = []
    for family, legs, signs, limit in pair_specs(name):
        use = [[item for segment in legs for item in copper[segment+s]] for s in signs]
        require(all(copper[leg+s] for leg in legs for s in signs), (name, 'absent pair', legs))
        require(all(t.IsLocked() for line in use for t in line), (name, 'modified escape', legs))
        length = [sum(math.dist(position(t.GetStart()), position(t.GetEnd())) for t in line
                      if t.GetClass() == 'PCB_TRACK') for line in use]
        vias = [sum(t.GetClass() == 'PCB_VIA' for t in line) for line in use]
        layers = [sorted({board.GetLayerName(t.GetLayer()) for t in line
                          if t.GetClass() == 'PCB_TRACK'}) for line in use]
        skew = abs(length[0]-length[1])
        # The USB-C A/B duplicate contacts cross in the short escape to D7.
        # One leg uses a short In2 bridge. Report both layer sets explicitly.
        crossover = name == 'core' and legs == ('HOST_D',)
        if crossover:
            require(layers == [['B.Cu','F.Cu','In3.Cu'], ['B.Cu','F.Cu','In2.Cu','In3.Cu']],
                    ('USB2 crossover', layers))
        require(vias[0] == vias[1] and (crossover or layers[0] == layers[1]) and skew <= limit,
                (name, legs, length, skew, vias, layers))
        rows.append(dict(family=family, positive=[s+signs[0] for s in legs],
                         negative=[s+signs[1] for s in legs], layers_pn=layers, vias_each=vias[0],
                         copper_mm=[round(v, 5) for v in length], delta_mm=round(skew, 5)))
    return rows


def is_smd(p):
    return p.GetNumber() and p.GetDrillSize().x == 0 and (
        p.IsOnLayer(k.F_Cu) or p.IsOnLayer(k.B_Cu))


def check_protected(name, board, *, thermal=None):
    """Match the seed geometry on the saved board without modifying the tracks.

    Editing tools may reverse segment orientation or change UUIDs. Compare
    physical dimensions, layer span and pad fill/cap instead. Extra locked
    copper (e.g. the sense breakouts) is maintained in the routed PCB.
    """
    if name == 'io':
        return 0

    def shape(t):
        def xy(p):
            return p.x, p.y
        if t.GetClass() == 'PCB_VIA':
            return (t.GetNetname(), 'via', xy(t.GetPosition()), t.TopLayer(), t.BottomLayer(),
                    t.GetWidth(k.F_Cu), t.GetDrillValue(), t.GetFillingMode(), t.GetCappingMode())
        ends = tuple(sorted((xy(t.GetStart()), xy(t.GetEnd()))))
        return t.GetNetname(), 'track', t.GetLayer(), ends, t.GetWidth()

    def vec(x, y):
        return k.VECTOR2I(round(x*MM), round(y*MM))

    locked = Counter(shape(t) for t in board.GetTracks() if t.IsLocked())
    expected = Counter()
    critical.seed(board, k, vec, idof, name, thermal=thermal, emit=lambda t: expected.update([shape(t)]))
    require(expected and max(expected.values()) == 1, (name, 'invalid protected geometry'))
    missing = expected - locked
    require(not missing, (name, 'protected copper missing or unlocked', list(missing)[:4]))
    return len(expected)


def fabrication_screen(board):
    """Selected JLC multilayer process limits beyond the common DRC minima.

    https://jlcpcb.com/capabilities/pcb-capabilities/
    Compare copper, including the saved zone fill, to the actual hole shape
    (oval slots have a straight section). This doesn't qualify mask, paste,
    same-net slivers, impedance, drills or a supplier's CAM transformations.
    """
    def cells(rect, extra):
        for x in range((rect.GetLeft()-extra)//MM, (rect.GetRight()+extra)//MM+1):
            for y in range((rect.GetTop()-extra)//MM, (rect.GetBottom()+extra)//MM+1):
                yield x, y

    lands, holes = [], []
    nearby = defaultdict(list)
    slots = 0
    for foot in board.GetFootprints():
        for pad in foot.Pads():
            pin = foot.GetReference() + '.' + pad.GetNumber()
            net = pad.GetNetname()
            if is_smd(pad):
                layer = k.F_Cu if pad.IsOnLayer(k.F_Cu) else k.B_Cu
                shape = pad.GetEffectivePolygon(layer)
                keys = [(layer, x, y) for x, y in cells(pad.GetBoundingBox(), 150000)]
                for i in {i for key in keys for i in nearby[key]}:
                    other, other_net, other_shape = lands[i]
                    if (net and net == other_net) or pin == other:
                        continue
                    require(not shape.Collide(other_shape, 150000),
                            ('SMD copper gap < 0.15 mm', pin, other))
                for key in keys:
                    nearby[key].append(len(lands))
                lands.append((pin, net, shape))
            elif pad.GetAttribute() == k.PAD_ATTRIB_PTH:
                hole = pad.GetDrillSize()
                if hole.x != hole.y:
                    minor, major = sorted((hole.x, hole.y))
                    require(minor >= 350000 and major >= 2*minor,
                            ('plated slot geometry', pin, position(hole)))
                    slots += 1
                holes.append((pin, net, pad.GetEffectiveHoleShape(),
                              set(cells(pad.GetBoundingBox(), 300000)),
                              pad.GetEffectivePolygon(k.In1_Cu)))

    # PTH lands are the same shape on all G1 inner layers. Include vias,
    # tracks and filled planes, ignoring only the contact's own net.
    inner = [(p, n, s) for p, n, _, _, s in holes]
    inner.extend((board.GetLayerName(z.GetLayer()), z.GetNetname(),
                  z.GetFilledPolysList(z.GetLayer()))
                 for z in board.Zones() if not z.GetIsRuleArea()
                 and z.GetLayer() not in (k.F_Cu, k.B_Cu))
    buckets = defaultdict(list)
    shapes = []
    for t in board.GetTracks():
        if t.GetClass() == 'PCB_VIA':
            p = t.GetPosition()
            item = ('via', t.GetNetname(), k.SHAPE_SEGMENT(p, p, t.GetWidth(k.F_Cu)))
        else:
            if t.GetLayer() in (k.F_Cu, k.B_Cu):
                continue
            item = (t.GetLayerName(), t.GetNetname(),
                    k.SHAPE_SEGMENT(t.GetStart(), t.GetEnd(), t.GetWidth()))
        for cell in cells(t.GetBoundingBox(), 0):
            buckets[cell].append(len(shapes))
        shapes.append(item)
    for pin, net, shape, region, _ in holes:
        local = [shapes[i] for i in {i for cell in region for i in buckets[cell]}]
        for label, other, copper_shape in inner + local:
            if (net and net == other) or label == pin:
                continue
            require(not copper_shape.Collide(shape, 300000),
                    ('PTH drill to inner copper < 0.30 mm', pin, label, other))
    return dict(smd_copper_lands=len(lands), different_net_smd_gap_min_mm=.15,
                plated_pad_holes=len(holes), plated_slots=slots,
                pth_hole_to_other_inner_copper_min_mm=.30)


def check_vias(board, vias):
    # Test the drilled hole against actual pad polygons. An annular land outside
    # the solder opening alone is not a drilled hole in a paste aperture.
    buckets = defaultdict(list)
    for f in board.GetFootprints():
        for pad in f.Pads():
            if not is_smd(pad):
                continue
            rect = pad.GetBoundingBox()
            layer = k.F_Cu if pad.IsOnLayer(k.F_Cu) else k.B_Cu
            polygon = pad.GetEffectivePolygon(layer)
            for x in range((rect.GetLeft()-250000)//MM, (rect.GetRight()+250000)//MM+1):
                for y in range((rect.GetTop()-250000)//MM, (rect.GetBottom()+250000)//MM+1):
                    buckets[x, y].append((f.GetReference(), pad.GetNumber(), polygon))
    capped = overlap = 0
    sizes = Counter()
    for t in vias:
        p = t.GetPosition()
        cap = t.GetFillingMode() == k.FILLING_MODE_FILLED and t.GetCappingMode() == k.CAPPING_MODE_CAPPED
        capped += int(cap)
        sizes[f'{t.GetWidth(k.F_Cu)/MM:.3f}/{t.GetDrillValue()/MM:.3f}'] += 1
        for ref, num, poly in buckets[p.x//MM, p.y//MM]:
            if poly.Distance(p) >= t.GetDrillValue()//2:
                continue
            require(cap, ('unfilled hole over pad', ref, num, position(p)))
            overlap += 1
            break
    return dict(through=len(vias), size_mm=dict(sorted(sizes.items())),
                drilled_into_land=overlap, filled_and_capped=capped)


def copper_data(name, board, *, g2=False):
    require(not g2 or name == 'base', 'G2 applies to the common board only')
    count = board.GetCopperLayerCount()
    require(count == {'base': 10, 'core': 6, 'io': 4}[name], (name, 'changed stack', count))
    taps = defaultdict(list)
    for part in board.GetFootprints():
        for pad in part.Pads():
            if pad.GetDrillSize().x and pad.GetNetname():
                taps[pad.GetNetname()].append(pad.GetPosition())
    for t in board.GetTracks():
        if t.GetClass() == 'PCB_VIA':
            taps[t.GetNetname()].append(t.GetPosition())
    supply = []
    for z in board.Zones():
        if z.GetIsRuleArea():
            continue
        layer, = (board.GetLayerName(i) for i in z.GetLayerSet().CuStack())
        area = z.GetFilledArea()/(MM*MM)
        require(area > 0, ('save filled zones', name, layer, z.GetNetname()))
        net = z.GetNetname()
        fill = z.GetFilledPolysList(z.GetLayer())
        require(fill.OutlineCount() > 0, ('no saved contours', layer, net))
        largest = max(range(fill.OutlineCount()), key=lambda i: fill.Outline(i).Area())
        count_on = sum(fill.Contains(p, largest) for p in taps[net])
        require(count_on >= 2, ('supply island not used', layer, net))
        if name == 'base' and net in ('BUS20','SYS5','EF_RTN','SW1V1','EXPORT20'):
            require(count_on == len(taps[net]), ('split power plane', layer, net, count_on, len(taps[net])))
        supply.append(dict(layer=layer, net=net, mm2=round(area, 3),
                           zone_clearance_mm=z.GetLocalClearance()/MM,
                           min_web_mm=z.GetMinThickness()/MM,
                           largest_island_taps=count_on, all_through_contacts=len(taps[net])))
    ref = {'In1.Cu': 'GND', f'In{count-2}.Cu': 'F_MAIN_3V3' if name == 'io' else 'GND'}
    if name == 'base':
        targets = {('In4.Cu', net) for net in ('BUS20','EF_RTN','GND','AON3V3','SW3V3')}
        inner = ('SYS5','SW1V1','EXPORT20','AON3V3') if g2 else ('SYS5','SW1V1','FP3V3')
        targets |= {('In5.Cu', net) for net in inner}
        require(targets <= {(z['layer'], z['net']) for z in supply}, 'missing power region')
        ref.update({'In4.Cu': 'BUS20', 'In5.Cu': 'SYS5'})
    for layer, net in ref.items():
        require(any(z['layer'] == layer and z['net'] == net for z in supply),
                ('missing plane', name, layer, net))
    nets, tracks, vias = defaultdict(list), Counter(), []
    for t in board.GetTracks():
        nets[t.GetNetname()].append(t)
        if t.GetClass() == 'PCB_VIA':
            vias.append(t)
        else:
            layer = board.GetLayerName(t.GetLayer())
            require(layer not in ref, (name, layer, t.GetNetname(), 'track cuts reference plane'))
            tracks[layer] += 1
    pairs = differential(name, board, nets)
    thermal = None
    if g2:
        from build_g2 import limits
        thermal = limits()
    return dict(copper_layers=count, zones=supply, traces=dict(sorted(tracks.items())),
                protected_items_verified=check_protected(name, board, thermal=thermal),
                vias=check_vias(board, vias), fabrication_screen=fabrication_screen(board),
                pairs=pairs,
                routed_dc=copper.screen('g2' if g2 else name, board) if name != 'io' else None,
                max_pair_delta_mm=max((v['delta_mm'] for v in pairs), default=0))


def mating(footprints, *, g2=False):
    result = {}
    if 'base' in footprints:
        for other, ref, slot, pins in [('core', 'J8', 'JR28', 28), ('io', 'J7', 'F24', 24)]:
            if other not in footprints:
                continue
            top = footprints[other][ref]
            bottom = footprints['base'][ref]
            require(top.GetLayer() == k.B_Cu and bottom.GetLayer() == k.F_Cu, ('slot faces', ref))
            for pin in range(1, pins+1):
                a = point_by_pin(top, pin)
                b = point_by_pin(bottom, pin)
                require(a == b and a[2] == (.8, .8), ('stack', ref, pin, a, b))
                col, row = divmod(pin-1, 2)
                slot_data = GEO['slots'][slot]
                x, y = slot_data['pin1']
                require(a[0] == (x+col*2, y+row*2), ('stack origin', ref, pin))
            result[slot] = pins
        for num, side in enumerate('NESW', 1):
            f = footprints['base']['J'+str(num)]
            if g2:
                from design.base_g2 import edge, pad_xy
                require(f.GetFPIDAsString() == 'G2:E32_'+side, ('pod footprint', side))
                for pin, field in enumerate(edge(side), 1):
                    pos, net, drill = point_by_pin(f, pin)
                    expected = field if field == 'GND' else side+'_'+field
                    require((pos, net, drill) == (pad_xy(side, pin), expected, (.8, .8)),
                            ('E32 orientation or pinout', side, pin, pos, net, drill))
                result['E32_'+side] = 32
                continue
            for pin in range(1, 29):
                pos, net, drill = point_by_pin(f, pin)
                col = (pin-1) % 14
                x, y = GEO['edge'][side]['pad1' if pin <= 14 else 'pad15']
                axis = (x+col*2, y) if side in 'NS' else (x, y+col*2)
                require(pos == axis and drill == (.8, .8), ('edge orientation', side, pin, pos, axis))
            result['E28_'+side] = 28
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--board', choices=NAMES, action='append')
    ap.add_argument('--output', type=Path, default=HW / 'output')
    ap.add_argument('--report', type=Path)
    args = ap.parse_args()
    report = {'scope': 'Saved design, not a manufacturing release. Planar trace sums exclude '
                       'IC/package delay, via depth, contact geometry and coupling. No SI, PI or safety certification.',
              'boards': {}}
    owners, contacts = [], {}
    with tempfile.TemporaryDirectory(prefix='g1-kicad-') as tmp:
        for name in args.board or NAMES:
            folder = (args.output / name).resolve()
            path = folder / (name + '.kicad_pcb')
            xml, info = rules(folder, name, Path(tmp))
            board = k.LoadBoard(str(path))
            owners.append(board)  # Keep the C++ parents alive through the stack comparison.
            contacts[name], stats = terminals(board, xml, folder, name)
            info.update(stats)
            info.update(copper_data(name, board))
            info['pcb_sha256'] = digest(path)
            info['bom_sha256'] = digest(folder / 'bom.csv')
            report['boards'][name] = info
            print('PASS', name, stats, info['vias'], len(info['pairs']), 'pairs', flush=True)
    report['matched_holes_by_interface'] = mating(contacts)
    if args.report:
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()

