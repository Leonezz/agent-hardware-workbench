#!/usr/bin/env python3
"""Check g1ctl's 38-pin DevKitC V4 placements against the actual G1 insert.
The host's profile supplies pin positions and light masks. The independent
reference below uses the dimensions and pin order in Espressif's drawing:
https://dl.espressif.com/dl/schematics/esp32_devkitc_v4_dimensions.pdf
This study establishes nominal geometry only. It cannot verify a user's board.
"""
from pathlib import Path
from collections import defaultdict
import argparse
import hashlib
import json
import math
import subprocess

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PROFILE = HERE/"output"/"devkit-fit.json"
WIDTH, LENGTH, OVERHANG, PITCH, SPAN = 27.94, 48.26, 6.04, 2.54, 25.40
# Z dimensions are fixture assumptions, not part of the vendor's top view.
PIN, DEPTH, SHOULDER, COLLAR, PCB = .64, 4.50, 1.50, 2.50, 1.60


def check(ok, detail):
    if not ok:
        raise ValueError(detail)


def digests():
    return {name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in (
        "mechanical/devkit.py","mechanical/geometry.py","mechanical/interface.json",
        "desktop/domain/src/placement.rs","desktop/cli/src/offline.rs")}


def layout(command, *args):
    raw = subprocess.check_output([str(command), "layout", *args], timeout=10)
    result = json.loads(raw)
    check(result["model"] == "ESP32-DevKitC V4" and result["preview_only"], "unexpected profile")
    return result


def screen(board, holes, leds, bounds):
    first, last = board["first"], board["last"]
    front, back = board["rows"][1], board["rows"][0]
    sign = 1 if board["usb"] == "right" else -1
    cx = (holes[f"{back}{first}"][0]+holes[f"{front}{last}"][0])/2
    cy = (holes[f"{back}{first}"][1]+holes[f"{front}{last}"][1])/2
    check(board["pitch_mm"] == PITCH and board["header_spacing_mm"] == SPAN and last-first == 18,
          "header pitch or span")
    fit = board["mechanical"]
    check(fit["pcb_mm"] == [LENGTH, WIDTH] and fit["antenna_overhang_mm"] == OVERHANG,
          "drawing dimensions")
    pins = {p["pin"]:p for p in board["pins"]}
    check(len(board["pins"]) == len(pins) == 38, "expected two rows of 19")
    used, exposed, bits = set(), set(), set()
    # J2 is on the left of the original drawing with USB down.
    # Rigid 90° rotation to USB right puts J2 at the front (+Y).
    for header, offset in (("J2",SPAN/2),("J3",-SPAN/2)):
        for n in range(1,20):
            p = pins[f"{header}.{n}"]
            hole, free, bit = p["hole"], p["free_hole"], p["led_bit"]
            x, y = holes[hole]
            expected = cx + sign*(n-10)*PITCH, cy + sign*offset
            check(math.dist((x,y),expected)<1e-6, (p,expected))
            check(0 <= bit < len(leds), p)
            lx, ly, _ = leds[bit]
            check(abs(lx-x)<1e-6 and (ly-y)*(y-cy)>0 and abs(ly-cy)>WIDTH/2, ("light",p))
            used.add(hole)
            bits.add(bit)
            neighbors = [key for key,(u,v) in holes.items() if abs(x-u)<1e-6 and
                         (v-y)*(y-cy)>0 and abs(v-y)<PITCH+.001]
            check(neighbors == ([] if not free else [free]), ("exposed hole",p))
            if free:
                exposed.add(free)
                edge = abs(holes[free][1]-cy) - WIDTH/2
                check(abs(fit["free_hole_center_to_pcb_edge_mm"]-edge)<1e-6, ("edge gap",p))
                for gauge in fit["nominal_gaps"]:
                    gap_um = (edge - gauge["housing_width_mm"]/2)*1000
                    check(math.floor(gap_um+1e-6)==gauge["gap_um"], ("lead gap",gauge))
    check(len(used)==len(bits)==38 and len(exposed)==19 and not used & exposed, "pin or light alias")
    check(sum(1<<bit for bit in bits) == int(board["mask"],16), "wrong 38-light mask")
    check(pins["J3.14"]["label"]=="IO0" and pins["J2.1"]["label"]=="3V3", "orientation reference")
    left, right = cx-LENGTH/2, cx+LENGTH/2
    xmin, xmax, ymin, ymax = bounds
    board_gap = min(left-xmin,xmax-right,cy-WIDTH/2-ymin,ymax-cy-WIDTH/2)
    check(board_gap>0, "carrier misses the insert")
    tip = cx + sign*(-LENGTH/2-OVERHANG)
    antenna_gap = min(tip-xmin, xmax-tip)
    check(round(antenna_gap*1000)==fit["antenna_to_insert_edge_um"] and
          (antenna_gap<0)==fit["antenna_beyond_insert"], "antenna edge warning")
    return dict(first=first,rows=board["rows"],usb=board["usb"],center_mm=[round(cx,5),round(cy,5)],
                edge_to_insert_mm=round(board_gap,5), antenna_to_insert_mm=round(antenna_gap,5),
                mask=board["mask"],io0=pins["J3.14"]), used


