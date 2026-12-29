"""Compare discrete DC paths and access to the main filled island in KiCad 10.

This screening calculation excludes resistance within a pour, parallel paths,
pad and contact spreading, devices, solder, return current and self heating.
"""
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from heapq import heappush, heappop
from itertools import combinations
import math

import pcbnew as k

MM = 1_000_000
RHO = .01724  # ohm mm²/m at 20 °C, equivalently milliohm mm²/mm
# Nominal 1 oz surface and 0.6 mil inner copper. Use 18 µm for the
# barrel rather than treating an average plating figure as a minimum.
# Confirm copper weights, hole plating and finished diameters with CAM.
SURFACE = .035
INNER = .0152
HEIGHT = 1.60
BARREL = .018


@dataclass
class Conductor:
    layer: int
    start: tuple
    end: tuple
    width: float
    drill: float = 0
    pad: object = None
    name: str = ""

    def point(self, t):
        return tuple(a + t*(b-a) for a, b in zip(self.start, self.end))

    def project(self, p):
        ax, ay = self.start
        dx, dy = self.end[0]-ax, self.end[1]-ay
        den = dx*dx + dy*dy
        if not den:
            return 0.
        return min(1., max(0., ((p[0]-ax)*dx+(p[1]-ay)*dy)/den))

    def line(self):
        return k.SEG(*(round(v*MM) for v in self.start + self.end))

    def thickness(self):
        return SURFACE if self.layer in (k.F_Cu, k.B_Cu) else INNER

    def via_cost(self):
        return RHO*HEIGHT/(math.pi*self.drill*BARREL) if self.drill else 0.


def coords(point):
    return point.x/MM, point.y/MM


def junction(a, b):
    """Two offsets in [0, 1] at an overlap. Rigid bodies are equipotentials."""
    if a.layer != b.layer and -1 not in (a.layer, b.layer):
        return None
    if a.pad is not None:
        if b.pad is not None:
            return (0., 0.) if a.pad.Collide(b.pad, 1) else None
        if not a.pad.Collide(b.line(), round(b.width*MM/2)+1):
            return None
        return 0., b.project(a.start)
    if b.pad is not None:
        link = junction(b, a)
        return link[::-1] if link is not None else None

    # Centreline crossing or the nearest point to a rounded end.
    gap = (a.width+b.width)*.5 + 1e-6
    if any(max(u, v)+gap < min(x, y) or max(x, y)+gap < min(u, v)
           for u, v, x, y in zip(a.start, a.end, b.start, b.end)):
        return None
    x, y = a.start
    v, w = b.start
    dx, dy = a.end[0]-x, a.end[1]-y
    dv, dw = b.end[0]-v, b.end[1]-w
    det = dx*dw-dy*dv
    if abs(det) > 1e-10:
        u, t = ((v-x)*dw-(w-y)*dv)/det, ((v-x)*dy-(w-y)*dx)/det
        if 0 <= u <= 1 and 0 <= t <= 1:
            return u, t
    options = ((0., b.project(a.start)), (1., b.project(a.end)),
               (a.project(b.start), 0.), (a.project(b.end), 1.))
    d, ta, tb = min((math.dist(a.point(u), b.point(t)), u, t) for u, t in options)
    return (ta, tb) if d <= gap else None


