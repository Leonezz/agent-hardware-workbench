#!/usr/bin/env python3
"""Screen the saved G1 PCB copper. Run from the workspace root with KiCad 10.

  /Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/3.9/bin/python3.9 -B hardware/tools/check_channels.py --report hardware/output/channels.json

Use --self-test for the geometry fixtures, --board core for just one board and
--output DIR for a different root containing core/core.kicad_pcb etc.
Review priorities are geometric heuristics. A completed scan is not a pass.
"""
import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from heapq import heappop, heappush
from itertools import permutations
import json
import math
from pathlib import Path

import pcbnew as k
import copper
from check_kicad import HW, MM, NAMES, digest, pair_specs, position, require

# Only directly adjacent ground layers count. In4 on Base is a small patch.
REFERENCE = {
    'base': {'F.Cu': 'In1.Cu', 'In2.Cu': 'In1.Cu', 'In3.Cu': 'In4.Cu', 'In7.Cu': 'In8.Cu',
             'B.Cu': 'In8.Cu'},
    'core': {'F.Cu': 'In1.Cu', 'In2.Cu': 'In1.Cu', 'In3.Cu': 'In4.Cu', 'B.Cu': 'In4.Cu'},
    'io': {'F.Cu': 'In1.Cu'},
}
WIDE = .48  # Three times the current G1 project editor gap of 0.16 mm.
TRIM = .20
ANGLE = math.cos(math.radians(5))
ACTIONS = {
    'reference_gap': 'Inspect the saved reference fill and nearby holes. Move nonessential vias '
                     'or reroute the pair over continuous GND. Refill and recheck both polarities.',
    'separation': 'Bring the two traces together through the escape and redistribute tuning. '
                  'Check the resulting geometry against the fabricator stack and channel model.',
    'layer_asymmetry': 'Check the actual transition and duplicate-contact branches on both legs. '
                       'Model barrels, via stubs and layer-dependent delay before signing off skew.',
    'return_transition': 'Move or add a GND stitch that lands on both reference pours near the signal via.',
    'connector_return': 'Check GND pin assignment, connector field and shared return with the mating part.',
    'magnetic_return': 'Review the CT or common-mode capacitor GND fanout and the local stitch location.',
}


def vec(xy):
    return k.VECTOR2I(*(round(n*MM) for n in xy))


def xy4(p):
    return [round(n, 4) for n in p]


def pct(value, total):
    return round(100*value/total, 2) if total else None


def smd_layer(pad):
    # PAD.GetLayer() also returns F.Cu for many bottom-side pads in KiCad 10.
    layer, = (lid for lid in (k.F_Cu, k.B_Cu) if pad.IsOnLayer(lid))
    return layer


@dataclass(frozen=True, order=True)
class Line:
    a: tuple
    b: tuple
    width: float

    def __post_init__(self):
        dx, dy = self.b[0]-self.a[0], self.b[1]-self.a[1]
        d = math.hypot(dx, dy)
        require(d > 0, ('zero-length track', self.a))
        object.__setattr__(self, 'length', d)
        object.__setattr__(self, 'u', (dx/d, dy/d))

    def point(self, distance):
        return self.a[0]+self.u[0]*distance, self.a[1]+self.u[1]*distance

    def nearest(self, p):
        d = (p[0]-self.a[0])*self.u[0] + (p[1]-self.a[1])*self.u[1]
        return self.point(max(0., min(d, self.length))), 0 <= d <= self.length

    def seg(self):
        return k.SEG(vec(self.a), vec(self.b))


def chains(lines):
    """Maximal non-branching paths. KiCad track order and start/end are arbitrary."""
    lines = sorted(Line(min(s.a, s.b), max(s.a, s.b), s.width) for s in lines)
    edges = defaultdict(list)
    for i, s in enumerate(lines):
        edges[s.a].append(i)
        edges[s.b].append(i)
    left = set(range(len(lines)))
    for start in sorted(edges, key=lambda p: (len(edges[p]) == 2, p)):
        for i in edges[start]:
            if i not in left:
                continue
            p, path = start, []
            while i in left:
                left.remove(i)
                line = lines[i]
                q = line.b if p == line.a else line.a
                s = Line(p, q, line.width)
                if path and path[-1].width == s.width and math.dist(path[-1].u, s.u) < 1e-8:
                    s = Line(path.pop().a, q, s.width)
                path.append(s)
                if len(edges[q]) != 2:
                    break
                i = next(i2 for i2 in edges[q] if i2 != i)
                p = q
            yield path


