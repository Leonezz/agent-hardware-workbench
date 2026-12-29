#!/usr/bin/env python3
"""Trace INA226 pickups in saved boards with KiCad 10's Python.

Run --self-test for independent electrical fixtures. Use --report FILE to
write geometry and estimates. Add --require-independent to reject shared
load or VBUS copper. This tool never saves a KiCad board or schematic.
"""
import argparse
from collections import defaultdict
from dataclasses import dataclass, replace
from heapq import heappop, heappush
from itertools import combinations
import json
import math
from pathlib import Path

import pcbnew as k
import copper
from check_kicad import HW, MM, digest, require

EPS = 1e-8  # mΩ, numerical zero only, not an allowed error
BUS_INPUT_OHM = 830_000  # INA226 SBOS547C §5.5, typical, not a bound
NAMES = ('base', 'core')


@dataclass(frozen=True)
class Edge:
    a: int
    b: int
    r: float
    xy: tuple
    end: tuple
    layers: tuple

    def reverse(self):
        return Edge(self.b, self.a, self.r, self.end, self.xy, self.layers[::-1])


def potentials(edges, src, ref):
    """Inject 1 A at src and return it at ref. Voltages in mV equal mΩ.

    Eliminate one node at a time by the star-mesh transform, retaining
    parallel tracks. The networks here are small and mostly trees.
    """
    g = defaultdict(lambda: defaultdict(float))
    current = defaultdict(float)
    current[src] = 1.
    for e in edges:
        g[e.a][e.b] += 1 / e.r
        g[e.b][e.a] += 1 / e.r
    order = []
    for _ in range(len(g)-1):
        node = min((j for j in g if j != ref), key=lambda j: (len(g[j]), j))
        row = g.pop(node)
        total = sum(row.values())
        require(total > 0, ('floating copper', node))
        order.append((node, current[node], total, row))
        for j, y in row.items():
            del g[j][node]
            current[j] += current[node] * y / total
        for j, h in combinations(row, 2):
            gain = row[j]*row[h]/total
            g[j][h] += gain
            g[h][j] += gain
    v = {ref: 0.}
    for i, rhs, total, row in reversed(order):
        v[i] = (rhs + sum(y*v[j] for j, y in row.items())) / total
    return v


class Net:
    """Split the copper at junctions. Each occupied via layer has its own node."""
    def __init__(self, parts, depths):
        self.label = {}
        members = []
        layers = {p.layer for p in parts if p.layer != -1}
        stems = []
        for p in parts:
            if not p.drill:
                members.append(p)
                continue
            contacts = []
            for lid in sorted(layers, key=depths.get):
                contacts.append((len(members), lid))
                members.append(replace(p, layer=lid))
            stems.append((contacts, p))

        # An overlap is an equipotential junction. Split the tracks at it
        # just as in copper.py, keeping vertical transitions resistive.
        parent = {}

        def root(x):
            while parent.setdefault(x, x) != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def join(x, y):
            parent[root(x)] = root(y)

        points = [{0.} if p.start == p.end else {0., 1.} for p in members]
        for (i, p), (j, q) in combinations(enumerate(members), 2):
            contact = copper.junction(p, q)
            if contact is None:
                continue
            ta, tb = [0. if obj.start == obj.end else round(t, 10)
                      for obj, t in zip((p, q), contact)]
            join((i, ta), (j, tb))
            points[i].add(ta)
            points[j].add(tb)
        ids = {}

        def node(i, offset=0.):
            return ids.setdefault(root((i, offset)), len(ids))

        self.edges = []
        for i, p in enumerate(members):
            if p.name:
                pin = node(i)
                require(self.label.setdefault(p.name, pin) == pin, ('disjoint split pad', p.name))
            ts = sorted(points[i])
            for x, y in zip(ts, ts[1:]):
                a, b = node(i, x), node(i, y)
                if a == b:
                    continue
                d = math.dist(p.point(x), p.point(y))
                r = copper.RHO*d/(p.width*p.thickness())
                self.edges.append(Edge(a, b, r, p.point(x), p.point(y), (p.layer,)))
        for contacts, p in stems:
            for (i, top), (j, bottom) in zip(contacts, contacts[1:]):
                if node(i) == node(j):
                    continue
                r = p.via_cost() * (depths[bottom]-depths[top]) / copper.HEIGHT
                self.edges.append(Edge(node(i), node(j), r, p.start, p.start, (top, bottom)))
        self.graph = defaultdict(list)
        for e in self.edges:
            self.graph[e.a].append(e)
            self.graph[e.b].append(e.reverse())
        if self.label:
            reachable = set()
            todo = [next(iter(self.label.values()))]
            while todo:
                a = todo.pop()
                if a not in reachable:
                    reachable.add(a)
                    todo.extend(e.b for e in self.graph[a])
            require(reachable == set(ids.values()), ('unconnected copper', sorted(self.label)))

    def path(self, start, end):
        """One minimum-resistance route, used only to locate voltage steps."""
        src, dst = self.label[start], self.label[end]
        best = {src: 0.}
        queue = [(0., src)]
        pred = {}
        while queue:
            r, node = heappop(queue)
            if node == dst:
                path = []
                while node != src:
                    path.append(pred[node])
                    node = pred[node].a
                return path[::-1]
            if r > best[node]:
                continue
            for e in self.graph[node]:
                if r + e.r < best.get(e.b, math.inf):
                    pred[e.b] = e
                    best[e.b] = r + e.r
                    heappush(queue, (r + e.r, e.b))
        raise ValueError(('missing copper path', start, end))

    def coupling(self, pad, sense, force):
        trace = self.path(pad, sense)
        v = potentials(self.edges, self.label[force], self.label[pad])
        common = [(e, v[e.b]-v[e.a]) for e in trace if abs(v[e.b]-v[e.a]) > EPS]
        gain = v[self.label[sense]]
        require(abs(sum(dv for _, dv in common)-gain) < 1e-6, ('transfer', gain, common))
        return gain, common