class Mesh:
    def __init__(self, parts):
        self.items = parts
        self.graph = defaultdict(list)
        self.ends = defaultdict(list)
        points = [{0., 1.} if a.start != a.end else {0.} for a in parts]
        for i, part in enumerate(parts):
            if part.name:
                self.ends[part.name].append((i, 0.))
        for (i, a), (j, b) in combinations(enumerate(parts), 2):
            contact = junction(a, b)
            if contact is None:
                continue
            u, t = contact
            if a.start == a.end:
                u = 0.
            if b.start == b.end:
                t = 0.
            points[i].add(u)
            points[j].add(t)
            self.graph[i, u].append(((j, t), b.via_cost(), 0.))
            self.graph[j, t].append(((i, u), a.via_cost(), 0.))
        for i, a in enumerate(parts):
            taps = sorted(points[i])
            for u, t in zip(taps, taps[1:]):
                length = (t-u)*math.dist(a.start, a.end)
                resistance = RHO*length/(a.thickness()*a.width)
                self.graph[i, u].append(((i, t), resistance, length))
                self.graph[i, t].append(((i, u), resistance, length))

    @lru_cache(maxsize=32)
    def shortest(self, origin):
        best = {}
        queue = [(0., s, 0., 0, math.inf) for s in self.ends[origin]]
        while queue:
            r, v, length, vias, waist = heappop(queue)
            if v in best:
                continue
            best[v] = r, length, vias, waist
            for w, inc, dist in self.graph[v]:
                if w in best:
                    continue
                seg = self.items[w[0]]
                heappush(queue, (r+inc, w, length+dist, vias+int(bool(seg.drill) and v[0] != w[0]),
                                 min(waist, seg.width) if dist > 1e-6 else waist))
        return best

    def path(self, start, end):
        best = self.shortest(start)
        candidates = [best[s] for s in self.ends[end] if s in best]
        if not candidates:
            raise ValueError(('missing discrete copper path', start, end))
        r, length, vias, waist = min(candidates)
        return dict(start=start, end=end, milliohm=round(r, 3), track_mm=round(length, 3),
                    via_count=vias, min_trace_mm=None if math.isinf(waist) else round(waist, 4))

    def entry(self, terminal, taps):
        # Reaching the actual via costs one barrel. Leave the sheet itself
        # out of this measurement rather than assigning it a guessed width.
        best = self.shortest(terminal)
        r, i = min((best[t][0], t[0]) for t in taps if t in best)
        return dict(milliohm=round(r, 3), xy_mm=self.items[i].start)


def plane_taps(zone, items):
    fill = zone.GetFilledPolysList(zone.GetLayer())
    largest = max(range(fill.OutlineCount()), key=lambda i: fill.Outline(i).Area())
    taps = []
    for i, conductor in enumerate(items):
        if conductor.layer != -1:
            continue
        p = k.VECTOR2I(*(round(x*MM) for x in conductor.start))
        if fill.Contains(p, largest):
            taps.append((i, 0.))
    if len(taps) < 2:
        raise ValueError(('local supply has fewer than two taps', zone.GetNetname()))
    return taps


def seam(rows):
    """Sum both boards' trace contributions, testing all four possible directions."""
    groups = defaultdict(list)
    for row in rows:
        net = row['net']
        if net.endswith(('_MP', '_APWR')):
            # A shunt is common to the TX diode and the RX switch (or diode).
            # Their contributions are directional, independent of input order.
            start, end = row['start'][0], row['end'][0]
            if (start, end) == ('D', 'R'):
                net += '_TX'
            elif start == 'R' and end == ('D' if net.endswith('_MP') else 'U'):
                net += '_RX'
            else:
                raise ValueError(('ambiguous direction at shunt', row))
        groups[net].append(row['milliohm'])
    result = []
    for src, dst in zip('NESW', 'SWNE'):
        def section(side, suffix):
            net = side+'_'+suffix
            data = groups[net]
            expected = {'M_SEND': 2, 'MAIN': 2, 'M_SRC': 3}.get(suffix, 1)
            if len(data) != expected:
                raise ValueError(('missing or duplicated copper paths', net, data, expected))
            return max(data)
        main = (section(src, 'M_SEND') + section(src, 'MP_TX') + section(src, 'MAIN')
                + section(dst, 'MAIN') + section(dst, 'MP_RX') + section(dst, 'M_SRC'))
        aux = (section(src, 'A_SEND') + section(src, 'APWR_TX') + section(src, 'AUX')
               + section(dst, 'AUX') + section(dst, 'APWR_RX'))
        if main > 180 or aux > 130:
            raise ValueError(('exceeds G1 positive trace allocation in power_tree.py', src, main, aux))
        result.append(dict(source=src, sink=dst, main_milliohm=round(main, 3), aux_milliohm=round(aux, 3)))
    return result