def nearest_mate(s, p, others):
    """Choose the nearest opposite track edge. Ties prefer projected parallel runs."""
    if not others:
        return None, False
    best = None
    for t in others:
        q, inside = t.nearest(p)
        parallel = inside and abs(s.u[0]*t.u[0]+s.u[1]*t.u[1]) >= ANGLE
        candidate = math.dist(p, q)-(s.width+t.width)/2, not parallel
        if best is None or candidate < best:
            best = candidate
    return best[0], not best[1]


def closest(s, t):
    # KiCad's segment distance also catches interior intersections. Find the
    # nearest point on the first segment, then its projection onto the second.
    a, b = s.seg(), t.seg()
    p = a.NearestPoint(b)
    d = a.Distance(b)/MM
    return d-(s.width+t.width)/2, d, position(p), position(b.NearestPoint(p))


class Spacing:
    def __init__(self):
        self.total = self.parallel = self.wide = self.close_parallel = self.missing = 0.
        self.gaps = []

    def add(self, mm, gap, parallel):
        self.total += mm
        if gap is None:
            self.missing += mm
            return
        self.gaps.append((gap, mm))
        if parallel:
            self.parallel += mm
            if gap <= WIDE:
                self.close_parallel += mm
        if gap > WIDE:
            self.wide += mm

    def stats(self):
        def quantile(f):
            remaining = f*(self.total-self.missing)
            for gap, mm in sorted(self.gaps):
                remaining -= mm
                if remaining <= 1e-9:
                    return round(gap, 4)
        return dict(mm=round(self.total, 4), parallel_pct=pct(self.parallel, self.total),
                    close_parallel_pct=pct(self.close_parallel, self.total),
                    wide_pct=pct(self.wide, self.total), wide_mm=round(self.wide, 4),
                    missing_mate_layer_mm=round(self.missing, 4),
                    median_gap_mm=quantile(.50), p95_gap_mm=quantile(.95))


@dataclass(frozen=True, order=True)
class Hole:
    xy: tuple
    net: str
    label: str
    radius: float
    drill: float


def matched(a, b):
    """Minimum total XY distance assignment, independent of via enumeration."""
    a, b = sorted(a), sorted(b)
    if len(a) > len(b):
        return [(y, x) for x, y in matched(b, a)]
    require(len(b) <= 8, 'unexpected G1 via count for one signal')
    _, chosen = min((sum(math.dist(x.xy, y.xy) for x, y in zip(a, perm)), perm)
                    for perm in permutations(b, len(a)))
    return list(zip(a, chosen)) + [(None, y) for y in b if y not in chosen]


