#!/usr/bin/env python3
"""Render the actual KiCad layout and SKU flags. No board in output is rewritten.

Run with KiCad's Python. KCLI selects kicad-cli, KL the KiCad shared resources.
The default covers the three G1 boards. Use --board g2 or --board g2s for E32.
"""
import argparse
from pathlib import Path
import subprocess
import tempfile

import pcbnew as k
from check_kicad import CLI, HW, NAMES, csv_records, model_path, require


def render(folder, name, sku, width):
    live = folder / (name + '.kicad_pcb')
    board = k.LoadBoard(str(live))
    fits = {row['ref']: bool(int(row['fit_' + sku])) for row in csv_records(folder, 'bom')}
    excluded = set()
    for part in board.GetFootprints():
        ref = part.GetReference()
        if not fits[ref]:
            part.Models().clear()
            excluded.add(ref)
            continue
        # SWIG's iterator yields values. Index into the original C++ vector
        # to change the filename on the copy that is actually saved.
        for index in range(len(part.Models())):
            model = part.Models()[index]
            path = model_path(model.m_Filename, folder).resolve()
            require(path.is_file(), ('missing 3D model', ref, path))
            # Use a copy in a temporary folder, keeping the live project relocatable.
            model.m_Filename = str(path)
    extra = ('J7' if sku == 'core' else 'J8')
    require(excluded == ({extra} if name == 'base' else set()), (name, 'SKU mismatch', excluded))
    prefix = name + '-' + sku if name == 'base' else name
    with tempfile.TemporaryDirectory(prefix='g1-3d-') as tmp:
        copy = Path(tmp) / live.name
        require(k.SaveBoard(str(copy.resolve()), board, True), ('board export', live))
        require('${KIPRJMOD}/' not in copy.read_text(), 'unresolved local model path in render copy')
        views = [('top', 'top', .86 if name == 'base' else .93, None)]
        if name != 'base' or sku == 'core':
            views.append(('bottom', 'bottom', .86 if name == 'base' else .93, None))
        if name == 'base' and sku == 'core':
            views.append(('assembly', 'top', .68, '-31,0,27'))
        for label, side, zoom, rotation in views:
            out = folder / (prefix + '-' + label + '.png')
            quality = 'basic' if width < 1000 else 'high'
            command = [CLI, 'pcb', 'render', '--quality', quality, '--background', 'transparent',
                       '--width', str(width), '--height', str(width), '--side', side, '--zoom', str(zoom),
                       '--light-top', '.62', '--light-camera', '.24', '--light-side', '.45',
                       '-o', str(out)]
            if rotation:
                command += ['--rotate', rotation]
            proc = subprocess.run(command + [str(copy)], capture_output=True, text=True)
            require(proc.returncode == 0 and out.exists() and out.stat().st_size > 4096,
                    (name, proc.returncode, proc.stdout[-1200:], proc.stderr[-1200:]))
            print(out, flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--board', action='append', choices=(*NAMES, 'g2', 'g2s'), dest='boards')
    ap.add_argument('--width', default=2200, type=int)
    ap.add_argument('--output', type=Path, default=HW / 'output')
    args = ap.parse_args()
    for directory in args.boards or NAMES:
        name = 'base' if directory in ('g2', 'g2s') else directory
        for sku in ('core', 'io') if name == 'base' else (name,):
            render((args.output / directory).resolve(), name, sku, args.width)


if __name__ == '__main__':
    main()