def read_copper(board, wanted, depths):
    parts = {n: [] for n in wanted}
    for z in board.Zones():
        require(z.GetIsRuleArea() or z.GetNetname() not in parts,
                ('shunt plane needs a sheet model', z.GetNetname()))
    for fp in board.GetFootprints():
        for pad in fp.Pads():
            net = pad.GetNetname()
            if net not in parts or not pad.GetNumber():
                continue
            xy = copper.coords(pad.GetPosition())
            lid = k.F_Cu if pad.IsOnLayer(k.F_Cu) else k.B_Cu
            parts[net].append(copper.Conductor(-1 if pad.GetDrillSize().x else lid, xy, xy, 0.,
                              pad=pad.GetEffectivePolygon(lid), name=fp.GetReference()+'.'+pad.GetNumber()))
    for t in board.GetTracks():
        net = t.GetNetname()
        if net not in parts:
            continue
        a, b = copper.coords(t.GetStart()), copper.coords(t.GetEnd())
        if t.GetClass() == 'PCB_VIA':
            require(all(t.IsOnLayer(l) for l in depths), ('non-through via', net, a))
            parts[net].append(copper.Conductor(-1, a, b, t.GetWidth(k.F_Cu)/MM, t.GetDrillValue()/MM))
        else:
            require(t.GetClass() == 'PCB_TRACK', ('unsupported copper', net, t.GetClass()))
            parts[net].append(copper.Conductor(t.GetLayer(), min(a, b), max(a, b), t.GetWidth()/MM))
    return {n: Net(sorted(p, key=lambda m: (m.layer, m.start, m.end, m.width, m.name)), depths)
            for n, p in parts.items()}


def summary(path):
    traces = [e for e in path if len(e.layers) == 1]
    holes = {e.xy for e in path if len(e.layers) > 1}
    return dict(track_mm=round(sum(math.dist(e.xy, e.end) for e in traces), 4),
                vias=len(holes), path_mohm=round(sum(e.r for e in path), 5))