def routes(board_name):
    if board_name == 'g2':
        # A common layout carries either J8 or J7. Keep both checks.
        for row in routes('base'):
            if row[0] in ('ROOT20', 'LOCAL20', 'F_MAIN_3V3', 'F_MAIN_5V'):
                yield row
        for j, s in enumerate('NESW'):
            r, u, d = 353+47*j, 350+11*j, 307+5*j
            for pin in (8, 14):
                yield s+'_MP', f'U{u}.{pin}', f'R{r}.1'
            for pin in (6, 16):
                yield s+'_MP', f'R{r}.1', f'U{u+1}.{pin}'
            for pin in (19, 20):
                yield s+'_MAIN', f'R{r}.2', f'J{j+1}.{pin}'
            limiter = (367+47*j if j != 3 else 1208)
            yield 'PILOT5', 'U395.6', f'U{u+2}.1'
            yield s+'_A_SEND', f'U{u+2}.6', f'R{limiter}.1'
            yield s+'_A_LIMIT', f'R{limiter}.2', f'D{d}.2'
            yield s+'_APWR', f'D{d}.1', f'R{r+1}.1'
            yield s+'_AUX', f'R{r+1}.2', f'J{j+1}.22'
            yield s+'_APWR', f'R{r+1}.1', f'D{d+2}.2'
            yield 'BOOT_RAW', f'D{d+2}.1', 'U308.1'
        return
    if board_name == 'core':
        for p in ('A4','B4','A9','B9'):
            yield 'PD_VBUS','J2.'+p,'U10.6'
        for ref in ('8','14'):
            yield 'FUSED20','U10.'+ref,'R140.1'
        for ref in ('1','2'):
            yield 'ROOT20','R140.4','J8.'+ref
        yield 'SYS5','J8.5','U3.1'
        yield 'SYS5','J8.5','U1.36'
        yield 'NIC_5V','U3.6','U2.21'
        yield 'NIC_5V','U3.6','U2.27'
        for pin in (3, 8, 14, 19, 34, 37):
            yield 'NIC_1V0','L2.2',f'U2.{pin}'
        for pin in (3, 12, 17, 22, 43, 52, 57, 66):
            yield 'HUB_1V2','L1.2',f'U1.{pin}'
    if board_name != 'base':
        return
    for n, a, b in [('ROOT20','J8.1','Q301.1'), ('ROOT20','J8.2','Q301.3'),
                    ('LOCAL20','U302.15','U303.2'), ('LOCAL20','U302.16','U303.2'),
                    ('F_MAIN_3V3','U501.6','J7.6'), ('F_MAIN_5V','U502.6','J7.7'),
                    ('F_MAIN_5V','U502.6','J7.8'), ('AON_IN','U322.6','U306.4')]:
        yield n, a, b
    for j, s in enumerate('NESW'):
        r = 349+j*32
        d = 305+j*7
        u = 333+j*5
        for pad in (0, 1):
            yield s+'_M_SEND',f'U332.{(27,25,17,15)[j]+pad}',f'D{d+1}.2'
        yield s+'_MP',f'D{d+1}.1',f'R{r}.1'
        for pin in (16, 17):
            yield s+'_MAIN',f'R{r}.2',f'J{j+1}.{pin}'
        yield s+'_MP',f'R{r}.1',f'D{d}.2'
        for pad in (1, 2, 3):
            yield s+'_M_SRC',f'D{d}.1',f'Q{303+2*j}.{pad}'
        yield s+'_A_SEND',f'U{u}.6',f'D{d+3}.2'
        yield s+'_APWR',f'D{d+3}.1',f'R{r+1}.1'
        yield s+'_AUX',f'R{r+1}.2',f'J{j+1}.19'
        yield s+'_APWR',f'R{r+1}.1',f'U{u+1}.5'
        yield 'AON_IN',f'U{u+1}.6','U306.4'
    for n, a, ref, pins in [
        ('SW1V1','L80.2',50,(6,14,20,27,37,58,69,95,108,114,122)),
        ('SW3V3','L303.2',50,(11,17,21,33,41,42,59,65,66,67,82,90,102,116,128)),
        ('AON3V3','L302.2',1,(6,11,28,50,75,100)),
        ('AON3V3','L302.2',800,(1,)), ('AON3V3','L302.2',802,(1,)),
        ('FP1V2','U800.5',850,(27,40,92,111)),
        ('FP3V3','U802.6',850,(6,30,46,57,72,89,100,123,131))]:
        for pin in pins:
            yield n, a, f'U{ref}.{pin}'


