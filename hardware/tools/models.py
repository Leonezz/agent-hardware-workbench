#!/usr/bin/env python3
"""Rebuild editable G1 component envelopes for KiCad (millimetres, no offsets).

From the repository root, after the local .pretty library has been generated:
    uv run --python 3.12 --with cadquery==2.6.1 hardware/tools/models.py

These are assembly studies, not vendor-certified models or a source of land
patterns. Package leads, finish, legends and the insides of connectors are
representative. Body heights follow the G1 placement ledger. The E28 assemblies
include the removable side pod with its springs at nominal mating compression.
The common PCB takes F24 OR JR28. Fit only the matching pair for a given SKU.
"""
import argparse
import csv
import os
from dataclasses import dataclass
from functools import cache
from pathlib import Path
import re
import sys

HARDWARE = Path(__file__).resolve().parents[1]
LIB = HARDWARE / "G1.pretty"
sys.dont_write_bytecode = True
sys.path.insert(0, str(HARDWARE))
from design.common import LOCAL_MODELS
sys.path.insert(0, str(HARDWARE.parent / "mechanical"))
import geometry as g
from geometry import box, cz, cq, joined, remove
from build import color  # the same finishes as the complete mechanical stack

STOCK = {v: k for k, v in LOCAL_MODELS.items()}
KICAD = Path(os.getenv("KL", "/Applications/KiCad/KiCad.app/Contents/SharedSupport"))


@dataclass(frozen=True)
class Pad:
    pin: str
    kind: str
    x: float
    y: float
    w: float
    d: float


@cache
def pads(name):
    """Numbered lands only, in local STEP coordinates. Ignore stencil windows."""
    if name in STOCK:
        package_lib, land = STOCK[name].split(":")
        source = KICAD / "footprints" / (package_lib + ".pretty") / (land + ".kicad_mod")
    else:
        source = LIB / (name + ".kicad_mod")
    src = source.read_text()
    pattern = (r'\(pad\s+"([^"]+)"\s+(\w+)\s+\w+\s*'
               r'\(at\s+([^)]+)\)\s*\(size\s+([^)]+)\)')
    result = []
    for pin, kind, at, size in re.findall(pattern, src):
        x, y = map(float, at.split()[:2])
        w, d = map(float, size.split())
        result.append(Pad(pin, kind, x, -y, w, d))
    if len(result) != len(re.findall(r'\(pad\s+"[^"]+"', src)):
        raise ValueError(f"{name}: unrecognized pad syntax")
    return result


def local(shape, anchor, seat, back=False):
    """Undo the PCB placement. KiCad supplies the final rotation/side flip.

    Mechanical Y grows towards the user. A top part uses (+X,-Y,+Z).
    A bottom part additionally needs the inverse half-turn about X, hence
    (+X,+Y,-Z). This also puts the polarizing rib on the right side.
    """
    x, y = anchor
    return shape.translate((-x, -y, -seat)).mirror("XY" if back else "XZ")


def posts(name, family, board):
    thru = g.P["through"]
    side = thru[family][2]
    length = board["thickness"] + thru["tail"]
    return ("tails", joined(box(p.x, p.y, -length, side, side, length)
                            for p in pads(name)), "gold")


def check_centers(name, expected):
    points = [(p.x, p.y) for p in pads(name)]
    for actual, target in zip(points, expected, strict=True):
        if max(abs(a - b) for a, b in zip(actual, target)) > 1e-5:
            raise ValueError(f"{name}: footprint {actual} vs mechanical {target}")


def edge(face):
    name = "E28_" + face
    anchor = g.E[face]["pad1"]
    centers = []
    for pin, tangent, z in g.interface_points(face):
        row = "pad1" if pin <= g.E["columns"] else "pad15"
        cx, cy = g.E[face][row]
        tangent += g.MID
        x, y = (tangent, cy) if face in "NS" else (cx, tangent)
        centers.append((x - anchor[0], anchor[1] - y))
    check_centers(name, centers)
    for p in g.edge_parts(face, free=False):
        yield p.tag, local(p.geom, anchor, g.B1), p.material
    yield posts(name, "E28", g.BASE)