def takeoff(item, pin, path, dedicated):
    """Mark the actual track exit or first barrel on the physical land."""
    pad = item.FindPadByNumber(pin)
    require(path and pad.IsOnLayer(k.F_Cu), ('unexpected pickup contact', item.GetReference(), pin))
    center = copper.coords(pad.GetPosition())
    edge = path[0]
    at = edge.xy
    via = len(edge.layers) > 1
    if not via:
        # Locate the edge on the pad polygon instead of reporting the
        # routed centreline vertex buried under the solder mask opening.
        shape = pad.GetEffectivePolygon(k.F_Cu)

        def inside(point):
            return shape.Contains(k.VECTOR2I(*(round(v*MM) for v in point)))

        for e in path:
            if len(e.layers) > 1 or not inside(e.xy):
                break
            if inside(e.end):
                continue
            a, b = e.xy, e.end
            for _ in range(24):
                mid = tuple((x+y)*.5 for x, y in zip(a, b))
                if inside(mid):
                    a = mid
                else:
                    b = mid
            at = a
            break
    result = dict(type='via_on_land' if via else 'track', pad_center_mm=center,
                  at_mm=[round(v, 5) for v in at])
    if not dedicated:
        other = copper.coords(item.FindPadByNumber('2' if pin == '1' else '1').GetPosition())
        axis = [(b-a)/math.dist(center, other) for a, b in zip(center, other)]
        result['offset_toward_other_pad_mm'] = round(sum((b-a)*t for a, b, t in zip(center, at, axis)), 5)
    return result


def coupling(net, start, pickup, terminal, name):
    resistance, drops = net.coupling(start, pickup, terminal)
    steps = []
    for e, dv in drops:
        row = dict(layers=[name(l) for l in e.layers], at=[round(x, 5) for x in e.xy],
                   contribution_mohm=round(dv, 6))
        if len(e.layers) == 1:
            row['end'] = [round(x, 5) for x in e.end]
        steps.append(row)
    tie = None
    if steps:
        tie = dict(layer=steps[-1]['layers'][-1], at=steps[-1].get('end', steps[-1]['at']))
    return dict(terminal=terminal, shared_mohm=round(resistance, 6), shared_steps=steps, split=tie)


def channels(which):
    if which == 'core':
        yield 'ROOT', 'R140', 'U17', 'R141', 'R142', ('KELVIN_P', 'KELVIN_N'), ('SENSE_P', 'SENSE_N')
        return
    for i, side in enumerate('NESW'):
        shunt = 353+47*i if which == 'g2' else 349+32*i
        for j, field in enumerate(('MAIN', 'AUX')):
            lead = side + '_' + field
            p = 700 + 10*i
            yield (lead, f'R{shunt+j}', f'U{p+j}', f'R{p+3*j}', f'R{p+3*j+1}',
                   (side+('_APWR' if j else '_MP'), lead), (lead+'_KP', lead+'_KN'))