def g2_access():
    """Endpoints that need a direct connection to a saved G2 plane."""
    yield 'BUS20', 'Q301', (5, 6, 7, 8)
    yield 'BUS20', 'U302', (1, 2)
    yield 'BUS20', 'U344', (6, 16)
    yield 'EXPORT20', 'U344', (8, 14)
    for i in range(4):
        yield 'EXPORT20', f'U{350+11*i}', (6, 16)
        yield 'BUS20', f'U{351+11*i}', (8, 14)
    yield 'SYS5', 'L301', (2,)
    yield 'SYS5', 'J8', (5, 6)
    for ref, pin in (('U306',4), ('U307',4), ('U395',1), ('U502',1)):
        yield 'SYS5', ref, (pin,)
    yield 'AON3V3', 'L302', (2,)
    yield 'AON3V3', 'U1', (6,11,28,50,75,100)
    yield 'AON3V3', 'U850', (7,16,30,36,37,51,66,72,79,88,102,108,123,129,135,144)
    yield 'SW3V3','L303',(2,)
    yield 'SW3V3','U501',(1,)
    yield 'SW3V3','U50',(11,17,21,33,41,42,59,65,66,67,82,90,102,116,128)
    yield 'SW1V1','L80',(2,)
    yield 'SW1V1','U50',(6,14,20,27,37,58,69,95,108,114,122)


def g2_seam(rows, access):
    """Trace the actual complementary edges, from one BUS20 region to the next.

    Exercise both contacts and the duplicate eFuse pins. Use the larger of
    the alternatives in each section, without counting them in series.
    """
    links = {(row['net'], row['start'], row['end']): row['milliohm'] for row in rows}
    taps = {(v['net'], v['terminal']): v['milliohm'] for v in access}
    if len(links) != len(rows) or len(taps) != len(access):
        raise ValueError('duplicate DC path or tap')

    def entry(net, ref, pins):
        return max(taps[net, f'U{ref}.{i}'] for i in pins)

    def side(index):
        s = 'NESW'[index]
        u, r, d = 350+11*index, 353+47*index, 307+5*index
        lim = 367+47*index if index < 3 else 1208
        contact = max(links[s+'_MAIN', f'R{r}.2', f'J{index+1}.{i}'] for i in (19, 20))
        main_tx = (entry('EXPORT20', u, (6, 16)) + contact +
                   max(links[s+'_MP', f'U{u}.{i}', f'R{r}.1'] for i in (8, 14)))
        main_rx = (entry('BUS20', u+1, (8, 14)) + contact +
                   max(links[s+'_MP', f'R{r}.1', f'U{u+1}.{i}'] for i in (6, 16)))
        aux = links[s+'_AUX', f'R{r+1}.2', f'J{index+1}.22']
        pilot_tx = (taps['SYS5', 'U395.1'] + links['PILOT5', 'U395.6', f'U{u+2}.1'] +
                    links[s+'_A_SEND', f'U{u+2}.6', f'R{lim}.1'] +
                    links[s+'_A_LIMIT', f'R{lim}.2', f'D{d}.2'] +
                    links[s+'_APWR', f'D{d}.1', f'R{r+1}.1'] + aux)
        pilot_rx = (aux + links[s+'_APWR', f'R{r+1}.1', f'D{d+2}.2'] +
                    links['BOOT_RAW', f'D{d+2}.1', 'U308.1'])
        return main_tx, main_rx, pilot_tx, pilot_rx

    ext = entry('BUS20', 344, (6, 16)) + entry('EXPORT20', 344, (8, 14))
    edges = [side(i) for i in range(4)]
    result = []
    for i, src in enumerate('NESW'):
        tx, _, pilot_tx, _ = edges[i]
        _, rx, _, pilot_rx = edges[(i+2) % 4]
        result.append(dict(source=src, sink='SWNE'[i], ext_access_milliohm=round(ext, 3),
                           main_tx_milliohm=round(tx, 3), main_rx_milliohm=round(rx, 3),
                           main_milliohm=round(ext+tx+rx, 3), pilot_tx_milliohm=round(pilot_tx, 3),
                           pilot_rx_milliohm=round(pilot_rx, 3), pilot_milliohm=round(pilot_tx+pilot_rx, 3)))
    return result