def slot(family, back):
    name = family + ("_B" if back else "")
    cfg = g.J[family]
    anchor = cfg["center"]
    shell = g.slot(cfg["variant"])[int(back)]
    body = local(shell.geom, anchor, g.U0 if back else g.B1, back)
    height = body.BoundingBox().zmax
    # The library pre-mirrors the _B pad array. In the assembled product
    # both rows of the two halves coincide in global XY, including pin 1.
    check_centers(name, ((x - anchor[0], (y - anchor[1]) * (1 if back else -1))
                         for tag, x, y in g.footprints(cfg["variant"], "upper")
                         if tag == family))
    # Show recessed contacts on the split face. Keep the common mating plane
    # at B1 + 7 mm, without inventing a pin length across the opposing half.
    sockets, contacts = [], []
    for p in pads(name):
        sockets.append(box(p.x, p.y, height - .68, 1.14, 1.14, .8, .08))
        if back:
            contacts.append(box(p.x, p.y, height - .68, .60, .60, .68, .08, upper=.05))
        else:
            for sign in (-1, 1):
                contacts.append(box(p.x, p.y + sign * .48, height - .68, .82, .18, .56))
    p1 = pads(name)[0]
    mark = cz(p1.x - 1.52, p1.y, height - .04, .71, .04)
    yield shell.tag, remove(body, sockets + [mark]), shell.material
    yield "pin_1", mark, "ceramic"
    yield "contacts", joined(contacts), "gold"
    yield posts(name, family, g.UPPER if back else g.BASE)


def header():
    name = "Socket_1x10"
    anchor = g.I["header"]["center"]
    check_centers(name, ((x - anchor[0], anchor[1] - y)
                         for tag, x, y in g.footprints("IO", "upper") if tag == "J10"))
    for p in g.io_parts():
        if p.tag.startswith("io_jump_"):
            yield p.tag, local(p.geom, anchor, g.U1), p.material
    yield posts(name, "J10", g.UPPER)


def controls(components, usb):
    # The STOP panel cap and retainer are fixed to the cover, not to the PCB.
    prefix = "usb_host_" if usb else "core_stop_"
    anchor = g.C["usb"]["host"] if usb else g.C["stop"]["center"]
    for p in components:
        if p.assembly != "upper" or not p.tag.startswith(prefix):
            continue
        shape = local(p.geom, anchor, g.U1)
        if p.tag == "usb_host_base":
            lands = pads(g.C["usb"]["part"])
            tails = [box(p.x, p.y, 0, p.w * .76, p.d * .84, .09)
                     for p in lands if p.kind == "smd"]
            if len(tails) != 24:
                raise ValueError("USB-C signal pad count")
            shape = remove(shape, tails)
            yield "smd_tails", joined(tails), "steel"
        yield p.tag, shape, p.material


# Compact, deterministic stroked legends. No system font or vendor logos.
# Each pair is an XY vertex on a 4 x 6 grid. Inner paths form counters.
GLYPHS = {
    "H": "00 10 13 33 30 40 46 36 34 14 16 06",
    "2": "00 40 41 11 13 43 46 06 05 35 34 04",
    "4": "06 16 13 33 36 46 40 30 32 02",
    "-": "03 43 44 04",
    "R": "00 10 12 22 30 40 32 43 46 06 / 13 15 35 33",
    "C": "00 40 41 11 15 35 34 44 46 06",
    "6": "00 40 44 14 15 45 46 06 / 11 13 33 31",
    "3": "00 40 46 06 05 35 34 14 13 33 31 01",
    "X": "00 10 22 30 40 23 46 36 24 16 06 13",
    "0": "00 40 46 06 / 11 15 35 31",
}


def legend(text, height, z, thickness):
    k = height / 6
    letters = []
    for i, glyph in enumerate(text):
        x0 = (i - (len(text) - 1) / 2) * 5.4 - 2
        wp = cq.Workplane("XY", origin=(0, 0, z))
        for loop in GLYPHS[glyph].split(" / "):
            pts = [((x0 + int(x)) * k, (int(y) - 3) * k) for x, y in loop.split()]
            wp = wp.polyline(pts).close()
        letters.append(wp.extrude(thickness).val())
    return joined(letters)


def resistor(shunt):
    w, d, h, cap = (3.20, 1.65, .80, .58) if shunt else (1.0, .50, .50, .19)
    step = .02 if shunt else .01
    yield "terminations", joined(box(s * (w - cap) / 2, 0, 0, cap, d, h,
                                     2 * step, upper=step, lower=step)
                                 for s in (-1, 1)), "solder"
    yield "substrate", box(0, 0, step, w - 2 * cap, d - step, h * .7 - step), "ceramic"
    yield "film", box(0, 0, h * .7, w - 2 * cap, d - step, h * .3 - step), "carbon"
    if shunt:
        yield "mark", legend("R020", .46, h - step, step), "silver"