class Ground:
    """Even-odd test on the saved KiCad contour with a horizontal band index.

    Base has over 100,000 vertices per plane. KiCad's fractured outline encodes
    holes with double backtracking edges. Boundary hits and unfractured holes
    use KiCad's native test. Coordinates stay in integer nanometres.
    """
    BAND = MM//10

    def __init__(self, fill, largest):
        self.fill, self.largest = fill, largest
        self.bands = defaultdict(list)
        if fill.HasHoles():
            return
        points = [(p.x, p.y) for p in fill.Outline(largest).CPoints()]
        a = points[-1]
        for b in points:
            (x, y), (u, v) = (a, b) if a[1] <= b[1] else (b, a)
            edge = x, y, u, v
            for band in range(y//self.BAND, v//self.BAND+1):
                self.bands[band].append(edge)
            a = b

    def native(self, p):
        return self.fill.Contains(vec(p), self.largest)

    def contains(self, p):
        if not self.bands:
            return self.native(p)
        px, py = round(p[0]*MM), round(p[1]*MM)
        inside = False
        for x, y, u, v in self.bands.get(py//self.BAND, ()):
            if y <= py <= v and (px <= x or px <= u):
                cross = (py-y)*(u-x)-(px-x)*(v-y)
                if cross == 0 and (px >= x or px >= u):
                    return self.native(p)
                if py < v and cross > 0:
                    inside = not inside
        return inside


class Artwork:
    def __init__(self, board, name):
        self.board, self.ref = board, REFERENCE[name]
        require(board.GetCopperLayerCount() == {'base': 10, 'core': 6, 'io': 4}[name],
                ('review reference map for changed stack', name))
        self.planes, self.clearance, self.area = {}, {}, {}
        for z in board.Zones():
            if z.GetIsRuleArea() or z.GetNetname() != 'GND':
                continue
            layer = board.GetLayerName(z.GetLayer())
            require(z.IsFilled() and z.HasFilledPolysForLayer(z.GetLayer()), ('save filled zone', layer))
            fill = z.GetFilledPolysList(z.GetLayer())
            require(fill.OutlineCount() and layer not in self.planes, ('review GND zones', layer))
            largest = max(range(fill.OutlineCount()), key=lambda i: abs(fill.Outline(i).Area()))
            self.planes[layer] = Ground(fill, largest)
            self.clearance[layer] = z.GetLocalClearance()/MM
            self.area[layer] = round(abs(fill.Outline(largest).Area())/MM**2, 3)
        require(set(self.ref.values()) <= self.planes.keys(), ('missing GND layer', name))
        self.tracks, self.vias = defaultdict(lambda: defaultdict(list)), defaultdict(list)
        self.pads, self.holes, self.ground = defaultdict(list), [], []
        self.touch = {}
        for t in board.GetTracks():
            n, kind = t.GetNetname(), t.GetClass()
            if kind == 'PCB_VIA':
                require((t.TopLayer(), t.BottomLayer()) == (k.F_Cu, k.B_Cu),
                        ('review non-through via', n, position(t.GetPosition())))
                h = Hole(position(t.GetPosition()), n, 'via', t.GetWidth(k.F_Cu)/(2*MM),
                         t.GetDrillValue()/MM)
                self.vias[n].append(h)
                self.holes.append(h)
            else:
                require(kind == 'PCB_TRACK', ('unsupported copper primitive', kind, n))
                layer = board.GetLayerName(t.GetLayer())
                self.tracks[n][layer].append(Line(position(t.GetStart()), position(t.GetEnd()),
                                                  t.GetWidth()/MM))
        for f in board.GetFootprints():
            for p in f.Pads():
                n, drill = p.GetNetname(), p.GetDrillSize().x/MM
                label = f.GetReference()+'.'+p.GetNumber()
                self.pads[n].append((label, p))
                if drill:
                    h = Hole(position(p.GetPosition()), n, label, max(position(p.GetSize()))/2, drill)
                    self.holes.append(h)
                    if n == 'GND':
                        require(p.GetAttribute() == k.PAD_ATTRIB_PTH, ('GND pad not plated', label))
        self.holes.sort()
        self.ground = [h for h in self.holes if h.net == 'GND']
        self.others = [h for h in self.holes if h.net != 'GND']

    def covers(self, ref, p):
        return self.planes[ref].contains(p)

    def returns(self, p, refs, connector=None):
        # A drill nearby is useful only if it actually lands in each target
        # main GND polygon. A same-footprint pin is required across a connector.
        candidates = (h for h in self.ground if not connector or h.label.startswith(connector+'.'))
        for d, h in sorted((math.dist(p, h.xy), h) for h in candidates):
            for ref in refs:
                if (ref, h) not in self.touch:
                    self.touch[ref, h] = self.covers(ref, h.xy)
                if not self.touch[ref, h]:
                    break
            else:
                return dict(mm=round(d, 4), at=h.xy, kind=h.label)
        return None

    def layers(self, h):
        layers = {layer for layer, lines in self.tracks[h.net].items()
                  if any(math.dist(h.xy, s.nearest(h.xy)[0]) <= h.radius+s.width/2+1e-6
                         for s in lines)}
        # A filled via in T3.14 on Base goes straight into an SMD land.
        for _, pad in self.pads[h.net]:
            if pad.GetDrillSize().x:
                continue
            lid = smd_layer(pad)
            if pad.GetEffectivePolygon(lid).Distance(vec(h.xy)) <= h.radius*MM:
                layers.add(self.board.GetLayerName(lid))
        return sorted(layers)

    def nearby(self, p):
        h = min(self.others, key=lambda h: math.dist(p, h.xy)-h.radius)
        return dict(net=h.net, kind=h.label, at=h.xy, center_mm=round(math.dist(p, h.xy), 4))


def routed_mm(art, nets):
    layer_mm = Counter()
    for n in nets:
        for layer, lines in art.tracks[n].items():
            layer_mm[layer] += math.fsum(s.length for s in lines)
    return {layer: round(mm, 5) for layer, mm in sorted(layer_mm.items())}


def span(samples):
    """A run includes bends but stops at endpoints, branch points and vias."""
    mid = sum(row[0] for row in samples)/2
    for length, centre, a, b in samples:
        mid -= length
        if mid <= 0:
            break
    return dict(mm=round(math.fsum(r[0] for r in samples), 4), start=xy4(samples[0][2]),
                mid=xy4(centre), end=xy4(samples[-1][3]))


def priority(kind, value, ss=False):
    if kind == 'reference_gap':
        high, medium = (.30, .0) if ss else (1., .25)
    elif kind == 'separation':
        high, medium = (2., 1.) if ss else (5., 2.)
    else:
        high, medium = 2., 1.
    return 'P1' if value >= high else 'P2' if value >= medium else 'P3'


def measure(art, net, mate, family, step, full, straight, gaps, wide_runs):
    """Project the entire centreline, even inside launches and around corners."""
    ss = family == 'usb_ss'
    local = [h for h in art.holes if h.net == net]
    results = {}
    for layer, lines in sorted(art.tracks[net].items()):
        ref = art.ref[layer]
        lid = art.board.GetLayerID(layer)
        pads = [p.GetEffectivePolygon(lid) for _, p in art.pads[net] if p.IsOnLayer(lid)]
        paired = art.tracks[mate].get(layer, [])
        widths = {s.width for s in lines} | {s.width for s in paired}
        require(len(widths) == 1, ('section needs a nonuniform pair model', net, mate, layer, widths))
        missing = launch = total = 0.
        sections = defaultdict(float)
        for path in chains(lines):
            gap_run, wide_run = [], []

            def flush_gap():
                if gap_run:
                    event = span(gap_run)
                    gaps.append(dict(priority=priority('reference_gap', event['mm'], ss),
                                     net=net, layer=layer, reference=ref, **event,
                                     nearest_hole=art.nearby(event['mid'])))
                    gap_run.clear()

            def flush_wide():
                if wide_run:
                    wide_runs.append(dict(net=net, layer=layer, **span(wide_run)))
                    wide_run.clear()

            for s in path:
                count = math.ceil(s.length/step)
                ds = s.length/count
                for i in range(count):
                    offset = (i+.5)*ds
                    p = s.point(offset)
                    sample = ds, p, s.point(i*ds), s.point((i+1)*ds)
                    total += ds
                    dist = min((math.dist(p, h.xy)-h.radius for h in local), default=math.inf)
                    void = not art.covers(ref, p)
                    if void:
                        missing += ds
                    if void and dist > art.clearance[ref]+.01:
                        gap_run.append(sample)
                    else:
                        if void:
                            launch += ds
                        flush_gap()
                    gap, parallel = nearest_mate(s, p, paired)
                    full.add(ds, gap, parallel)
                    if min(offset, s.length-offset) >= TRIM and dist > TRIM and not any(
                            poly.Contains(vec(p)) for poly in pads):
                        straight.add(ds, gap, parallel)
                        if parallel:
                            sections[s.width, round(gap, 2)] += ds
                    if gap is not None and gap > WIDE:
                        wide_run.append(sample)
                    else:
                        flush_wide()
            flush_gap()
            flush_wide()
        results[layer] = dict(reference=ref, mm=round(total, 5), width_mm=widths.pop(),
                              parallel_sections=[dict(width_mm=w, gap_mm=g, length_mm=round(d, 5))
                                                 for (w, g), d in sorted(sections.items())],
                              all_void_mm=round(missing, 4),
                              own_launch_void_mm=round(launch, 4), other_void_mm=round(missing-launch, 4))
    return results


def via_record(art, h, findings):
    if h is None:
        return None
    layers = art.layers(h)
    refs = sorted({art.ref[layer] for layer in layers})
    require(len(layers) >= 2, ('unresolved signal via', h))
    tap = art.returns(h.xy, refs)
    if len(refs) > 1 and (tap is None or tap['mm'] >= 1):
        findings.append(dict(kind='return_transition', net=h.net, at=h.xy, references=refs,
                             priority=priority('return_transition', tap['mm'] if tap else math.inf),
                             nearest_ground=tap))
    return dict(net=h.net, at=h.xy, layers=layers, diameter_mm=2*h.radius, drill_mm=h.drill,
                references=refs, nearest_ground=tap)


def connector(art, h, findings):
    designator = h.label.split('.')[0]
    layers = art.layers(h)
    require(layers, ('unresolved connector launch', h))
    refs = sorted({art.ref[layer] for layer in layers})
    mate = art.returns(h.xy, refs, designator)
    distance = mate['mm'] if mate else math.inf
    row = dict(net=h.net, at=h.xy, pad=h.label, layers=layers,
               interface=art.board.FindFootprintByReference(designator).GetValue(),
               nearest_ground_pin=mate, nearest_board_ground=art.returns(h.xy, refs))
    if distance >= 3:
        findings.append(dict(kind='connector_return', priority='P1' if distance >= 4 else 'P2', **row))
    return row


def screen_pair(art, spec, step, findings):
    family, legs, signs, _ = spec
    nets = [[leg+sign for leg in legs] for sign in signs]
    full, straight = Spacing(), Spacing()
    copper, minima, gaps, wide, transitions = {}, [], [], [], []
    for pos, neg in zip(*nets):
        for n, m in ((pos, neg), (neg, pos)):
            require(n in art.tracks and art.pads[n], ('missing pair leg', n))
            require(art.tracks[n].keys() <= art.ref.keys(), ('review adjacent references', n))
            copper[n] = measure(art, n, m, family, step, full, straight, gaps, wide)
        for layer in sorted(art.tracks[pos].keys() & art.tracks[neg].keys()):
            edge, centre, p, q = min(closest(s, t) for s in art.tracks[pos][layer]
                                    for t in art.tracks[neg][layer])
            minima.append(dict(layer=layer, nets=[pos, neg], edge_mm=round(edge, 6),
                               centre_mm=round(centre, 6), xy_pn=[xy4(p), xy4(q)]))
        for x, y in matched(art.vias[pos], art.vias[neg]):
            a, b = (via_record(art, h, findings) for h in (x, y))
            same = bool(a and b and all(a[key] == b[key] for key in ('diameter_mm', 'drill_mm', 'layers')))
            transitions.append(dict(positive=a, negative=b, symmetric=same,
                                    distance_mm=round(math.dist(x.xy, y.xy), 4) if x and y else None))
            if not same:
                findings.append(dict(kind='layer_asymmetry', priority='P1' if family == 'usb_ss' else 'P2',
                                     positive=a, negative=b))
    for event in gaps:
        findings.append(dict(kind='reference_gap', **event))
    worst = max(wide, key=lambda r: r['mm'], default=None)
    if worst:
        level = priority('separation', worst['mm'], family == 'usb_ss')
        findings.append(dict(kind='separation', priority=level, **worst))
    mm = [routed_mm(art, ns) for ns in nets]
    sums = [math.fsum(s.length for n in ns for lines in art.tracks[n].values() for s in lines)
            for ns in nets]
    return dict(family=family, positive=nets[0], negative=nets[1], layer_mm_pn=mm,
                length_mm_pn=[round(s, 5) for s in sums], delta_mm=round(abs(sums[0]-sums[1]), 5),
                via_count_pn=[sum(len(art.vias[n]) for n in ns) for ns in nets],
                via_symmetry=all(r['symmetric'] for r in transitions), via_pairs=transitions,
                closest_by_leg_layer=minima, all_spacing=full.stats(), straight_spacing=straight.stats(),
                longest_wide=worst, coverage=copper, other_void_count=len(gaps),
                other_void_mm=round(sum(r['mm'] for r in gaps), 4),
                connector_pins=[connector(art, h, findings) for h in art.holes
                                if h.net in copper and h.label.startswith('J')])


def ground_route(art, label, pad, ref):
    """Trace physical GND copper from a capacitor on one outer layer to a plane tap.

    Limit graph size to a local window. Leave an unresolved result visible if
    there is no trace path in this window. Do not substitute a nearby via.
    """
    origin, lid = position(pad.GetPosition()), smd_layer(pad)
    items, taps = [], {}
    for name, p in sorted(art.pads['GND'], key=lambda entry: entry[0]):
        point = position(p.GetPosition())
        if p.IsOnLayer(lid) and math.dist(origin, point) <= 8:
            if p.GetDrillSize().x and art.covers(ref, point):
                taps[len(items)] = point, name
            items.append(copper.Conductor(lid, point, point, 0, pad=p.GetEffectivePolygon(lid), name=name))
    for h in art.ground:
        if h.label == 'via' and math.dist(origin, h.xy) <= 8:
            if art.covers(ref, h.xy):
                taps[len(items)] = h.xy, h.label
            items.append(copper.Conductor(lid, h.xy, h.xy, 2*h.radius))
    for s in sorted(art.tracks['GND'][art.board.GetLayerName(lid)]):
        if math.dist(origin, s.nearest(origin)[0]) <= 8:
            items.append(copper.Conductor(lid, s.a, s.b, s.width))
    graph = copper.Mesh(items)
    queue = [(0., node) for node in graph.ends[label]]
    seen = set()
    while queue:
        d, node = heappop(queue)
        if node in seen:
            continue
        seen.add(node)
        if node[0] in taps:
            xy, kind = taps[node[0]]
            return dict(at=xy, kind=kind, centre_distance_mm=round(math.dist(origin, xy), 4),
                        trace_mm=round(d, 4))
        for dest, _, length in graph.graph[node]:
            if dest not in seen:
                heappush(queue, (d+length, dest))
    return None


def magnetics(art, findings):
    """Locate each real winding tap, its termination and the capacitor ground."""
    result, fanouts = [], {}
    for f in sorted(art.board.GetFootprints(), key=lambda fp: fp.GetReference()):
        if f.GetValue() != 'H2424-R':
            continue
        for pad in sorted(f.Pads(), key=lambda p: int(p.GetNumber()) if p.GetNumber() else 0):
            n = pad.GetNetname()
            if not n.endswith('CT'):
                continue
            # PHY CT -> capacitor. Line CT -> resistor -> common capacitor.
            terminal, = [p.split('.')[0] for p, _ in art.pads[n] if p.startswith(('C', 'R'))]
            cm = None
            if terminal.startswith('R'):
                cm, = [p.GetNetname() for p in art.board.FindFootprintByReference(terminal).Pads()
                       if p.GetNetname().endswith('_CM')]
                cap, = [p.split('.')[0] for p, _ in art.pads[cm] if p.startswith('C')]
            else:
                cap = terminal
            label, g = next((p, g) for p, g in art.pads['GND'] if p.startswith(cap+'.'))
            ref = art.ref[art.board.GetLayerName(smd_layer(g))]
            xy = position(g.GetPosition())
            tap = art.returns(xy, [ref])
            if label not in fanouts:
                route = fanouts[label] = ground_route(art, label, g, ref)
                distance = max(route['centre_distance_mm'], route['trace_mm']) if route else math.inf
                if distance >= 1:
                    findings.append(dict(kind='magnetic_return', priority=priority('magnetic_return', distance),
                                         net=cm or n, pad=label, at=xy, reference=ref, nearest_ground=tap,
                                         routed_ground=route))
            result.append(dict(pad=f.GetReference()+'.'+pad.GetNumber(), at=position(pad.GetPosition()),
                               net=n, track_mm=routed_mm(art, [n]), vias=len(art.vias[n]), terminal=terminal,
                               common_node=cm, cap_ground=label, ground_at=xy, reference=ref, nearest_ground=tap,
                               routed_ground=fanouts[label]))
    return result


def screen(path, name, step):
    before = digest(path)
    board = k.LoadBoard(str(path))
    require(board is not None, ('failed to open PCB', path))
    art = Artwork(board, name)
    findings = []
    pairs = [screen_pair(art, spec, step, findings) for spec in pair_specs(name)]
    taps = magnetics(art, findings)
    require(len(taps) == {'base': 40, 'core': 8, 'io': 0}[name], ('review transformer coverage', name))
    require(len(pairs) == {'base': 41, 'core': 18, 'io': 0}[name], ('review channel coverage', name))
    require(before == digest(path), ('PCB changed during scan', name))
    findings.sort(key=lambda r: (r['priority'], r['kind'], -r.get('mm', 0), r.get('net', '')))
    summary = dict(pair_count=len(pairs), families=dict(Counter(r['family'] for r in pairs)),
                   priorities=dict(Counter(r['priority'] for r in findings)),
                   by_kind=dict(Counter(r['kind'] for r in findings)),
                   via_count=sum(sum(r['via_count_pn']) for r in pairs),
                   connector_signal_pins=sum(len(r['connector_pins']) for r in pairs),
                   other_void_mm=round(sum(r['other_void_mm'] for r in pairs), 4),
                   pairs_with_other_void=sum(r['other_void_count'] > 0 for r in pairs))
    print(name, summary, flush=True)
    return dict(pcb_sha256=before, reference_map=art.ref, main_ground_mm2=art.area,
                summary=summary, findings=findings, pairs=pairs, transformer_taps=taps)


def self_test():
    a, b = Line((0, 0), (1, 0), .14), Line((1, 0), (2, 0), .14)
    c, d = Line((2, 0), (2, 1), .14), Line((.5, .3), (2, .3), .14)
    for order in permutations([a, b, c]):
        pieces = [Line(s.b, s.a, s.width) if i % 2 else s for i, s in enumerate(order)]
        require(list(chains(pieces)) == [[Line((0, 0), (2, 0), .14), c]], 'path order')
    gap, parallel = nearest_mate(a, (.75, 0), [d])
    require(parallel and abs(gap-.16) < 1e-9, 'parallel gap')
    require(not nearest_mate(a, (.25, 0), [d])[1], 'endpoint mistaken for parallel')
    require(nearest_mate(a, (.5, 0), []) == (None, False), 'unpaired layer')
    require(abs(closest(b, d)[0]-.16) < 1e-6 and closest(c, d)[1] == 0, 'minimum gap')
    def hole(x):
        return Hole((x, 0), 'n', 'via', .225, .2)
    for x in permutations([hole(0), hole(10)]):
        for y in permutations([hole(9), hole(1)]):
            require(matched(x, y) == [(hole(0), hole(1)), (hole(10), hole(9))], 'via order')
    require(matched([hole(0)], []) == [(hole(0), None)], 'unpaired via')
    sp = Spacing()
    for args in [(.2, .16, True), (.5, .6, False), (.3, None, False)]:
        sp.add(*args)
    require(sp.stats()['wide_pct'] == 50 and sp.stats()['parallel_pct'] == 20, 'weighted fractions')
    for reverse in (False, True):
        notch = [(0, 0), (3, 0), (3, 2), (2, 2), (2, .5), (1, .5), (1, 2), (0, 2)]
        polygon = k.SHAPE_POLY_SET()
        polygon.NewOutline()
        for point in (reversed(notch) if reverse else notch):
            polygon.Append(vec(point))
        plane = Ground(polygon, 0)
        for x in range(-1, 14):
            for y in range(-1, 10):
                p = x/4, y/4
                require(plane.contains(p) == plane.native(p), ('GND contour index', p))
        require(not plane.contains((1.5, 1)) and plane.contains((.5, 1)), 'missed notch')
    print('Geometry fixtures passed', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=HW/'output', help='directory containing board folders')
    parser.add_argument('--board', action='append', choices=NAMES)
    parser.add_argument('--report', type=Path)
    parser.add_argument('--step-mm', default=.01, type=float, help='largest centreline sample bin, 0.01 to 0.20 mm')
    parser.add_argument('--self-test', action='store_true', help='run fixtures only')
    args = parser.parse_args()
    self_test()
    if args.self_test:
        return
    require(.01 <= args.step_mm <= .20, 'choose --step-mm in [0.01, 0.20]')
    if args.report:
        require(args.report.suffix.lower() == '.json', 'report must be JSON')
    report = dict(
        scope='Saved KiCad copper only. Review priorities are local heuristics, not release limits. '
              'No impedance, timing, SI, PI, EMI, isolation or connector qualification. No refill or DRC.',
        kicad=k.GetBuildVersion(), max_step_mm=args.step_mm,
        method=dict(
            coverage='Pairs follow check_kicad.pair_specs, including every series leg and duplicate USB contact. '
                     'IO has no in-scope pairs. Lengths sum all planar track centrelines and exclude barrels and parts.',
            spacing='Length-weighted midpoint bins on both legs. Nearest opposite track edge on the same layer '
                    'and corresponding series leg. Parallel needs projection inside the mate and axis difference '
                    'at most 5 degrees. Wide means >0.48 mm edge gap. Close-parallel means parallel and not wide. '
                    'Missing mate layers remain in the denominator, counted separately from wide. Quantiles use '
                    'only bins with a mate. Minima use complete track segments, excluding pads and vias.',
            straight='Straight-only metrics omit same-net pad interiors, points within 0.20 mm of a same-net '
                     'drilled land edge, and 0.20 mm at either end of each merged straight. All-track metrics, '
                     'longest wide runs and reference checks include turns and launches. Per-layer parallel_sections '
                     'use only straight samples with a parallel mate, binning the copper edge gap to 0.01 mm.',
            ground='Test every centreline bin against the largest saved GND contour on the adjacent designated '
                   'layer. Own launch means within same-net drilled land radius plus actual zone clearance and '
                   '0.01 mm polygon allowance. Every remaining void is listed. A missing projection can be an '
                   'antipad or local opening within a connected plane. Nearest non-GND hole is context only. '
                   'Sampling may miss shorter gaps. Run edges are estimated within one bin per end.',
            returns='Distances are XY centre distances to the nearest GND through via or plated pad inside '
                    'all named main GND fills. Connector pin requires that same connector. No return current '
                    'or path length is inferred. Magnetic CT trace sums exclude the common branch after R. '
                    'Ground proximity for line-side pairs concerns shared common-mode return only.',
            magnetic_ground='Separately trace the capacitor GND pad to a plane tap on its actual board face. '
                            'Use shortest connected track length with pad interiors equipotential, admitting '
                            'tracks within 8 mm and lands with centres within 8 mm. No plane spreading. '
                            'Rank by the larger of that length and the reached tap centre distance. '
                            'A null routed_ground means unresolved within this window and is ranked P1.',
            vias='Per series leg minimum total XY assignment. Symmetry compares count, touched layers, diameter '
                 'and drill. Contacts include overlaps with same-net SMD lands and tracks. All vias through.',
            ranking='P1/P2 thresholds in mm. Reference void 1.00/0.25, SS 0.30/any. Longest wide run per pair '
                    '5/2, SS 2/1. Changed-reference stitch and capacitor GND 2/1, connector GND pin 4/3. '
                    'Via mismatch P1 on SS and P2 elsewhere. P3 lists shorter voids or wide runs. '
                    'Distances below the return thresholds remain in the detailed records.'),
        actions=ACTIONS, boards={})
    for name in dict.fromkeys(args.board or NAMES):
        path = (args.output/name/(name+'.kicad_pcb')).resolve()
        report['boards'][name] = screen(path, name, args.step_mm)
    if args.report:
        args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False)+'\n',
                               encoding='utf-8')


if __name__ == '__main__':
    main()
