#!/usr/bin/env python3
"""Screen G1 stack choices with a quasi-static 2-D odd-mode cross-section.

Run after check_channels.py, using Python 3, NumPy and SciPy (not pcbnew).
This is an intentionally small field model, not a fabrication prescription.
The 6-layer candidates are based on https://jlcpcb.com/impedance .
The 10-layer reference is an illustrative 2116 build, not a vendor quote.
See the engineering record for material sources and assumptions.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import asdict, dataclass
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import spsolve


ROOT = Path(__file__).resolve().parents[1] / 'output'
C = 299_792_458.0
EPS = 8.8541878128e-12
MM_PER_MIL = .0254
FINISH, FOIL, TAPER = (n*MM_PER_MIL for n in (1.6, .6, .7))
MASK, COAT, MASK_ER = 1.2*MM_PER_MIL, .6*MM_PER_MIL, 3.8


@dataclass(frozen=True)
class Build:
    name: str
    skin_mm: float             # Outer trace to adjacent GND, dielectric only.
    prepreg_er: float
    core_mm: float             # Inner trace to adjacent GND.
    core_er: float
    middle_mm: float           # Facing inner signals' dielectric gap.
    middle_er: float           # Approximate homogeneous dielectric in this gap.


STACKS = {
    'core': (
        Build('JLC06161H-3313', .0994, 4.10, .55, 4.41, .1088, 4.16),
        Build('JLC06161H-3313E', .0994, 4.10, .10, 4.36, 1.1208, 4.48),
        Build('JLC06161H-1080B', .0764, 3.91, .10, 4.36, 1.1208, 4.48),
        Build('JLC06161H-2116A', .1164, 4.16, .13, 4.17, .9328, 4.44),
    ),
    'base': (
        Build('10L 2116 reference', .1194, 4.29, .20, 4.42, .1194, 4.29),
        Build('10L 130 um core study', .0964, 4.31, .13, 4.03, .24, 4.29),
        Build('10L 100 um core study', .0964, 4.31, .10, 4.11, .28, 4.29),
    )
}


def mesh(stops, step):
    """Fine at every interface. Stretch toward the middle of wide intervals."""
    points = []
    stops = sorted(set(stops))
    for a, b in zip(stops, stops[1:]):
        widths = []
        size = step
        half = (b-a)/2
        while sum(widths)+size*1.5 < half:
            widths.append(size)
            size *= 1.13
        widths.append(half-sum(widths))
        offsets = np.cumsum([0., *widths[:-1]])
        points.extend(a+offsets)
        points.append((a+b)/2)
        points.extend(b-offsets[:0:-1])
    return np.array([*points, stops[-1]])


def capacitance(x, y, er, hot, ground):
    """Finite-volume energy per metre with 1 V on the positive conductor.

    Each rectangular cell adds a half-conductance to its four edges. This is
    also the piecewise-linear triangular FEM stiffness for orthogonal cells.
    Millimetres cancel in the ratios. Unconstrained outer boundaries are open
    to tangential fields (zero normal flux).
    """
    dx, dy = np.diff(x)[None, :], np.diff(y)[:, None]
    horiz, vert = er*dy/(2*dx), er*dx/(2*dy)
    gw = np.pad(horiz, ((1, 0), (0, 0))) + np.pad(horiz, ((0, 1), (0, 0)))
    gh = np.pad(vert, ((0, 0), (1, 0))) + np.pad(vert, ((0, 0), (0, 1)))
    node = np.arange(len(y)*len(x)).reshape(hot.shape)
    a = np.r_[node[:, :-1].ravel(), node[:-1, :].ravel()]
    b = np.r_[node[:, 1:].ravel(), node[1:, :].ravel()]
    g = np.r_[gw.ravel(), gh.ravel()]
    matrix = coo_matrix((np.r_[g, g, -g, -g], (np.r_[a, b, a, b], np.r_[a, b, b, a])),
                        shape=(node.size, node.size)).tocsr()
    free = np.flatnonzero(~(hot | ground).ravel())
    v = hot.ravel().astype(float)
    v[free] = spsolve(matrix[free][:, free], -(matrix @ v)[free])
    return EPS*float(np.sum(g*(v[a]-v[b])**2))


@lru_cache(maxsize=None)
def solve(build, outer, width, gap, step=.002, span=3.0):
    """Mirror at x=0. Solve for odd capacitance C and the same geometry in vacuum C0."""
    h = build.skin_mm if outer else build.core_mm
    t = FINISH if outer else FOIL
    # Equivalent rectangular width midway up an etched trace, pitch unchanged.
    w = width-TAPER/2
    lo = (gap+TAPER/2)/2
    hi = lo+w
    if w <= 0 or gap <= 0 or step <= 0 or span <= 0:
        raise ValueError('invalid trace, gap, mesh or domain')
    x = mesh([0, lo, hi, hi+span], step)
    if outer:
        y = mesh([0, h, h+MASK, h+t, h+t+COAT, h+t+span], step)
    else:
        # Leave the opposing signal layer empty. Its dielectric takes the
        # place of the absent copper. The next return plane is idealised.
        split = h+t+build.middle_mm+FOIL
        y = mesh([0, h, h+t, split, split+h], step)
    X, Y = x[None, :], y[:, None]
    hot = (X >= lo) & (X <= hi) & (Y >= h) & (Y <= h+t)
    ground = (Y == 0) | (X == 0)
    if not outer:
        ground[-1, :] = True
    xm, ym = (X[:, 1:]+X[:, :-1])/2, (Y[1:, :]+Y[:-1, :])/2
    if outer:
        coat = ((xm > lo) & (xm < hi) & (ym < h+t+COAT)) | (ym < h+MASK)
        er = np.where(ym < h, build.prepreg_er, np.where(coat, MASK_ER, 1.))
    else:
        er = np.where((ym < h) | (ym >= split), build.core_er, build.middle_er)
    c0 = capacitance(x, y, 1., hot, ground)
    c = capacitance(x, y, er, hot, ground)
    return 2/(C*math.sqrt(c*c0)), math.sqrt(c/c0)*1e9/C


def self_test():
    # Parallel plates, first in homogeneous dielectric, then with two slabs
    # in series. Both have an exact solution for these boundary conditions.
    x, y = mesh([0, 1.6], .025), mesh([0, .1, .3], .022)
    plate = np.zeros((len(y), len(x)), dtype=bool)
    plate[0] = True
    for er, exact in [(4., 4*1.6/.3), (np.where(y[:-1, None] < .1, 2., 5.), 1.6/(.1/2+.2/5))]:
        value = capacitance(x, y, er, plate, plate[::-1])/EPS
        if not math.isclose(value, exact, rel_tol=1e-9):
            raise ValueError(('plate fixture', value, exact))
    checks = []
    for stack, outer in [(STACKS['core'][1], True), (STACKS['base'][0], False)]:
        z, _ = solve(stack, outer, .14, .21)
        refined = solve(stack, outer, .14, .21, .001)[0]
        farther = solve(stack, outer, .14, .21, .002, 6.)[0]
        if not (solve(stack, outer, .17, .21)[0] < z < solve(stack, outer, .14, .32)[0]
                and abs(refined-z) < 1 and abs(farther-z) < .25):
            raise ValueError(('geometry sensitivity', z, refined, farther))
        checks.append(dict(build=stack.name, outer=outer, ohm=round(z, 3),
                           half_step_ohm=round(refined, 3), double_domain_ohm=round(farther, 3)))
    return checks


def groups(board):
    sections = defaultdict(lambda: defaultdict(float))
    totals = defaultdict(float)
    for pair in board['pairs']:
        for legs in pair['coverage'].values():
            for layer, desc in legs.items():
                copper = 'surface' if layer in ('F.Cu', 'B.Cu') else 'inner'
                group = pair['family'], copper, desc['width_mm']
                totals[group] += desc['mm']
                for s in desc['parallel_sections']:
                    if s['width_mm'] != desc['width_mm']:
                        raise ValueError(('section width changed', group, s))
                    sections[group][s['gap_mm']] += s['length_mm']
    for group, total in sorted(totals.items()):
        runs = sections[group]
        if not runs:
            yield group, total, 0., []
            continue
        sampled = sum(runs.values())
        gaps = []
        for f in (.10, .50, .90):
            remaining = f*sampled
            for gap, length in sorted(runs.items()):
                remaining -= length
                if remaining <= 1e-8:
                    gaps.append(gap)
                    break
        yield group, total, sampled, gaps


def report(source, checks, board_root=None):
    channels = json.loads(source.read_text())
    board_root = board_root if board_root is not None else source.parent
    out = dict(scope='Quasi-static odd mode of isolated, uniform, parallel trace sections only. '
                     'No sign-off. Does not model nearby copper, split planes, pair-to-pair coupling, '
                     'dispersion, loss, corners, launches, package, connector or via transitions.',
               geometry='Measured straight parallel bins on both legs of channels.json, 10/50/90% by '
                        'trace length. The spacing quantiles are not statistical tolerances. '
                        'Surface traces use mean etched width, flat mask with extra coat over the trace, '
                        'no sidewall fillet. Inner traces assume two ideal reference planes with the '
                        'other signal layer empty. Trial builds require fabricator confirmation.',
               cross_section_mm=dict(external_copper=FINISH, inner_copper=FOIL,
                                     top_width_reduction=TAPER, mask=MASK, coat=COAT,
                                     mask_er=MASK_ER, finest_nominal_step=.002),
               checks=checks, boards={})
    for name, designs in STACKS.items():
        board = channels['boards'][name]
        actual = board_root/name/f'{name}.kicad_pcb'
        if not actual.is_file():
            raise ValueError(f'{actual} is missing. Set --board-root to the directory containing the board folders.')
        if hashlib.sha256(actual.read_bytes()).hexdigest() != board['pcb_sha256']:
            raise ValueError(('stale copper coverage', actual))
        rows = []
        for (family, layer, w), total, mm, gaps in groups(board):
            row = dict(family=family, section=layer, width_mm=w, planar_mm=round(total, 3),
                       sampled_mm=round(mm, 3), gap_p10_50_90_mm=gaps, models=[])
            for build in designs:
                values = [solve(build, layer == 'surface', w, g) for g in gaps]
                row['models'].append(dict(build=build.name,
                                          zdiff_ohm=[round(z, 2) for z, _ in values],
                                          ps_per_mm=[round(d, 3) for _, d in values]))
            rows.append(row)
        out['boards'][name] = dict(pcb_sha256=board['pcb_sha256'],
                                   builds=[asdict(d) for d in designs], groups=rows)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--source', type=Path, default=ROOT/'channels.json')
    ap.add_argument('--board-root', type=Path,
                    help='directory containing core/ and base/ (default: directory of --source)')
    ap.add_argument('--report', type=Path)
    ap.add_argument('--self-test', action='store_true')
    args = ap.parse_args()
    checks = self_test()
    print('Parallel plates, dielectric interface, geometry, mesh and boundary checks passed')
    if args.self_test:
        return
    result = report(args.source, checks, args.board_root)
    for name, board in result['boards'].items():
        for r in board['groups']:
            print(name, r['family'], r['section'], r['width_mm'], r['gap_p10_50_90_mm'],
                  [model['zdiff_ohm'] for model in r['models']])
    if args.report:
        if args.report.suffix != '.json' or args.report.resolve() == args.source.resolve():
            ap.error('choose a separate .json report file')
        args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)+'\n')


if __name__ == '__main__':
    main()