def qfn_leads(name, w, d, foot):
    # Clip the copper pattern to the package. Joining split shapes per pad
    # preserves the L-shaped corners and both full-width RPW current rails.
    lands = {}
    for p in pads(name):
        width = p.w if p.w > .4 else p.w * .88
        depth = p.d if p.d > .4 else p.d * .88
        x0, x1 = max(p.x - width / 2, -w / 2), min(p.x + width / 2, w / 2)
        y0, y1 = max(p.y - depth / 2, -d / 2), min(p.y + depth / 2, d / 2)
        pad = box((x0 + x1) / 2, (y0 + y1) / 2, 0, x1 - x0, y1 - y0, foot)
        if p.pin in lands:
            pad = lands[p.pin].fuse(pad).clean()
        lands[p.pin] = pad
    return joined(lands.values())


def gull_wing(p, magnet, dda=False):
    # Form a bent strip in radial section, then place it at the actual lead.
    if magnet:
        root, shoulder, bend, tip, height, t, width = 6.075, 6.47, 6.92, 7.88, 1.28, .24, .47
    elif dda:
        root, shoulder, bend, tip, height, t, width = 1.95, 2.22, 2.55, 3.05, .76, .16, .41
    else:
        root, shoulder, bend, tip, height, t, width = 2.20, 2.42, 2.69, 3.22, .62, .14, .27
    section = [(root, height), (shoulder, height), (bend, 0), (tip, 0),
               (tip, t), (bend + .085, t), (shoulder + .085, height + t), (root, height + t)]
    strip = cq.Workplane("XZ", origin=(0, width / 2, 0)).polyline(section).close().extrude(width).val()
    angle = (90 if p.y > 0 else -90) if magnet else (0 if p.x > 0 else 180)
    return strip.rotate((0, 0, 0), (0, 0, 1), angle).translate((p.x, 0, 0) if magnet else (0, p.y, 0))


# F.Fab body, assembly height, lead form, optional nominal identification.
PACKAGES = {
    "UQFN10_RSE": (1.5, 2.0, .60, "qfn", ""),
    "DDA_8_EP": (3.9, 4.9, 1.70, "dda", ""),
    "CH634X_QFN68_EP5.6": (8.0, 8.0, .90, "qfn", "CH634X"),
    "LS2406ERQ23": (2.5, 3.2, .80, "qfn", ""),
    "TI_RPW0010A": (2.0, 2.0, 1.0, "qfn", ""),
    "TI_PWP0016A": (4.4, 5.0, 1.2, "pwp", ""),
    "TI_PWP0028V": (4.4, 9.7, 1.2, "pwp", ""),
    "H2424-R": (18.1, 12.15, 6.2, "magnet", "H2424-R"),
}


def package(name):
    w, d, h, form, label = PACKAGES[name]
    magnet = form == "magnet"
    foot = {"qfn": .11, "pwp": .17, "magnet": .32, "dda": .15}[form]
    if form == "qfn":
        yield "lead_frame", qfn_leads(name, w, d, foot), "solder"
    else:
        legs = []
        for p in pads(name):
            if p.x == p.y == 0:
                yield "thermal_pad", box(0, 0, 0, p.w, p.d, foot), "solder"
            else:
                legs.append(gull_wing(p, magnet, form == "dda"))
        yield "lead_frame", joined(legs), "steel"
    ink = .02
    radius = min(w, d) * .036
    pin = next(p for p in pads(name) if p.pin == "1")
    dx = (w / 2 - 2.7 * radius) * (1 if pin.x > 0 else -1)
    dy = (d / 2 - 2.7 * radius) * (1 if pin.y > 0 else -1)
    yield "body", box(0, 0, foot, w, d, h - foot - ink, radius,
                      upper=radius * .68, lower=radius * .46), "connector" if magnet else "carbon"
    yield "pin_1", cz(dx, dy, h - ink, radius * 1.9, ink), "silver"
    if label:
        yield "mark", legend(label, 1.75 if magnet else .95, h - ink, ink), "nickel"


def oscillator():
    yield "contacts", qfn_leads("ASE_3225", 3.2, 2.5, .12), "gold"
    yield "base", box(0, 0, .12, 3.2, 2.5, .39, .14), "connector"
    yield "can", box(0, 0, .51, 3.12, 2.42, .67, .19, upper=.09), "steel"
    yield "pin_1", cz(-1.05, -.825, 1.18, .24, .02), "carbon"


def kelvin():
    # Two wide power feet and two smaller offset potential contacts.
    yield "contacts", qfn_leads("WSK2512_4T", 6.35, 3.18, .20), "solder"
    yield "substrate", box(0, 0, .20, 6.35, 3.18, .40, .09), "ceramic"
    yield "bridge", box(0, 0, .60, 6.35, 3.18, .29, .10, upper=.05), "carbon"