def screen(name, board):
    paths = list(routes(name))
    conductors = {n: [] for n, a, b in paths}
    entries = list(g2_access()) if name == 'g2' else []
    for n, _, _ in entries:
        conductors[n] = []
    for f in board.GetFootprints():
        for p in f.Pads():
            n = p.GetNetname()
            if n not in conductors or not p.GetNumber():
                continue
            layer = k.F_Cu if p.IsOnLayer(k.F_Cu) else k.B_Cu
            c = coords(p.GetPosition())
            conductors[n].append(Conductor(-1 if p.GetDrillSize().x else layer, c, c, 0.,
                                pad=p.GetEffectivePolygon(layer), name=f.GetReference()+'.'+p.GetNumber()))
    for track in board.GetTracks():
        n = track.GetNetname()
        if n not in conductors:
            continue
        via = track.GetClass() == 'PCB_VIA'
        start, end = coords(track.GetStart()), coords(track.GetEnd())
        width = track.GetWidth(k.F_Cu) if via else track.GetWidth()
        drill = track.GetDrillValue()/MM if via else 0.
        conductors[n].append(Conductor(-1 if via else track.GetLayer(), start, end, width/MM, drill))
    zones = defaultdict(list)
    for z in board.Zones():
        if not z.GetIsRuleArea():
            zones[z.GetNetname()].append(z)
    answer, access = [], []
    for net, items in conductors.items():
        mesh = Mesh(items)
        taps = [v for zone in zones[net] for v in plane_taps(zone, items)]
        for n, ref, pins in entries:
            if net != n:
                continue
            for pin in pins:
                terminal = f'{ref}.{pin}'
                access.append(dict(net=n, terminal=terminal, **mesh.entry(terminal, taps)))
        for n, a, b in paths:
            if n != net:
                continue
            row = dict(net=net, **mesh.path(a, b))
            if taps:
                row['access_from_start'] = mesh.entry(a, taps)
                row['access_from_end'] = mesh.entry(b, taps)
            answer.append(row)
        mesh.shortest.cache_clear()
    result = dict(assumptions=dict(temperature_c=20, rho_ohm_mm2_per_m=RHO, board_mm=HEIGHT, plating_mm=BARREL,
                                 outside_mm=SURFACE, inside_mm=INNER),
                scope='Shortest single path from pad to pad along track centrelines. Full barrel per via. '
                      'Access is a separate endpoint-to-via metric on the largest actual filled island. '
                      'No spreading in planes, parallel branches, pad/contact resistance, devices, return '
                      'or thermal effects. Neither result is a bound or qualification. '
                      'Seam values include traces to the receiving switch only, not AON_IN.',
                paths=answer, seam_copper=seam(answer) if name == 'base' else [])
    if name == 'g2':
        result['plane_access'] = access
        result['seam_copper'] = g2_seam(answer, access)
        result['scope'] = ('Single centreline paths and full via barrels. Plane access stops at the first '
                           'reachable tap in a large filled region. The seam uses the larger pin alternative '
                           'per section and covers BUS20 to BUS20 and local SYS5 to remote U308. '
                           'Sheet, contact, return, device, '
                           'temperature and parallel-path effects are excluded. For layout review only.')
    return result