def screen(path, which, stack=None):
    board = k.LoadBoard(str(path.resolve()))
    layers = list(board.GetEnabledLayers().CuStack())
    h = board.GetDesignSettings().GetBoardThickness()/MM
    require(h == copper.HEIGHT and layers[0] == k.F_Cu and layers[-1] == k.B_Cu,
            ('geometry model no longer applies', h, layers))
    zs = [i*h/(len(layers)-1) for i in range(len(layers))] if stack is None else stack
    require(len(zs) == len(layers) and zs[0] == 0 and zs[-1] == h and
            all(b > a for a, b in zip(zs, zs[1:])), ('invalid copper depths', zs))
    want = {net for *_, pre, post in channels(which) for net in pre+post}
    if which == 'core':
        want.update(('FUSED20', 'ROOT20'))
    else:
        want.update(l+'_VB' for l, *_ in channels(which))
    nets = read_copper(board, want, dict(zip(layers, zs)))
    rows = []
    for ch, shunt, chip, rp, rn, pre, post in channels(which):
        root = which == 'core'
        item = board.FindFootprintByReference(shunt)
        require(item.GetValue() == ('WSK2512R0100DEA' if root else '20m 1% CRF1206-FZ-R020ELF'),
                ('unexpected shunt value', shunt))
        require(board.FindFootprintByReference(chip).GetValue() == 'INA226AIDGSR',
                ('unexpected monitor', chip))
        g = 10 if root else 20
        legs = {}
        for j, (res, edge, filtered) in enumerate(zip((rp, rn), pre, post)):
            lead = 'positive' if j == 0 else 'negative'
            start = f'{shunt}.{j+1+int(root)}'
            pickup = res+'.1'
            finish = f'{chip}.{10-j}'
            trace = nets[edge].path(start, pickup)
            out = nets[filtered].path(res+'.2', finish)
            legs[lead] = dict(net=edge, from_shunt=start, to_filter=pickup, pre_filter=summary(trace),
                              contact=takeoff(item, start.split('.')[1], trace, root),
                              filtered_net=filtered, to_input=finish, post_filter=summary(out))
        row = dict(channel=ch, shunt=shunt, nominal_mohm=g, monitor=chip, **legs)
        if root:
            # Four physically separate pins. No VBUS tap on either sense net.
            for j, r in enumerate((rp, rn)):
                require(set(nets[pre[j]].label) == {f'{shunt}.{j+2}', r+'.1'}, ('Kelvin branch', pre[j]))
            for pin in (8, 14):
                nets['FUSED20'].path('U10.'+str(pin), 'R140.1')
            for pin in ('J8.1', 'J8.2', 'U17.8'):
                nets['ROOT20'].path('R140.4', pin)
            row.update(pickup='four_terminal', current_in='R140.1', current_out='R140.4', bus='U17.8')
        else:
            i = 'NESW'.index(ch[0])
            main = ch.endswith('_MAIN')
            if which == 'g2':
                send = f'U{350+11*i}.8' if main else f'D{307+5*i}.1'
                take = f'U{351+11*i}.6' if main else f'D{309+5*i}.2'
                jacks = [f'J{i+1}.{p}' for p in ((19, 20) if main else (22,))]
            else:
                supply = 305 + 7*i
                send = f'D{supply+(1 if main else 3)}.1'
                take = f'D{supply}.2' if main else f'U{334+5*i}.5'
                jacks = [f'J{i+1}.{p}' for p in ((16, 17) if main else (19,))]
            tap = 'R'+str(int(rn[1:])+1)
            nets[ch+'_VB'].path(tap+'.2', chip+'.8')

            def transfer(endpoint, j):
                return coupling(nets[pre[j]], f'{shunt}.{j+1}', (rp, rn)[j]+'.1',
                                endpoint, board.GetLayerName)

            plus = {'export': transfer(send, 0), 'import': transfer(take, 0)}
            minus = [transfer(p, 1) for p in jacks]
            row['positive']['load'] = plus
            row['negative']['load'] = minus
            errors = []
            for direction, drive in plus.items():
                for ret in minus:
                    r = drive['shared_mohm'] + ret['shared_mohm']
                    load = (1500 if main else 20) if which == 'g2' else (700 if main else 400)
                    ma = load * (1 if direction == 'export' else -1)
                    errors.append(dict(direction=direction, connector=ret['terminal'], load_ma=ma,
                                       apparent_gain_error_pct=round(100*r/g, 4),
                                       indicated_minus_actual_ma=round(ma*r/g, 4)))
            row['load_cases'] = errors
            row['pickup'] = ('shared_load_copper' if any(t['shared_steps'] for t in [*plus.values(), *minus])
                             else 'separate_paths_on_two_terminal_lands')
            bus = transfer(tap+'.1', 1)
            bus_mv = 20_000 if main else 5_000
            ua = bus_mv*1000/(BUS_INPUT_OHM + 100)
            row['bus'] = dict(**bus, assumed_mv=bus_mv, input_ua=round(ua, 4),
                              apparent_offset_ua=round(ua * bus['shared_mohm'] / g, 4))
        rows.append(row)
    return dict(pcb_sha256=digest(path), copper_depths_mm={board.GetLayerName(i): round(z, 6)
                for i, z in zip(layers, zs)}, depth_source='supplied' if stack else 'even_spacing',
                shared_load=[r['channel'] for r in rows if r['pickup'] == 'shared_load_copper'],
                shared_bus=[r['channel'] for r in rows if which != 'core' and r['bus']['shared_steps']],
                channels=rows)