def evaluate(command):
    from geometry import BB, BOARD_SEAT, bread_holes, light_points, breadboard, box, joined
    from verify import volume_intersection
    by_y = defaultdict(list)
    for x,y in bread_holes():
        by_y[round(y,6)].append(x)
    terminal_rows = sorted(y for y,xs in by_y.items() if len(xs)==30)
    check(len(terminal_rows)==10 and sum(map(len,by_y.values()))==400, "BB400 well count")
    holes = {f"{row}{i}":(x,y) for row,y in zip("ABCDEFGHIJ",terminal_rows)
             for i,x in enumerate(sorted(by_y[y]),1)}
    leds = list(light_points("IO"))
    check(len(leds)==60, "LED count")
    x,y = BB["center"]
    w,d,h = BB["size"]
    bounds = (x-w/2,x+w/2,y-d/2,y+d/2)
    top = BOARD_SEAT+h
    layouts, occupied = [], set()
    reference = layout(command)
    selected = layout(command,"--pin","J3.14")
    for first in range(1,13):
        for rows in ("AI","BJ"):
            for usb in ("left","right"):
                spec = layout(command,"--first",str(first),"--rows",rows.lower(),"--usb",usb)
                check((first,rows,usb)==(spec["first"],spec["rows"],spec["usb"]),"CLI ignored selection")
                rec, used = screen(spec,holes,leds,bounds)
                layouts.append(rec)
                occupied.update(used)
                if (first,rows,usb)==(6,"BJ","right"):
                    check(reference == spec, "unrecognised default landing")
                    ref = rec
    check(len(occupied)==120 and len(layouts)==48, "placement union")
    check(selected["focus"]==ref["io0"] and selected["pins"]==reference["pins"] and
          int(selected["mask"],16)==1<<ref["io0"]["led_bit"],"selected pin scene")
    # Each possible post is modelled once, with lateral and insertion margins.
    # Solid intersection checks the real square pin wells, not just their centres.
    wells = breadboard()
    def gauge(extra, depth):
        return joined(box(*holes[key],top-depth,PIN+2*extra,PIN+2*extra,depth+.5)
                      for key in sorted(occupied))
    overlap = volume_intersection(wells,gauge(.1,DEPTH+.2))
    check(overlap < 1e-6, ("swept post interference",overlap))
    # Positive control: a jammed, deliberately misplaced pin must be detected.
    bad = box(holes["B19"][0]+PITCH/2,holes["B19"][1],top-DEPTH,PIN,PIN,DEPTH+.5)
    check(volume_intersection(wells,bad)>1., "off-pitch negative test")
    return dict(
        scope="Nominal BB400 and 38-pin DevKitC V4 only. No tolerance, RF, USB plug, "
              "spring contact, electrical continuity or enclosure qualification.",
        drawing="https://dl.espressif.com/dl/schematics/esp32_devkitc_v4_dimensions.pdf",
        inputs_sha256=digests(), placements=len(layouts), pin_locations=len(layouts)*38,
        distinct_wells=len(occupied), well_gauge_mm=[PIN+.2,PIN+.2,DEPTH+.2],
        interference_mm3=round(overlap,7), off_pitch_rejected=True,
        z_study_mm=dict(top=top, insertion=DEPTH, shoulder=SHOULDER, collar=COLLAR,
                        post=PIN, pcb=PCB, lower_face=top+SHOULDER+COLLAR),
        minimum_pcb_to_insert_mm=min(r["edge_to_insert_mm"] for r in layouts),
        overhanging_antenna_count=sum(r["antenna_to_insert_mm"]<0 for r in layouts),
        minimum_antenna_to_insert_mm=min(r["antenna_to_insert_mm"] for r in layouts),
        reference=ref, plan=reference, focus_mask=selected["mask"], layouts=layouts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--g1ctl", type=Path, required=True)
    parser.add_argument("--report", type=Path, default=PROFILE)
    args = parser.parse_args()
    report = evaluate(args.g1ctl.resolve())
    check(args.report.suffix==".json" and args.report.resolve() not in
          [(ROOT/k).resolve() for k in report["inputs_sha256"]], "choose a separate JSON report")
    # A standalone CLI and a GPUI workspace build may enable different
    # serde_json map backends. Keep object ordering independent of that choice.
    args.report.write_text(
        json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False, sort_keys=True)+"\n",
        encoding="utf-8")
    print("PASS 48 placements, 1824 pin locations, 120 solid gauges, off-pitch rejection")
    print("Antenna beyond insert:",report["overhanging_antenna_count"],"max mm:",-report["minimum_antenna_to_insert_mm"])


if __name__=="__main__":
    main()