def models():
    for name in PACKAGES:
        yield name, package(name)
    yield "CRF1206_R020", resistor(True)
    yield "R_0402_NoSilk", resistor(False)
    yield "WSK2512_4T", kelvin()
    yield "ASE_3225", oscillator()
    components = g.core_parts()
    for kind in ("usb", "stop"):
        yield g.C[kind]["part"], controls(components, kind == "usb")
    for family in ("F24", "JR28"):
        for back in (False, True):
            yield family + ("_B" if back else ""), slot(family, back)
    for face in g.SIDES:
        yield "E28_" + face, edge(face)
    yield "Socket_1x10", header()


def stable_step(data):
    """Canonicalize OCCT 7.8's clock and unordered presentation records.

    Preserve the B-rep topology. Order style trees by their existing geometric
    context, visiting shared colours just once.
    """
    data = re.sub(r"('Open CASCADE Shape Model',\s*')[^']+'",
                  r"\g<1>2000-01-01T00:00:00'", data, count=1)
    # A coincident vertex in the stroked lettering may be emitted as 0 or
    # ~1e-17 mm depending on OCCT traversal. Normalize point noise only.
    data = re.sub(r"CARTESIAN_POINT\('',\([^)]+\)\)",
                  lambda pt: re.sub(r"(?<=[,(])-?\d+\.\d*E-(?:1[6-9]|[2-9]\d)(?=[,)])",
                                    "0.", pt[0]), data)
    root = "MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION"
    start = data.rindex("\n", 0, data.index(root)) + 1
    end = data.index("ENDSEC;", start)
    styles = {int(key): "".join(record.split()) for key, record in
              re.findall(r"^#(\d+) = ([^;]+);", data[start:end], re.M)}
    first, order = min(styles), {}

    def refs(index):
        return [int(s) for s in re.findall(r"#(\d+)", styles[index])]

    def visit(index):
        if index in styles and index not in order:
            order[index] = first + len(order)
            for child in refs(index):
                visit(child)

    roots = [i for i in styles if styles[i].startswith(root)]
    for index in sorted(roots, key=lambda i: refs(i)[-1]):
        visit(index)
    if order.keys() != styles.keys() or set(order.values()) != styles.keys():
        raise ValueError("Unexpected OCCT style table. Check the CadQuery version.")
    lines = []
    for index, new in order.items():
        record = re.sub(r"#(\d+)", lambda m: "#" + str(order.get(int(m[1]), m[1])), styles[index])
        line = f"#{new} = {record};"
        while len(line) > 76 and (comma := line.rfind(",", 0, 76)) >= 0:
            lines.append(line[:comma + 1])
            line = "  " + line[comma + 1:]
        lines.append(line)
    return data[:start] + "\n".join(lines) + "\n" + data[end:]


def build(destination):
    expected = ({path.stem for path in LIB.glob("*.kicad_mod")} - {"M25"}) | set(STOCK)
    heights = {}
    for path in sorted((HARDWARE / "output").glob("*/placement.csv")):
        with path.open() as fp:
            for row in csv.DictReader(fp):
                if row["footprint"].startswith("G1:"):
                    heights[row["footprint"][3:]] = float(row["height_mm"])
                elif row["footprint"] in LOCAL_MODELS:
                    heights[LOCAL_MODELS[row["footprint"]]] = float(row["height_mm"])
    destination.mkdir(parents=True, exist_ok=True)
    for name, parts in models():
        expected.remove(name)
        assembly = cq.Assembly(name="G1_" + name)
        high, count = 0., 0
        for key, shape, material in parts:
            if not shape.isValid() or not shape.Solids():
                raise ValueError(f"{name}/{key}: invalid solid")
            # E28's removable pod extends above and beyond the soldered adapter.
            if not name.startswith("E28_") or key.endswith("_adapter"):
                high = max(high, shape.BoundingBox().zmax)
            assembly.add(shape, name=key, color=color(material))
            count += len(shape.Solids())
        if name in heights and abs(heights[name] - high) > 1e-4:
            raise ValueError(f"{name}: STEP height {high} vs placement {heights[name]}")
        path = destination / (name + ".step")
        assembly.export(str(path), write_pcurves=False)
        path.write_text(stable_step(path.read_text()))
        print(f"{name:24} {count:3} solids  mounted {high:5.2f} mm", flush=True)
    if expected:
        raise ValueError(f"Missing G1 models: {sorted(expected)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=HARDWARE / "G1.3dshapes")
    build(parser.parse_args().out)