def self_test():
    # Two equal parallel feeds and a zero-current sense branch.
    def edge(i, j, r):
        return Edge(i, j, r, (0, 0), (1, 0), (k.F_Cu,))
    v = potentials([edge(0, 1, 6), edge(0, 2, 2), edge(2, 1, 4), edge(1, 3, 10)], 1, 0)
    require(abs(v[3]-3) < EPS and abs(v[2]-1) < EPS, ('parallel fixture', v))

    # Either leg can leave the barrel first. Reversing the two layers must
    # give the same result, with zero common drop for either leg on F.Cu.
    origin = (0., 0.)
    depths = {k.F_Cu: 0., k.In2_Cu: .32, k.B_Cu: 1.6}
    via = copper.Conductor(-1, origin, origin, .45, .2)
    for drive in depths:
        for read in depths:
            parts = [via, copper.Conductor(k.F_Cu, origin, origin, .2, name='pad')]
            for p, tag, level in [((1., 0.), 'drive', drive), ((0., 1.), 'read', read)]:
                parts += [copper.Conductor(level, origin, p, .1), copper.Conductor(level, p, p, .2, name=tag)]
            gain, _ = Net(parts, depths).coupling('pad', 'read', 'drive')
            expect = min(depths[drive], depths[read])/copper.HEIGHT
            require(abs(gain-expect*via.via_cost()) < EPS, ('via fixture', drive, read, gain, expect))

    # The input samples the middle of a horizontal trunk.
    parts = [copper.Conductor(k.F_Cu, origin, (2., 0.), .5),
             copper.Conductor(k.F_Cu, (1., 0.), (1., 2.), .1)]
    for p, label in [(origin, 'pad'), ((2., 0.), 'drive'), ((1., 2.), 'read')]:
        parts.append(copper.Conductor(k.F_Cu, p, p, .1, name=label))
    gain, _ = Net(parts, depths).coupling('pad', 'read', 'drive')
    require(abs(gain-copper.RHO/(.5*copper.SURFACE)) < EPS, ('midpoint fixture', gain))
    try:
        Net(parts[:-2] + [copper.Conductor(k.F_Cu, (8., 1.), (8., 1.), .1, name='open')], depths)
    except ValueError as err:
        require('unconnected copper' in str(err), err)
    else:
        raise ValueError('missing open-circuit diagnosis')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=HW/'output')
    parser.add_argument('--board', choices=NAMES, action='append')
    parser.add_argument('--report', type=Path)
    parser.add_argument('--base-depths-mm', help='Ten comma-separated foil depths from 0 to 1.6 inclusive')
    parser.add_argument('--require-independent', action='store_true')
    parser.add_argument('--self-test', action='store_true')
    args = parser.parse_args()
    self_test()
    print('Shunt geometry and circuit fixtures passed', flush=True)
    if args.self_test:
        return
    stack = [float(x) for x in args.base_depths_mm.split(',')] if args.base_depths_mm is not None else None
    report = dict(
        assumptions=dict(temperature_c=20, rho_ohm_mm2_per_m=copper.RHO, outside_mm=copper.SURFACE,
                         inside_mm=copper.INNER, board_mm=copper.HEIGHT, plating_mm=copper.BARREL,
                         typical_bus_input_ohm=BUS_INPUT_OHM,
                         bus_input_reference='https://www.ti.com/lit/ds/symlink/ina226.pdf'),
        scope='DC centreline resistor network. Ideal pads and PTH connector lands. Each occupied via '
              'interval uses its own depth. Equal foil spacing unless supplied. KCL includes parallel '
              'tracks. Shared steps locate the voltage changes along one minimum-resistance pickup route. '
              'Contact coordinates are via centres or trace exits. Positive axial offset points inward. '
              'Positive current is outward at E28 and inward at the Core. Each load case uses one '
              'connector contact and ideal open-circuit INA inputs. The separate VBUS estimate assumes '
              'a 100 ohm filter and nominal voltage. Excludes pad spreading, solder, temperature rise, '
              'other tap currents, tolerances, transient coupling and ADC errors. Independent routing '
              'does not qualify measurement accuracy. These are estimates, not calibration corrections.',
        boards={})
    for name in args.board or NAMES:
        board = screen(args.output/name/(name+'.kicad_pcb'), name, stack if name == 'base' else None)
        report['boards'][name] = board
        print(name, len(board['channels']), 'monitors. Shared load', board['shared_load'],
              'shared VBUS', board['shared_bus'], flush=True)
    if args.report:
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    if args.require_independent and any(b['shared_load'] or b['shared_bus'] for b in report['boards'].values()):
        raise SystemExit('Pickup path shares load or VBUS copper. See channel details.')


if __name__ == '__main__':
    main()
