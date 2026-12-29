#!/usr/bin/env python3
"""Generate the offline assembly locator from saved KiCad 10 boards.

From the repository root on macOS:
  /Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3 -B hardware/tools/assembly.py
  Add --g2 or --g2s for an E32 base with the existing Core and I/O upper boards.

The board is only read. Coordinates are shell-global, in mm, viewed from the
front. Board-side mirroring is a display transform, never baked into the data.
"""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import re

import pcbnew as k

HW = Path(__file__).resolve().parents[1]
MECH = json.loads((HW.parent / "mechanical/interface.json").read_text(encoding="utf-8"))
PCB = MECH["pcbs"]


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def mm(n):
    return n / 1_000_000


def point(v):
    return [mm(v.x), mm(v.y)]


def records(folder, stem, *key):
    with (folder / (stem + ".csv")).open(encoding="utf-8-sig", newline="") as stream:
        result = {}
        for row in csv.DictReader(stream):
            ident = row[key[0]] if len(key) == 1 else tuple(row[c] for c in key)
            require(ident not in result, (folder, stem, "duplicate", ident))
            result[ident] = row
        return result


def outline(board):
    contours = k.SHAPE_POLY_SET()
    require(board.GetBoardPolygonOutlines(contours, False) and
            contours.OutlineCount() == 1 and contours.HoleCount(0) == 0,
            "Expected one closed Edge.Cuts contour without internal routing")
    line = contours.Outline(0)
    points = [point(line.CPoint(i)) for i in range(line.PointCount())]
    for index, values in enumerate(zip(*points)):
        low, size = PCB["xy"][index], PCB["size"][index]
        require(abs(min(values) - low) < .001 and abs(max(values) - low - size) < .001,
                "Edge.Cuts disagrees with the mechanical interface")
    return points


def graphics(fp):
    # Global geometry from the serialized board already includes placement,
    # orientation and the pre-mirrored upper connector pad order.
    parts = []
    for item in fp.GraphicalItems():
        if item.GetLayer() not in (k.F_Fab, k.B_Fab) or not isinstance(item, k.PCB_SHAPE):
            continue
        shape = item.GetShape()
        if shape == k.SHAPE_T_SEGMENT:
            vertices = (item.GetStart(), item.GetEnd())
        elif shape == k.SHAPE_T_RECT:
            vertices = item.GetRectCorners()
        elif shape == k.SHAPE_T_POLY:
            vertices = item.GetPolyPoints()
        elif shape == k.SHAPE_T_CIRCLE:
            parts.append([*point(item.GetCenter()), mm(item.GetRadius())])
            continue
        else:
            raise ValueError((fp.GetReference(), "unexpected Fab drawing", shape))
        parts.append([v for p in vertices for v in point(p)])
    return sorted(parts)


def land(pad, ref, expected, observed):
    """Return real copper/drill geometry. Multiple lands can share one pin."""
    number = pad.GetNumber()
    hole = pad.GetAttribute() == k.PAD_ATTRIB_NPTH
    if not number and not hole:
        require(not (pad.IsOnLayer(k.F_Cu) or pad.IsOnLayer(k.B_Cu)),
                (ref, "anonymous copper pad"))
        return None  # unnumbered paste aperture
    fn = pad.GetPinFunction().replace("{slash}", "/")
    net = pad.GetNetname().replace("{slash}", "/")
    ident = (ref, number)
    if net.startswith("unconnected-("):
        net = ""
    if net:
        require(ident in expected and (net, fn) == (expected[ident]["net"], expected[ident]["function"]),
                (ident, "pins.csv mismatch", net, fn))
        observed.add(ident)
    else:
        require(ident not in expected, (ident, "missing net"))
    require(not any(point(pad.GetOffset())), (ident, "offset drill"))
    dims = point(pad.GetSize())
    drill = point(pad.GetDrillSize())
    angle = pad.GetOrientationDegrees()
    require(abs(math.remainder(angle, 90)) < 1e-5, (ident, "non-orthogonal pad", angle))
    if round(angle / 90) % 2:
        dims.reverse()
        drill.reverse()
    shape = pad.GetShape()
    obj = dict(pin=number, fn=fn, net=net, xy=point(pad.GetPosition()), size=dims)
    if shape in (k.PAD_SHAPE_CIRCLE, k.PAD_SHAPE_OVAL):
        obj["r"] = min(dims) / 2
    elif shape == k.PAD_SHAPE_ROUNDRECT:
        obj["r"] = mm(pad.GetRoundRectCornerRadius())
    elif shape != k.PAD_SHAPE_RECT:
        poly = pad.GetEffectivePolygon(pad.GetLayer())
        require(poly.OutlineCount() == 1 and not poly.HoleCount(0), (ident, "pad contour"))
        line = poly.Outline(0)
        obj["poly"] = [point(line.CPoint(i)) for i in range(line.PointCount())]
    if drill[0]:
        obj["drill"] = drill
    return obj


def fit(name, ref, item):
    """Accept the older union BOM. Check newer SKU flags instead of overriding them."""
    flags = []
    for sku, unused in (("core", "J7"), ("io", "J8")):
        intended = item["fitted"] == "1" and (name == sku or (name == "base" and ref != unused))
        flag = item.get("fit_" + sku, str(int(intended)))
        require(flag == str(int(intended)), (name, ref, "fit_" + sku, flag))
        flags.append(bool(int(flag)))
    return flags


def read_board(source, name, *, g2=False, common=None):
    folder = common if common is not None and name == "base" else source / ("g2" if g2 and name == "base" else name)
    parts = records(folder, "bom", "ref")
    places = records(folder, "placement", "ref")
    pins = records(folder, "pins", "ref", "pin")
    board = k.LoadBoard(str((folder / (name + ".kicad_pcb")).resolve()))
    footprints = list(board.GetFootprints())
    require(len(parts) == len(footprints) and parts.keys() == places.keys() ==
            {f.GetReference() for f in footprints}, (name, "reference set mismatch"))
    observed, result = set(), []
    for fp in sorted(footprints, key=lambda f: f.GetReference()):
        ref = fp.GetReference()
        bom, row = parts[ref], places[ref]
        anchor, angle = point(fp.GetPosition()), fp.GetOrientationDegrees()
        side = row["side"]
        require(bom["value"] == row["value"] == fp.GetValue() and
                bom["footprint"] == row["footprint"] == fp.GetFPIDAsString() and
                bom["fitted"] == row["fitted"] == str(int(not fp.IsDNP())), (name, ref, "BOM mismatch"))
        require(anchor == [round(float(row["anchor_" + t + "_mm"]), 6) for t in "xy"] and
                side + ".Cu" == fp.GetLayerName() and abs(math.remainder(
                    angle - float(row["rot_deg"]), 360)) < 1e-5, (name, ref, "placement drift"))
        xy = [float(row[t + "_mm"]) for t in "xy"]
        body = [float(row[t + "_mm"]) for t in ("width", "depth", "height")]
        if round(angle / 90) % 2:
            body[0], body[1] = body[1], body[0]
        pads = []
        for p in fp.Pads():
            obj = land(p, ref, pins, observed)
            if obj:
                pads.append(obj)
        pads.sort(key=lambda p: (p["pin"], p["xy"]))
        if re.fullmatch(r"H[1-4]", ref):
            require(anchor == PCB["mounts"][int(ref[1]) - 1] and
                    pads[0]["drill"] == [PCB["hole_d"]] * 2, (name, ref, "mount"))
        result.append(dict(ref=ref, value=bom["value"], fp=bom["footprint"], lcsc=bom["lcsc"],
                           group=bom["sheet"], notes=bom["notes"], side=side, fit=fit(name, ref, bom),
                           anchor=anchor, xy=xy, body=body, angle=float(row["rot_deg"]),
                           fab=graphics(fp), pads=pads))
    require(observed == pins.keys(), (name, "missing PCB terminals", pins.keys() - observed))
    print(name, len(result), "footprints,", len(pins), "connected pins,",
          len({p["net"] for p in pins.values()}), "nets")
    return dict(edge=outline(board), parts=result)


def generate(source, out, *, g2=False, g2s=None):
    family = "G2S" if g2s is not None else ("G2" if g2 else "G1")
    g2 = family != "G1"
    data = dict(revision=family + "-01 · E32" if g2 else MECH["revision"], size=PCB["size"], origin=PCB["xy"],
                boards={name: read_board(source, name, g2=g2, common=g2s) for name in ("base", "core", "io")})
    pod = "G2:E32_" if g2 else "G1:E28_"
    base = {p["ref"]: p for p in data["boards"]["base"]["parts"]}
    require(all(base[f"J{i}"]["fp"] == pod + face for i, face in enumerate("NESW", 1)),
            "Base connector generation mismatch")
    if g2:
        require(base["U850"]["value"] == "EF2L15LG144B", "Unexpected G2 FPGA")
        folder = g2s or source / "g2"
        report = json.loads((folder / "validation.json").read_text(encoding="utf-8"))
        require(report["board"] == family + " / E32", "incorrect E32 board revision")
        for name in ("base.kicad_pcb", "pins.csv"):
            require(hashlib.sha256((folder / name).read_bytes()).hexdigest() == report["sha256"][name],
                    (name, "refresh the E32 audit before using FPGA paths"))
        data["paths"] = report["guard_connections"]["rtl_paths"]
        require(len(data["paths"]) == 96, "Incomplete G2 paths")
    template = (HTML.replace("__FAMILY__", family)
                .replace("__POD__", pod).replace("__LOCATOR__", LOCATOR if g2 else "")
                .replace("__PATH_INFO__", '${guardPath(view.net)}' if g2 else ""))
    # Keep BOM strings inert even when a note contains literal HTML.
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    out.write_text(template.replace("__BOARD_DATA__", payload.replace("<", "\\u003c")), encoding="utf-8")
    print(out, out.stat().st_size, "bytes")


# G2 review links refer to the common board, even if an upper board is open.
# No interpretation of the fragment as HTML, selectors or a file path.
LOCATOR = r"""
const guardNets=new Map();
for(const [port,p] of Object.entries(DATA.paths)){
  guardNets.set(p.pcb_net,{port,p});
  guardNets.set(p.board_net,{port,p});
}
function guardPath(name){
  if(view.sheet!=="base"||!guardNets.has(name))return "";
  const {port,p}=guardNets.get(name);
  const other=name===p.pcb_net?p.board_net:p.pcb_net;
  let text=`U850.${enc(p.pin)} · ${enc(port)}`;
  if(p.device){
    const pins=p.path==="S"?[p.board_pin,"↔",p.fpga_side_pin]:[p.input_pin,"→",p.output_pin];
    text+=`<br>${enc(p.device)}.${enc(pins[0])} ${pins[1]} ${enc(p.device)}.${enc(pins[2])}`;
  }
  if(p.configuration_pad)text+=`<br>${enc(p.configuration_pad)} 复用脚 · U900 常使能<br>FPGA 仅作输入 · 片内 MSPI 启动`;
  if(other!==name)text+=`<br><button class="plain" data-route="${enc(other)}">查看另一侧 · ${enc(other)} ↗</button>`;
  return `<div class="pinline">${text}</div>`;
}
action("detail","route",net=>{if(view.sheet==="base"&&board.nets.has(net))chooseNet(net)});
function locateBase(){
  let target;
  try{target=decodeURIComponent(location.hash.slice(1))}catch{return}
  if(!target)return;
  const base=indexBoard(DATA.boards.base);
  const part=base.refs.get(target);
  if(!part&&!base.nets.has(target))return;
  if(view.sheet!=="base"){view.sheet="base";loadBoard()}
  if(part)choosePart(part);
  else chooseNet(target);
}
window.addEventListener("hashchange",locateBase);
locateBase();
"""

HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:">
<title>__FAMILY__ Studio · PCB 装配定位</title>
<style>
:root{color-scheme:dark;--ground:#11161a;--panel:#191e23;--well:#101519;--line:#30373f;--border:#3a444d;--muted:#93a1ac;--soft:#b4c0c9;--ink:#e9edef;--accent:#6bdddb;--active:#1b383c;--ak:#315658;--amber:#eaba74;--orange:#ff9265;--mono:"SFMono-Regular",Consolas,"Liberation Mono",monospace;--sans:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
*{box-sizing:border-box}body,h1,h2,p,dl,dd{margin:0}html,body{height:100%}
body{background:var(--ground);color:var(--ink);font:13px/1.48 var(--sans);display:flex;flex-direction:column;overflow:hidden}
button,input{color:inherit;font:inherit;border:0;min-width:0}button{cursor:pointer;display:inline-flex;align-items:center;justify-content:center;gap:6px;padding:0;background:none;white-space:nowrap;border-radius:6px}
button:hover{color:var(--ink);background:#293239}button:disabled{cursor:default;opacity:.45}
button:focus-visible,input:focus-visible,summary:focus-visible,canvas:focus-visible{outline:2px solid var(--accent);outline-offset:-2px}
input:focus-visible{outline:none}input::placeholder{color:#93a1ac}input{background:none;width:100%;padding:0}
svg{flex:none;width:17px;height:17px;stroke:currentColor;stroke-width:1.7;fill:none;stroke-linecap:round;stroke-linejoin:round;vertical-align:middle}
small{font-size:11px}.mono,code,kbd,.ref,.num{font-family:var(--mono);font-variant-numeric:tabular-nums}
kbd{background:#252d34;color:var(--soft);border:1px solid var(--border);border-radius:4px;font-size:11px;padding:0 5px}
.between,.row,header,.segment,.search,.tabs,.topline,.status,.tools,.head,.stamp{display:flex;align-items:center;min-width:0}
.between,.head,.status{justify-content:space-between;gap:10px}.row{gap:8px}.space{flex:1}
.muted{color:var(--muted)}.soft{color:var(--soft)}.cut{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}
header{background:var(--panel);height:66px;border-bottom:1px solid var(--line);gap:24px;padding:0 20px;flex:none}
.brand{display:flex;align-items:center;gap:10px;white-space:nowrap}.brand svg{height:29px;width:29px;color:var(--accent)}
.brand b{font-size:19px;letter-spacing:-.6px}.brand i{height:19px;width:1px;background:var(--border);margin:0 4px}
h1{font-size:14px;font-weight:500;color:var(--soft)}h2{font-weight:600;font-size:14px}
.segment{padding:3px;border:1px solid var(--line);border-radius:9px;background:#11161a;gap:2px;flex:none}
.segment button{height:29px;min-width:62px;padding:0 12px;color:var(--soft);font-size:13px;font-weight:500}
.segment button[aria-pressed=true]{background:#2a353d;color:#fbffff;box-shadow:0 1px 3px #0003}
.segment.cyan button[aria-pressed=true]{color:var(--accent);background:var(--active);box-shadow:inset 0 0 0 1px var(--ak)}
.icon{width:31px;height:31px;color:var(--soft);flex:none}.icon[aria-pressed=true]{color:var(--accent);background:var(--active)}
header .settings{display:flex;align-items:center;gap:14px}.stamp{color:var(--muted);gap:8px;font:12px var(--mono)}
main{flex:1;min-height:0;display:grid;grid-template-columns:clamp(232px,20vw,288px) minmax(0,1fr) clamp(286px,23vw,346px);grid-template-areas:"catalog stage inspector"}
aside{background:var(--panel);display:flex;flex-direction:column;min-width:0;min-height:0}
.catalog{grid-area:catalog;border-right:1px solid var(--line)}.inspector{grid-area:inspector;border-left:1px solid var(--line)}
.search{height:37px;border:1px solid #3b464f;gap:9px;padding:0 10px;border-radius:7px;color:var(--muted);margin:16px 14px 4px;background:var(--well);flex:none}
.search:focus-within{border-color:#62c6c5;box-shadow:0 0 0 2px #6bdddb17}.search input{color:var(--ink);height:100%;font-size:13px}
.search .icon{height:24px;width:22px}.tabs{flex:none;border-bottom:1px solid var(--line);gap:18px;padding:0 16px}
.tabs button{position:relative;height:45px;flex:1;font-weight:500;color:var(--muted);border-radius:0;gap:7px}
.tabs button:hover{background:none;color:var(--ink)}.tabs button[aria-pressed=true]{color:var(--accent)}
.tabs button[aria-pressed=true]:after{position:absolute;content:"";inset:auto 0 -1px;height:2px;background:var(--accent)}
.num{font-size:11px;color:inherit;opacity:.93}.scopes{display:flex;align-items:center;gap:4px;padding:11px 12px;flex:none}
.scopes button{font-size:12px;height:26px;flex:1;color:var(--soft)}.scopes button[aria-pressed=true]{background:#2d373e;color:var(--ink)}
.scopes button[data-scope=dnp]{color:var(--orange)}.scopes button[data-scope=dnp][aria-pressed=true]{background:#412e27}
.scroll{overflow-y:auto;overscroll-behavior:contain;min-height:0;scrollbar-width:thin;scrollbar-color:#3a454e transparent}
#results{padding:0 8px 9px;flex:1}.entry{padding:9px 9px 9px 10px;width:100%;text-align:left;display:grid;grid-template-columns:46px 1fr auto;column-gap:8px;row-gap:1px;line-height:18px;border:1px solid transparent;min-height:49px}
.entry .ref{grid-row:span 2;font-weight:600;font-size:13px;align-self:start;color:#dce4e9}
.entry .name{font-size:12.5px;color:#e2e8eb;font-weight:500}.entry .group{grid-column:2/-1;color:var(--muted);font-size:11.5px}
.entry .side{font-size:11px;color:#94a2ac}.entry[aria-current=true],.pin[aria-current=true]{background:var(--active);border-color:var(--ak)}
.entry[aria-current=true] .ref,.entry[aria-current=true] .name,.pin[aria-current=true] code{color:var(--accent)}
.entry.network{grid-template-columns:17px minmax(0,1fr) auto;min-height:39px;padding-block:7px}.network svg{color:var(--amber);width:15px}
.entry .dnp,.dnp{color:var(--orange)}.empty{padding:22px 13px;color:var(--soft);text-align:center;font-size:13px;overflow-wrap:anywhere}
.footnote{padding:10px 16px;border-top:1px solid var(--line);font-size:12px;color:var(--muted);display:flex;justify-content:space-between;gap:6px}
#stage{grid-area:stage;min-height:0;min-width:0;display:flex;flex-direction:column}
.topline{height:54px;padding:0 17px 0 19px;flex:none;gap:10px;border-bottom:1px solid #283037;background:#161c20}
.topline h2{display:flex;align-items:center;gap:8px}.topline h2 svg{color:var(--muted)}.dims{color:var(--muted);font-size:12px}
.topline .segment{padding:2px}.topline .segment button{height:26px;min-width:52px;padding:0 10px;font-size:12px}
.viewport{min-height:0;flex:1;position:relative;overflow:hidden;background-color:#101519;background-image:radial-gradient(#273138 0.8px,transparent 1px);background-size:18px 18px}
canvas{display:block;cursor:grab;width:100%;height:100%;position:absolute;inset:0;touch-action:none;user-select:none;-webkit-user-select:none;outline:none}
#hover{position:absolute;pointer-events:none;border-radius:6px;background:#151c22f7;box-shadow:0 3px 20px #0006;border:1px solid #495760;padding:6px 9px;max-width:calc(100% - 14px);z-index:2;font:12px/1.55 var(--mono)}
#hover b{color:var(--accent)}#hover span{color:var(--amber)}.tools{gap:2px;flex:none}
.toolstrip{height:49px;flex:none;padding:0 16px;background:#141a1f;border-top:1px solid #253037}
.tools .icon{height:29px;width:30px}.tools button{color:var(--soft);font-family:var(--mono);height:30px}
#zoom{min-width:50px;font-size:12px}.tools i{width:1px;height:18px;background:var(--border);margin:0 7px}
.legend{color:var(--muted);font-size:12px;display:flex;align-items:center;gap:14px}
.legend span{display:inline-flex;align-items:center;gap:6px;white-space:nowrap}.swatch{display:inline-block;width:9px;height:9px;border-radius:2px;background:#cdb285}
.swatch.pick{border:1.5px solid var(--accent);background:#21545b}.swatch.net{background:var(--amber);border-radius:50%}
.status{height:33px;background:#151a1e;border-top:1px solid var(--line);padding:0 17px;color:var(--muted);font-size:11.5px;flex:none;white-space:nowrap}
.status .mono{color:var(--soft)}#axes{display:flex;gap:8px;align-items:center}#axes.flipped{color:var(--accent)}
.head{padding:0 17px;height:54px;flex:none;border-bottom:1px solid var(--line)}.head button,.plain{color:var(--accent);font-size:12px;padding:6px 8px;gap:5px}
.head button svg{width:15px}.detail{flex:1;min-height:0;display:flex;flex-direction:column}
.info{padding:17px 18px 15px;border-bottom:1px solid var(--line);max-height:55%;flex:none;overflow:auto;scrollbar-width:thin}
.refTitle{font:600 24px/1.3 var(--mono);letter-spacing:-.7px;overflow-wrap:anywhere;color:var(--ink)}
.partName{margin-top:4px;font:500 14px/1.45 var(--mono);color:var(--accent);overflow-wrap:anywhere}
.badge{display:inline-flex;font-size:11px;font-weight:500;line-height:21px;color:#becbd3;border:1px solid #39454e;padding:0 7px;border-radius:5px;background:#242e35;white-space:nowrap}
.badge.dnp{color:var(--orange);background:#3b2924;border-color:#674131}
dl{display:grid;grid-template-columns:52px minmax(0,1fr);gap:7px 10px;margin-top:16px;font-size:12px}
dt{color:var(--muted)}dd{color:#dbe4e9;overflow-wrap:anywhere}details{color:var(--soft);font-size:12px;margin-top:12px;overflow-wrap:anywhere}summary{cursor:pointer;color:var(--muted)}
.subhead{display:flex;align-items:center;gap:8px;padding:13px 17px 10px;font-weight:600;font-size:13px}
.subhead small{font-weight:400;color:var(--muted);margin-left:auto}
.pincols,.pin{display:grid;grid-template-columns:32px minmax(0,.9fr) minmax(0,1.1fr);gap:7px;text-align:left}
.pincols{margin:0 17px;padding:4px 0 7px;font-size:11px;color:var(--muted);border-bottom:1px solid var(--line)}
.pins{padding:4px 8px 10px;flex:1}.pin{align-items:center;justify-content:start;border:1px solid transparent;width:100%;padding:6px 8px;border-radius:5px;min-height:32px;line-height:18px;font:12px/18px var(--mono)}
.pin .signal{color:var(--soft)}.pin code{color:#8bd5d2}.pin code.nc{color:var(--muted)}
.pin.netrow,.pincols.netrow{grid-template-columns:53px 36px minmax(0,1fr) auto}.netrow .mark{color:var(--muted);font:11px var(--sans)}
.netTitle{font:600 18px/1.4 var(--mono);color:var(--amber);overflow-wrap:anywhere}.netinfo .between{margin-bottom:8px}
.netinfo .mono{color:var(--soft)}.netinfo .plain{padding:3px 0}.netinfo .plain:hover{background:none;color:var(--ink)}
.hint{color:var(--muted);font-size:12px;line-height:1.6}.pinline{border:1px solid var(--ak);border-radius:6px;background:#152b2e;padding:8px 10px;margin-top:12px;color:var(--accent);font:12px/1.65 var(--mono);overflow-wrap:anywhere}
.pinline button{color:var(--accent);text-align:left;flex-wrap:wrap;white-space:normal}
#tabs{display:none}dialog{padding:22px;width:min(414px,92%);border-radius:14px;background:#1a2127;border:1px solid #43505b;color:var(--ink);box-shadow:0 18px 80px #0009}
dialog::backdrop{background:#080d11b8}dialog dl{grid-template-columns:100px 1fr;font-size:13px;gap:12px}dialog p{margin-top:18px;padding-top:14px;border-top:1px solid var(--line);line-height:1.8;color:var(--soft)}
[hidden]{display:none!important}
@media(max-width:1120px){header{gap:12px;padding:0 14px}header .settings{gap:9px}.legend{gap:9px}.toolstrip{padding:0 11px}.legend .networkKey{display:none}.entry{grid-template-columns:40px 1fr auto;column-gap:6px}.info{padding:14px}.stamp{display:none}}
@media(max-width:990px){
 main{grid-template-columns:minmax(0,1fr) 300px;grid-template-rows:43px minmax(0,1fr);grid-template-areas:"stage tabs" "stage panel"}
 #tabs{display:flex;grid-area:tabs;background:var(--panel);border-left:1px solid var(--line)}#tabs button{height:42px}
 .catalog,.inspector{grid-area:panel;border:0;border-left:1px solid var(--line)}
 body[data-panel=inspect] .catalog,body[data-panel=search] .inspector{display:none}
 .brand{gap:8px}.brand b{font-size:18px}.brand svg{width:26px}header .segment button{padding:0 9px;min-width:52px}
 .info{max-height:58%}.topline{padding:0 11px}.dims{display:none}.status{padding:0 11px}.tools i{margin:0 3px}
}
@media(max-width:760px){
 html,body{height:auto;min-height:100%}body{height:100dvh;min-height:650px;overflow:auto}
 header{height:auto;min-height:88px;display:grid;grid-template-columns:1fr auto;gap:8px;padding:7px 12px 9px}
 header>.space{display:none}.brand{grid-column:1}.brand b{font-size:17px}.brand i{height:15px}.brand h1{font-size:13px}
 .settings{grid-column:1/-1;grid-row:2}.settings #boards{flex:1}.settings #boards button{flex:1}.settings>.segment{padding:2px;border-radius:7px}
 header .segment button{height:27px;font-size:12px}.settings .segment svg{width:15px}.stamp{display:none}
 #help{grid-column:2;grid-row:1;height:27px}
 main{grid-template-columns:minmax(0,1fr);grid-template-rows:clamp(286px,47dvh,580px) 39px minmax(0,1fr);grid-template-areas:"stage" "tabs" "panel"}
 #tabs{border:0;border-bottom:1px solid var(--line);border-top:1px solid var(--line)}#tabs button{height:38px}
 .catalog,.inspector{border:none}.topline{height:41px;gap:7px}.topline h2{font-size:13px}.topline .segment button{min-width:46px;height:24px}
 .toolstrip{height:36px}.status{height:26px;font-size:10.5px;padding:0 10px}.legend{font-size:11px}
 .tools .icon{height:28px;width:28px}.head{height:39px;padding:0 14px}.head h2{font-size:13px}.detail{overflow:auto;display:block}
 .info{max-height:none;padding:12px 15px}.refTitle{font-size:20px}.info dl{margin-top:10px;gap:5px 8px}
 .search{height:35px;margin:10px 12px 0}.search input{font-size:16px}.tabs button{height:36px}.scopes{padding:6px 12px}.footnote{display:none}
 .pins{overflow:visible}.pin{min-height:36px}.entry{padding-block:6px;min-height:43px}#hover{display:none}
}
@media(max-width:390px){.legend .padKey{display:none}.status{font-size:10px}.topline h2{font-size:12px}}
</style>
</head>
<body data-panel="search">
<svg width="0" height="0" style="position:absolute;visibility:hidden" aria-hidden="true"><defs>
<symbol id="i-logo" viewBox="0 0 24 24"><path stroke-width="2.6" d="M2.4 12 5.6 6M6.2 15.5 12.6 3.6M10.7 18.9 18 5.4M16.1 20.2 22 9.4"/></symbol>
<symbol id="i-base" viewBox="0 0 24 24"><path d="m12 3 10 5-10 5L2 8Zm-10 9 10 5 10-5M2 16l10 5 10-5"/></symbol>
<symbol id="i-plate" viewBox="0 0 24 24"><rect x="3" y="3" width="18" height="18" rx="3"/><path d="M7 7h5v5h5m0 4v1M7 16v1M17 7v1"/></symbol>
<symbol id="i-search" viewBox="0 0 24 24"><circle cx="10.5" cy="10.5" r="7"/><path d="m16 16 5 5"/></symbol>
<symbol id="i-net" viewBox="0 0 24 24"><circle cx="5" cy="5" r="2.4"/><circle cx="19" cy="19" r="2.4"/><path d="M5 7.4V16a3 3 0 0 0 3 3h8.6M5 12h8a3 3 0 0 0 3-3V5h4"/></symbol>
<symbol id="i-aim" viewBox="0 0 24 24"><circle cx="12" cy="12" r="7.5"/><circle cx="12" cy="12" r="2.5"/><path d="M12 2v3m0 14v3M2 12h3m14 0h3"/></symbol>
<symbol id="i-help" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M9 9a3 3 0 1 1 4.4 2.7Q12 12.5 12 14m0 3v.1"/></symbol>
<symbol id="i-x" viewBox="0 0 24 24"><path d="m6 6 12 12M6 18 18 6"/></symbol>
<symbol id="i-fit" viewBox="0 0 24 24"><path d="M4 9V5h5M15 5h5v4m0 6v4h-5m-6 0H4v-4"/><rect x="8" y="8" width="8" height="8" rx="1"/></symbol>
<symbol id="i-minus" viewBox="0 0 24 24"><path d="M5 12h14"/></symbol>
<symbol id="i-plus" viewBox="0 0 24 24"><path d="M5 12h14M12 5v14"/></symbol>
<symbol id="i-label" viewBox="0 0 24 24"><path d="M4 7V5h16v2m-8-2v14m-4 0h8"/></symbol>
</defs></svg>
<header>
  <div class="brand"><svg aria-hidden="true"><use href="#i-logo"/></svg><b>__FAMILY__ Studio</b><i></i><h1>装配定位图</h1></div>
  <span class="space"></span>
  <div class="settings">
    <div class="segment cyan" id="skus" role="group" aria-label="装配版本">
      <button data-sku="core">Core</button><button data-sku="io">I/O</button>
    </div>
    <div class="segment" id="boards" role="group" aria-label="板卡">
      <button data-board="base"><svg aria-hidden="true"><use href="#i-base"/></svg>共用底板</button>
      <button data-board="upper"><svg aria-hidden="true"><use href="#i-plate"/></svg><span id="upper"></span></button>
    </div>
  </div>
  <span class="stamp" id="revision"></span>
  <button id="help" class="icon" title="操作说明与快捷键（?）" aria-label="操作说明与快捷键"><svg><use href="#i-help"/></svg></button>
</header>
<main>
  <nav id="tabs" class="tabs" aria-label="侧栏"><button data-panel="search">查找</button><button data-panel="inspect">详情</button></nav>
  <aside class="catalog" aria-label="装配索引">
    <label class="search"><svg aria-hidden="true"><use href="#i-search"/></svg>
      <input id="query" type="text" placeholder="位号、料号或网名" aria-label="搜索本板位号、料号、型号或网名" autocomplete="off" spellcheck="false">
      <kbd id="hotkey">/</kbd><button id="clear" class="icon" type="button" aria-label="清空搜索" hidden><svg><use href="#i-x"/></svg></button>
    </label>
    <div class="tabs" id="kinds" role="group" aria-label="搜索类别">
      <button data-kind="part">器件 <span class="num" id="partCount"></span></button>
      <button data-kind="net">网络 <span class="num" id="netCount"></span></button>
    </div>
    <div id="scopes" class="scopes" role="group" aria-label="装配筛选">
      <button data-scope="any">全部</button><button data-scope="F">正面</button><button data-scope="B">背面</button><button data-scope="dnp">DNP</button>
    </div>
    <div class="scroll" id="results" aria-label="搜索结果"></div>
    <div class="footnote" id="summary"></div>
  </aside>
  <section id="stage" aria-label="装配图">
    <div class="topline">
      <h2><svg><use id="boardIcon" href="#i-base"/></svg><span id="boardTitle"></span></h2>
      <span class="dims mono" id="dims"></span><span class="space"></span>
      <div class="segment cyan" id="faces" role="group" aria-label="观察面">
        <button data-face="F">正面</button><button data-face="B">背面</button>
      </div>
    </div>
    <div class="viewport" id="viewport">
      <canvas id="map" tabindex="0" aria-label="电路板正视装配图。可拖动、滚轮缩放，按 F 翻面。也可以用索引选择器件。"></canvas>
      <div id="hover" hidden></div>
    </div>
    <div class="between toolstrip">
      <div class="legend"><span class="padKey"><i class="swatch"></i>焊盘</span><span><i class="swatch pick"></i>选中</span><span class="networkKey"><i class="swatch net"></i>同网</span></div>
      <div class="tools" role="group" aria-label="视图工具">
        <button id="labels" title="切换位号（L）" aria-label="显示位号" class="icon"><svg><use href="#i-label"/></svg></button><i></i>
        <button id="minus" title="缩小（−）" aria-label="缩小" class="icon"><svg><use href="#i-minus"/></svg></button>
        <button id="zoom" title="复位视图（0）" aria-label="缩放比例，点击复位"></button>
        <button id="plus" title="放大（+）" aria-label="放大" class="icon"><svg><use href="#i-plus"/></svg></button><i></i>
        <button id="fit" title="适应窗口（0）" aria-label="适应窗口" class="icon"><svg><use href="#i-fit"/></svg></button>
      </div>
    </div>
    <div class="status"><span id="coords" class="mono"></span><span id="axes"></span></div>
  </section>
  <aside class="inspector" aria-label="装配信息">
    <div class="head"><h2 id="detailTitle"></h2><button id="locate"><svg><use href="#i-aim"/></svg><span id="locateText">定位</span></button></div>
    <div class="detail" id="detail"></div>
  </aside>
</main>
<dialog id="guide" aria-labelledby="helpTitle">
  <div class="between"><h2 id="helpTitle">使用装配定位图</h2><button class="icon" id="dismiss" aria-label="关闭"><svg><use href="#i-x"/></svg></button></div>
  <dl><dt>搜索 <kbd>/</kbd></dt><dd>在当前板两面查找。可输入 U1、U1.6、C2943979 或 GND，按 Enter 定位。</dd>
  <dt>选择器件</dt><dd>点器件查看封装和引脚。点焊盘或引脚查看同网焊盘，点列表可跨面定位。</dd>
  <dt>平移与缩放</dt><dd>拖动或使用方向键平移。滚轮、双指或 <kbd>+</kbd> <kbd>−</kbd> 缩放，<kbd>0</kbd> 适应窗口。</dd>
  <dt>翻面 <kbd>F</kbd></dt><dd>保持后缘朝上，绕竖轴左右翻转。背面 X 向左增大。所有读数沿用机壳正视坐标，原点在机壳左后角，单位为毫米。</dd>
  <dt>标记 <kbd>L</kbd></dt><dd>开关位号。放大可见小器件位号和焊盘编号，橙色虚框表示不装配（DNP）。</dd>
  <dt>返回 <kbd>Esc</kbd></dt><dd>清空搜索、退出网络或关闭说明。</dd></dl>
  <p>单文件离线装配快照。图中显示 KiCad 板框、器件外形和焊盘，不含铜线及过孔。网络只反映本板设计连接，DNP 的焊盘仍在板上。</p>
</dialog>
<script type="application/json" id="data">__BOARD_DATA__</script>
<script>
"use strict";
const DATA=JSON.parse(document.getElementById("data").textContent);
const $=id=>document.getElementById(id), map=$("map"), ctx=map.getContext("2d");
const hitCtx=document.createElement("canvas").getContext("2d");
const mono='"SFMono-Regular",Consolas,"Liberation Mono",monospace';
const enc=s=>String(s??"").replace(/[&<>"']/g,x=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[x]));
const icon=id=>`<svg aria-hidden="true"><use href="#i-${id}"/></svg>`;
const natural=new Intl.Collator("en",{numeric:true,sensitivity:"base"}).compare;
const clamp=(x,a,b)=>Math.max(a,Math.min(b,x));
const [ox,oy]=DATA.origin,[bw,bh]=DATA.size,mid=[ox+bw/2,oy+bh/2];
const faceName=s=>s==="F"?"正面":"背面";
const mm=v=>v.toFixed(3).replace(/(\.\d\d)0$/,"$1");
const pair=xy=>`${mm(xy[0])} / ${mm(xy[1])}`;
const badge=(s,extra="")=>`<span class="badge ${extra}">${enc(s)}</span>`;
const view={sku:"core",sheet:"base",face:"F",kind:"part",scope:"any",panel:"search",
            zoom:1,center:mid.slice(),labels:true,part:null,net:null,pad:null};
let board, width=0,height=0,ratio=1,baseScale=1,scale=1,searchItems=[],hover=null,frame;
const fitted=p=>p.fit[view.sku==="core"?0:1];
const padVisible=(part,pad)=>part.side===view.face||!!pad.drill;
const upperName=()=>view.sku==="core"?"Core 上板":"I/O 上板";
const boardName=()=>view.sheet==="base"?"共用底板":upperName();
const roleOrder=["U","J","SW","T","Y","L","FB","D","Q","R","C","TP","H"];
const priority=p=>roleOrder.indexOf(p.ref.replace(/\d+/g,""));
const ordered=(a,b)=>priority(a)-priority(b)||natural(a.ref,b.ref);
function pressed(parent,key,value){
  $(parent).querySelectorAll(`button[data-${key}]`).forEach(el=>el.setAttribute("aria-pressed",el.dataset[key]===value));
}
function showPanel(panel){
  view.panel=panel;document.body.dataset.panel=panel;pressed("tabs","panel",panel);
  if(panel==="inspect")$("detail").scrollTop=0;
}
function rect(xy,sz,r=0){
  const p=new Path2D(),[w,h]=sz;
  p.roundRect(xy[0]-w/2,xy[1]-h/2,w,h,Math.min(w/2,h/2,r));
  return p;
}
function polygon(pts){
  const shape=new Path2D();
  pts.forEach(([x,y],i)=>i?shape.lineTo(x,y):shape.moveTo(x,y));
  shape.closePath();return shape;
}
function drawing(g){
  const path=new Path2D();
  if(g.length===3)path.arc(g[0],g[1],g[2],0,2*Math.PI);
  else{
    path.moveTo(g[0],g[1]);
    for(let j=2;j<g.length;j+=2)path.lineTo(g[j],g[j+1]);
    if(g.length>4)path.closePath();
  }
  return path;
}
function indexBoard(b){
  if(b.nets)return b;
  b.outline=polygon(b.edge);
  b.nets=new Map();b.refs=new Map();b.parts.sort(ordered);
  for(const part of b.parts){
    b.refs.set(part.ref,part);
    part.search=[part.ref,part.value,part.fp,part.lcsc,part.group].join(" ").toUpperCase();
    part.mount=part.fp==="G1:M25";
    part.bounds=rect(part.xy,part.body,.09);
    part.fabPaths=part.fab.map(drawing);
    part.pads.sort((a,b)=>natural(a.pin,b.pin));
    part.pins=part.pads.filter(p=>p.pin);
    part.pin1=part.pins.find(p=>p.pin==="1");
    part.thru=part.pads.some(p=>p.drill);
    for(const pad of part.pads){
      pad.shape=pad.poly?polygon(pad.poly):rect(pad.xy,pad.size,pad.r);
      if(pad.drill)pad.bore=rect(pad.xy,pad.drill,Math.min(...pad.drill)/2);
      if(pad.net){
        if(!b.nets.has(pad.net))b.nets.set(pad.net,[]);
        b.nets.get(pad.net).push({part,pad});
      }
    }
  }
  b.names=Array.from(b.nets.keys()).sort(natural);
  return b;
}
function loadBoard(){
  board=indexBoard(DATA.boards[view.sheet==="base"?"base":view.sku]);
  view.part=board.parts.find(p=>p.side==="F"&&fitted(p)&&!p.mount);
  view.face="F";view.net=null;view.pad=null;
  view.kind="part";view.scope="any";$("query").value="";
  fitView();refresh();showPanel("search");$("results").scrollTop=0;
}
function refresh(){
  $("upper").textContent=upperName();
  $("boardTitle").textContent=boardName();
  $("boardIcon").setAttribute("href",view.sheet==="base"?"#i-base":"#i-plate");
  pressed("skus","sku",view.sku);pressed("boards","board",view.sheet);
  $("labels").setAttribute("aria-pressed",view.labels);
  setFace(view.face);search(false);inspect();
}
function setFace(side){
  view.face=side;pressed("faces","face",side);
  $("axes").textContent=side==="F"?"正视坐标 · X →  Y ↓":"背面镜像 · X ←  Y ↓";
  $("axes").classList.toggle("flipped",side==="B");
  map.setAttribute("aria-label",boardName()+"，"+faceName(side)+"。拖动平移，滚轮缩放，F 翻面。");
  clearHover();schedule();
}
function choosePart(part,zoom=true,pad=null){
  view.part=part;view.net=null;view.pad=pad;
  if(zoom||!pad)setFace(part.side);
  if(zoom)focusOn(part,pad);
  updateCurrent();inspect();showPanel("inspect");schedule();
}
function chooseNet(name,part=null,pad=null,zoom=true){
  view.net=name;view.part=part;view.pad=pad;
  const entries=board.nets.get(name);
  if(!entries)return;
  if(pad){
    if(!padVisible(part,pad))setFace(part.side);
    if(zoom)focusOn(part,pad);
  }else{
    if(!entries.some(e=>padVisible(e.part,e.pad)))setFace(entries[0].part.side);
    if(zoom)frameNet();
  }
  clearHover();updateCurrent();inspect();showPanel("inspect");schedule();
}
function locate(){
  if(view.part){
    if(!view.pad||!padVisible(view.part,view.pad))setFace(view.part.side);
    focusOn(view.part,view.pad);
  }else if(view.net)frameNet();
  else fitView();
}
function changeFace(side){
  if(view.face===side)return;
  setFace(side);
  if(view.net&&view.pad&&!padVisible(view.part,view.pad)){
    view.pad=null;view.part=null;
  }
  if(view.net)inspect();
  updateCurrent();
}
function updateCurrent(){
  for(const el of $("results").querySelectorAll(".entry")){
    const current=el.dataset.ref?el.dataset.ref===view.part?.ref:el.dataset.net===view.net;
    el.setAttribute("aria-current",String(current));
  }
  tabStop($("results"),".entry");
}
function tabStop(root,selector){
  // A keyboard user should not have to tab through every land on GND.
  const items=root.querySelectorAll(selector);
  const current=root.querySelector(selector+'[aria-current="true"]')||items[0];
  for(const item of items)item.tabIndex=item===current?0:-1;
}
function search(automatic){
  const text=$("query").value.trim().toUpperCase();
  const pinMatch=text.match(/^([A-Z]+\d+)[.:]([A-Z0-9]+)$/);
  const words=text.split(/\s+/);
  const parts=board.parts.filter(p=>{
    if(view.scope==="dnp"&&fitted(p))return false;
    if((view.scope==="F"||view.scope==="B")&&view.scope!==p.side)return false;
    if(pinMatch)return p.ref===pinMatch[1]&&p.pins.some(q=>q.pin===pinMatch[2]);
    return words.every(s=>p.search.includes(s));
  });
  const nets=board.names.filter(n=>words.every(s=>n.toUpperCase().includes(s)));
  if(text){
    const rank=p=>p.ref===text?0:p.lcsc===text||p.value.toUpperCase()===text?1:p.ref.startsWith(text)?2:3;
    parts.sort((a,b)=>rank(a)-rank(b)||ordered(a,b));
    const nr=n=>n.toUpperCase()===text?0:n.toUpperCase().startsWith(text)?1:2;
    nets.sort((a,b)=>nr(a)-nr(b)||natural(a,b));
    if(automatic){
      if(nets.length&&(!parts.length||(nr(nets[0])===0&&rank(parts[0])>1)))view.kind="net";
      else if(parts.length&&(!nets.length||rank(parts[0])<2||pinMatch))view.kind="part";
    }
  }
  $("partCount").textContent=parts.length;$("netCount").textContent=nets.length;
  $("hotkey").hidden=!!text;$("clear").hidden=!text;
  $("scopes").hidden=view.kind!=="part";
  pressed("kinds","kind",view.kind);pressed("scopes","scope",view.scope);
  const isPart=view.kind==="part";
  const scopeSummary=board.parts.filter(p=>!fitted(p)).length;
  $("summary").innerHTML=`<span>本板 ${board.parts.length} 个封装</span><span>${scopeSummary} 个 DNP</span>`;
  const html=[];
  searchItems=[];
  for(const item of isPart?parts:nets){
    if(isPart){
      const pin=pinMatch?item.pins.find(q=>q.pin===pinMatch[2]):null;
      const mounted=fitted(item);
      const value=enc(item.value), name=enc(item.ref+(pin?"."+pin.pin:""));
      searchItems.push(()=>pin?.net?chooseNet(pin.net,item,pin):choosePart(item,true,pin));
      const group=item.lcsc&&text&&item.lcsc.includes(text)?item.lcsc:item.group;
      html.push(`<button class="entry" data-ref="${enc(item.ref)}" title="${value} · ${enc(item.fp)}">
        <span class="ref">${name}</span><span class="name cut">${value}</span>
        <span class="side ${mounted?"":"dnp"}">${mounted?faceName(item.side)[0]:"DNP"}</span>
        <span class="group cut">${enc(pin?pin.fn+" · "+(pin.net||"未连接"):group)}</span></button>`);
    }else{
      searchItems.push(()=>chooseNet(item));
      html.push(`<button class="entry network" data-net="${enc(item)}" title="${enc(item)}">${icon("net")}
        <span class="mono cut name">${enc(item)}</span><span class="num muted">${board.nets.get(item).length}</span></button>`);
    }
  }
  const list=$("results");
  list.innerHTML=html.join("")||`<p class="empty">${view.scope==="dnp"&&!text&&isPart?"本板没有 DNP 封装":"本板没有匹配项"}<br>
    <span class="hint">${isPart&&view.scope!=="any"?"可切换到「全部」查看":"可切换板卡或修改搜索词"}</span></p>`;
  list.scrollTop=0;updateCurrent();
}
function inspect(){
  $("detail").innerHTML=view.net?netInfo():partInfo();
  tabStop($("detail"),".pin");
  $("detail").scrollTop=0;
  const focusRow=$("detail").querySelector('[aria-current="true"]');
  if(focusRow){
    const rows=focusRow.closest(".pins");
    if(rows.scrollHeight>rows.clientHeight)
      rows.scrollTop=focusRow.getBoundingClientRect().top-rows.getBoundingClientRect().top-rows.clientHeight/2;
  }
}
function partInfo(){
  const p=view.part;
  $("detailTitle").textContent="器件详情";$("locateText").textContent="定位";
  if(!p)return '<p class="empty">点选板上的器件查看信息</p>';
  const dnp=!fitted(p),val=enc(p.value),fp=enc(p.fp.split(":").at(-1));
  const different=p.anchor.some((v,i)=>Math.abs(v-p.xy[i])>.00001);
  const pos=`<dt>中心 XY</dt><dd class="mono">${pair(p.xy)} mm</dd>`+
    (different?`<dt>锚点 XY</dt><dd class="mono">${pair(p.anchor)} mm</dd>`:"");
  const note=dnp?(p.ref==="J7"?"仅 I/O 版安装 F24。":p.ref==="J8"?"仅 Core 版安装 JR28。":"不装配。"):"";
  const title=`<div class="info"><div class="between"><strong class="refTitle">${enc(p.ref)}</strong>
      <div class="row">${badge(p.mount?"安装孔":faceName(p.side))}${dnp?badge("DNP","dnp"):""}</div></div>
      <p class="partName">${val}</p>${note?`<p class="dnp">${note}</p>`:""}
      <dl><dt>封装</dt><dd class="mono" title="${enc(p.fp)}">${fp}</dd>
      <dt>功能组</dt><dd>${enc(p.group)}</dd>${p.lcsc?`<dt>立创编号</dt><dd class="mono">${enc(p.lcsc)}</dd>`:""}
      ${pos}${!p.mount?`<dt>角度 / 高</dt><dd class="mono">${p.angle}° / ${mm(p.body[2])} mm</dd>`:""}
      </dl>${p.notes?`<details><summary>装配备注</summary><p>${enc(p.notes)}</p></details>`:""}</div>`;
  if(!p.pins.length)return title+`<p class="empty">非金属化定位孔 · Ø${mm(p.pads[0].drill[0])} mm</p>`;
  return title+`<div class="subhead">焊盘连接 <span class="num muted">${p.pins.length}</span><small>点选查看同网</small></div>
    <div class="pincols"><span>编号</span><span>功能</span><span>网络</span></div>
    <div class="scroll pins">${p.pins.map((q,i)=>`<button class="pin" data-pin="${i}"
      aria-current="${q===view.pad}" title="${enc(q.fn)} · ${enc(q.net||"未连接")} · ${pair(q.xy)} mm">
      <span>${enc(q.pin)}</span><span class="signal cut">${enc(q.fn||"—")}</span>
      <code class="cut ${q.net?"":"nc"}">${enc(q.net||"未连接")}</code></button>`).join("")}</div>`;
}
function netInfo(){
  $("detailTitle").textContent="网络详情";$("locateText").textContent=view.pad?"定位焊盘":"显示本面";
  const list=board.nets.get(view.net),visible=list.filter(e=>padVisible(e.part,e.pad)).length;
  const p=view.part,q=view.pad;
  return `<div class="info netinfo"><div class="between"><div class="netTitle">${enc(view.net)}</div>${badge("同网")}</div>
    <p class="hint">共 ${list.length} 个焊盘 · ${faceName(view.face)}可见 ${visible} 个</p>__PATH_INFO__
    ${visible?"":'<button class="plain" data-action="other">翻到另一面查看 →</button>'}
    ${q?`<div class="pinline"><button data-action="part">${enc(p.ref)}.${enc(q.pin)} · ${enc(q.fn&&q.fn!==q.pin?q.fn:p.value)} ↗</button>
      <div class="mono">XY  ${pair(q.xy)} mm</div>${fitted(p)?"":'<span class="dnp">DNP · 仅保留焊盘</span>'}</div>`:""}
    </div><div class="subhead">同网焊盘<small>点选跨面定位</small></div>
    <div class="pincols netrow"><span>位号</span><span>编号</span><span>功能</span><span>装配面</span></div>
    <div class="scroll pins">${list.map(({part,pad},i)=>`<button data-land="${i}" class="pin netrow"
       aria-current="${pad===q}" title="${enc(part.value)} · ${pair(pad.xy)} mm">
       <code>${enc(part.ref)}</code><span>${enc(pad.pin)}</span><span class="signal cut">${enc(pad.fn||"—")}</span>
       <span class="mark">${fitted(part)?faceName(part.side):'<span class="dnp">DNP</span>'}</span></button>`).join("")}</div>`;
}

// Transform exactly once. Labels and pointer hit tests stay upright on both faces.
const sign=()=>view.face==="F"?1:-1;
const screen=([x,y])=>[width/2+(x-view.center[0])*scale*sign(),height/2+(y-view.center[1])*scale];
const world=([x,y])=>[view.center[0]+(x-width/2)/scale*sign(),view.center[1]+(y-height/2)/scale];
function schedule(){if(!frame)frame=requestAnimationFrame(paint)}
function resize(){
  const bounds=map.getBoundingClientRect();
  width=bounds.width;height=bounds.height;
  ratio=Math.min(3,window.devicePixelRatio||1);
  map.width=Math.max(1,Math.round(width*ratio));map.height=Math.max(1,Math.round(height*ratio));
  const gutter=Math.min(width,height)<420?36:60;
  baseScale=Math.max(.1,Math.min((width-gutter)/bw,(height-gutter)/bh));
  updateView();
}
function updateView(){
  view.zoom=clamp(view.zoom,1,48);scale=view.zoom*baseScale;
  view.center=view.center.map((n,i)=>{
    const half=(i?height:width)*.43/scale,range=Math.max(0,(i?bh:bw)/2-half);
    return clamp(n,mid[i]-range,mid[i]+range);
  });
  $("zoom").textContent=Math.round(view.zoom*100)+"%";
  $("minus").disabled=view.zoom<=1;$("plus").disabled=view.zoom>=48;
  clearHover();schedule();
}
function zoomAt(factor,local=[width/2,height/2],fixed=world(local)){
  view.zoom=clamp(view.zoom*factor,1,48);
  view.center=[fixed[0]-sign()*(local[0]-width/2)/(view.zoom*baseScale),
               fixed[1]-(local[1]-height/2)/(view.zoom*baseScale)];
  updateView();
}
function fitView(){view.center=mid.slice();view.zoom=1;updateView()}
function focusOn(part,pad=null){
  view.center=(pad||part).xy.slice();
  const box=pad?pad.size:part.body;
  const span=pad?Math.max(4,box[0]*4,box[1]*4):Math.max(8,Math.max(box[0],box[1])*2.25);
  view.zoom=Math.min(36,Math.min(width,height)/baseScale/span);
  updateView();
}
function frameNet(){
  const pins=board.nets.get(view.net).filter(e=>padVisible(e.part,e.pad)).map(e=>e.pad.xy);
  if(!pins.length){fitView();return}
  const x=pins.map(p=>p[0]),y=pins.map(p=>p[1]);
  const a=Math.min(...x),b=Math.max(...x),c=Math.min(...y),d=Math.max(...y);
  view.center=[(a+b)/2,(c+d)/2];
  view.zoom=Math.min(width/Math.max(12,b-a+12),height/Math.max(12,d-c+12))/baseScale;
  updateView();
}
function crosshair(part,pad){
  const [x,y]=screen((pad||part).xy);
  const dims=pad?pad.size:part.body;
  const w=Math.max(dims[0]*scale+9,17),h=Math.max(dims[1]*scale+9,17);
  const tick=Math.min(11,w*.32,h*.32);
  ctx.beginPath();
  for(const a of [-1,1])for(const b of [-1,1]){
    const px=x+a*w/2,py=y+b*h/2;
    ctx.moveTo(px-a*tick,py);ctx.lineTo(px,py);ctx.lineTo(px,py-b*tick);
  }
  ctx.strokeStyle="#071415";ctx.lineWidth=4;ctx.stroke();
  ctx.strokeStyle="#73f4ef";ctx.lineWidth=1.8;ctx.stroke();
  if(!pad&&dims[0]*scale>part.ref.length*8&&dims[1]*scale>15&&!part.mount)return;
  const tag=part.ref+(pad&&pad.pin?"."+pad.pin:"");
  ctx.font=`600 12px ${mono}`;
  const tw=ctx.measureText(tag).width+12,tx=clamp(x,tw/2+5,width-tw/2-5);
  const ty=clamp(y-h/2>29?y-h/2-15:y+h/2+15,15,height-16);
  ctx.fillStyle="#80e7e4";ctx.fill(rect([tx,ty],[tw,21],4));ctx.fillStyle="#122326";ctx.fillText(tag,tx,ty+.6);
}
function bodyShape(p,selected){
  if(p.mount)return;
  ctx.lineWidth=Math.max(.045,.92/scale);
  const fill=p.fabPaths.length===1&&p.fab[0].length>4?p.fabPaths[0]:p.bounds;
  if(!fitted(p)){
    ctx.strokeStyle="#ff9465";ctx.lineWidth=1.4/scale;ctx.setLineDash([4/scale,3/scale]);
    ctx.stroke(fill);ctx.setLineDash([]);return;
  }
  ctx.fillStyle=selected?"#164c50":p.ref.startsWith("C")?"#594f40":p.ref.startsWith("R")?"#283136":"#17252b";
  ctx.fill(fill);ctx.strokeStyle=selected?"#6bdddb":"#668482";ctx.stroke(fill);
  if(p.fabPaths.length!==1){
    ctx.strokeStyle=selected?"#76cfcb":"#75918c";ctx.lineWidth=Math.max(.035,.68/scale);
    for(const path of p.fabPaths)ctx.stroke(path);
  }
  if(p.pin1&&!p.thru&&Math.min(...p.body.slice(0,2))*scale>17&&/^(U|T|D|Y)/.test(p.ref)){
    const [cx,cy]=p.xy,[px,py]=p.pin1.xy;
    const dx=clamp(px-cx,-p.body[0]*.36,p.body[0]*.36),dy=clamp(py-cy,-p.body[1]*.35,p.body[1]*.35);
    ctx.beginPath();ctx.arc(cx+dx,cy+dy,Math.min(.26,Math.max(.085,1.35/scale)),0,Math.PI*2);
    ctx.fillStyle="#cbd9d3";ctx.fill();
  }
}
function drawPad(q,p){
  const on=view.net&&q.net===view.net;
  const active=q===view.pad,selected=p===view.part;
  if(q.pin){
    ctx.fillStyle=on?"#ffb957":active?"#72efef":q.drill?"#dbb26e":selected&&!view.net?"#8ed3cd":"#ccb38c";
    ctx.fill(q.shape);
    if(on){
      ctx.lineWidth=1.5/scale;ctx.strokeStyle="#ffc773";ctx.stroke(q.shape);
      const min=Math.min(...q.size)*scale;
      if(min<4){
        ctx.beginPath();ctx.arc(...q.xy,3.1/scale,0,Math.PI*2);
        ctx.fillStyle="#ffbe5d";ctx.fill();
      }
    }
  }
  if(q.bore){
    ctx.fillStyle="#0f151a";ctx.fill(q.bore);
    if(!q.pin){ctx.strokeStyle="#78908d";ctx.lineWidth=.9/scale;ctx.stroke(q.bore)}
  }
}
function label(p){
  const [x,y]=screen(p.xy),w=p.body[0]*scale,h=p.body[1]*scale;
  const selected=view.part===p,activeNet=!!view.net;
  if(!fitted(p)){
    const txt=p.ref+" · DNP",ty=y-(h/2+10);
    ctx.font=`600 10px ${mono}`;
    ctx.fillStyle="#33231bf5";ctx.fill(rect([x,ty],[ctx.measureText(txt).width+9,16],4));
    ctx.fillStyle="#ffa477";ctx.fillText(txt,x,ty+.5);return;
  }
  if(!view.labels&&!selected)return;
  if(p.mount){
    if(scale>5){ctx.font=`500 10px ${mono}`;ctx.fillStyle="#a9c5be";ctx.fillText(p.ref,x,y+h/2+8)}
    return;
  }
  const tall=h>w*1.32;
  const across=tall?h:w,high=tall?w:h;
  let fontSize=Math.min(16,Math.floor((across-4)/(.66*p.ref.length)),Math.floor(high*.61));
  if(p.thru&&p.pins.length>4){
    // Keep text off the connector lands, including a single-row socket.
    if(Math.max(w,h)<36)return;
    const tag=p.ref,edge=p.ref==="J10"||p.ref==="J3"||p.ref==="J2"||p.ref==="J8"?-1:1;
    ctx.font=`600 10px ${mono}`;
    const pod=p.fp.startsWith("__POD__");
    if(pod&&Math.min(h,w)<30&&!selected)return;
    const toward=pod ? .265 : (.5+9/Math.min(w,h));
    const tx=tall?x+edge*sign()*w*toward:x,ty=tall?y:y+edge*h*toward;
    ctx.save();ctx.translate(tx,ty);if(tall)ctx.rotate(-Math.PI/2);
    ctx.fillStyle="#172829";ctx.fill(rect([0,0],[ctx.measureText(tag).width+7,14],3));
    ctx.fillStyle=selected?"#80eeea":"#c4d9d3";ctx.fillText(tag,0,.6);ctx.restore();return;
  }
  if(fontSize<9)return;
  ctx.save();ctx.translate(x,y);
  if(tall)ctx.rotate(-Math.PI/2);
  ctx.font=`600 ${fontSize}px ${mono}`;
  const second=high>45&&p.value.length*6.3+8<across;
  const line=second?-7:0;
  ctx.fillStyle="#142226f2";ctx.fill(rect([0,line],[ctx.measureText(p.ref).width+5,fontSize+3],2));
  ctx.fillStyle=selected?"#83f5ed":activeNet?"#a1b4b1":"#e0eeea";ctx.fillText(p.ref,0,line+.5);
  if(second){
    ctx.font=`500 10px ${mono}`;ctx.fillStyle="#17282bf0";
    ctx.fill(rect([0,10],[ctx.measureText(p.value).width+6,13],2));
    ctx.fillStyle=selected?"#c4fbf5":"#afc4bf";ctx.fillText(p.value,0,10.5);
  }
  ctx.restore();
}
function axes(){
  const [x0,y0]=screen([ox,oy]),[x1,y1]=screen([ox+bw,oy+bh]);
  const left=Math.min(x0,x1),upper=Math.max(y0,17),margin=Math.max(left,22);
  ctx.fillStyle="#101519dd";
  if(y0<17)ctx.fillRect(0,0,width,17);
  if(left<22)ctx.fillRect(0,0,22,height);
  ctx.font=`10px ${mono}`;ctx.fillStyle="#a2b1bc";ctx.lineWidth=1;ctx.strokeStyle="#52636a";
  const step=scale>=58?1:scale>=20?5:scale<4?20:10;
  ctx.beginPath();
  for(let v=step;v<=Math.max(ox+bw,oy+bh);v+=step){
    const [x,y]=screen([v,v]);
    if(x>margin+13&&x<width-10&&x<Math.max(x0,x1)){
      ctx.moveTo(x,upper-4);ctx.lineTo(x,upper-1);ctx.fillText(v,x,upper-11);
    }
    if(y>upper+11&&y<height-7&&y<y1){
      ctx.moveTo(margin-4,y);ctx.lineTo(margin-1,y);ctx.fillText(v,margin-13,y);
    }
  }
  ctx.stroke();
}
function paint(){
  frame=0;
  if(!board||!width||!height)return;
  ctx.setTransform(map.width/width,0,0,map.height/height,0,0);ctx.clearRect(0,0,width,height);
  ctx.textAlign="center";ctx.textBaseline="middle";ctx.lineJoin="round";
  const center=screen([0,0]);
  ctx.save();ctx.translate(...center);ctx.scale(scale*sign(),scale);
  ctx.fillStyle="#103430";ctx.fill(board.outline);ctx.strokeStyle="#42665f";
  ctx.lineWidth=1.4/scale;ctx.stroke(board.outline);
  ctx.save();ctx.clip(board.outline);
  const visible=board.parts.filter(p=>{
    if(p.side!==view.face&&!p.thru)return false;
    return Math.abs(p.xy[0]-view.center[0])<width/scale/2+p.body[0]/2+4&&
           Math.abs(p.xy[1]-view.center[1])<height/scale/2+p.body[1]/2+4;
  });
  for(const p of visible){
    const selected=view.part===p;
    ctx.globalAlpha=view.net&&!selected ? .5 : 1;
    if(p.side===view.face||(!fitted(p)&&p.thru))bodyShape(p,selected);
    for(const q of p.pads)if(padVisible(p,q)&&(!view.net||view.net!==q.net))drawPad(q,p);
  }
  ctx.globalAlpha=1;
  if(view.net)for(const {part,pad} of board.nets.get(view.net))if(padVisible(part,pad))drawPad(pad,part);
  if(hover){
    ctx.strokeStyle="#bdeee5";ctx.lineWidth=1.4/scale;ctx.stroke(hover.pad?.shape||hover.part.bounds);
  }
  ctx.restore();ctx.restore();
  for(const p of visible){
    if((p.side===view.face||p.thru)&&p!==view.part)label(p);
  }
  if(view.part&&visible.includes(view.part)&&(view.part.side===view.face||view.part.thru))label(view.part);
  if(view.labels&&scale>14){
    for(const p of visible)for(const q of p.pins){
      if(!padVisible(p,q))continue;
      const area=q.drill||q.size,w=area[0]*scale,h=area[1]*scale;
      if(Math.min(w,h)<11||Math.max(w,h)<q.pin.length*6.3+4)continue;
      ctx.save();ctx.translate(...screen(q.xy));if(h>w)ctx.rotate(-Math.PI/2);
      ctx.font=`600 10px ${mono}`;ctx.fillStyle=q.drill?"#e5ebee":"#101a1d";
      ctx.fillText(q.pin,0,0);ctx.restore();
    }
  }
  axes();
  const p=view.part;
  if(p&&visible.includes(p)&&(p.side===view.face||p.mount||view.pad?.drill))crosshair(p,view.pad);
}
function hit(xy){
  const [x,y]=xy;
  let body=null;
  for(const part of board.parts){
    const [cx,cy]=part.xy;
    if(part.side!==view.face&&!part.thru)continue;
    if(Math.abs(x-cx)>part.body[0]/2+4||Math.abs(y-cy)>part.body[1]/2+4)continue;
    for(const pad of part.pads){
      if(!padVisible(part,pad))continue;
      if(hitCtx.isPointInPath(pad.shape,x,y))return {part,pad};
    }
    if(part.side===view.face&&hitCtx.isPointInPath(part.bounds,x,y))body={part,pad:null};
  }
  return body;
}
function coords(xy){
  $("coords").textContent=`X ${xy[0].toFixed(2)}  Y ${xy[1].toFixed(2)} mm`;
}
function clearHover(){
  $("hover").hidden=true;hover=null;map.style.cursor="grab";coords(view.pad?.xy||view.part?.xy||view.center);
}
function hoverAt(pos){
  const xy=world(pos);coords(xy);
  const item=hit(xy),tip=$("hover");
  if(item?.part===hover?.part&&item?.pad===hover?.pad){
    if(!item)return;
  }else{
    hover=item;map.style.cursor=item?"pointer":"grab";tip.hidden=!item;schedule();
    if(!item)return;
    const {part,pad}=item;
    tip.innerHTML=`<b>${enc(part.ref)}${pad?.pin?"."+enc(pad.pin):""}</b> ${enc(part.value)}
      ${fitted(part)?"":'<span> DNP</span>'}${pad?.pin?`<br>${enc(pad.fn)} <span>${enc(pad.net||"未连接")}</span>`:""}`;
  }
  tip.style.left=clamp(pos[0]+14,6,width-tip.offsetWidth-6)+"px";
  tip.style.top=(pos[1]+tip.offsetHeight+22>height?pos[1]-tip.offsetHeight-14:pos[1]+14)+"px";
}

function action(parent,key,func){
  $(parent).addEventListener("click",e=>{
    const b=e.target.closest(`button[data-${key}]`);
    if(b)func(b.dataset[key]);
  });
}
action("skus","sku",sku=>{
  if(view.sku===sku)return;
  view.sku=sku;
  if(view.sheet==="base")refresh();else loadBoard();
});
action("boards","board",sheet=>{if(view.sheet!==sheet){view.sheet=sheet;loadBoard()}});
action("faces","face",changeFace);
action("tabs","panel",showPanel);
action("kinds","kind",kind=>{view.kind=kind;search(false)});
action("scopes","scope",scope=>{view.scope=scope;search(false)});
action("detail","pin",index=>{
  const p=view.part,q=p.pins[+index];
  if(q.net)chooseNet(q.net,p,q,false);else choosePart(p,true,q);
});
action("detail","land",index=>{
  const e=board.nets.get(view.net)[+index];
  chooseNet(view.net,e.part,e.pad,true);
});
action("detail","action",a=>{
  if(a==="part")choosePart(view.part,false,view.pad);
  if(a==="other"){changeFace(view.face==="F"?"B":"F");frameNet()}
});
$("results").addEventListener("click",event=>{
  const button=event.target.closest(".entry");
  if(button)searchItems[Array.prototype.indexOf.call($("results").children,button)]();
});
$("results").addEventListener("keydown",event=>{
  if(!["ArrowUp","ArrowDown"].includes(event.key))return;
  event.preventDefault();
  const el=event.target.closest(".entry");
  if(!el)return;
  if(event.key==="ArrowDown")el?.nextElementSibling?.focus();
  else (el?.previousElementSibling||$("query")).focus();
});
$("detail").addEventListener("keydown",event=>{
  const row=event.target.closest(".pin");
  if(!row||!["ArrowUp","ArrowDown"].includes(event.key))return;
  event.preventDefault();
  const next=event.key==="ArrowDown"?row.nextElementSibling:row.previousElementSibling;
  if(next){row.tabIndex=-1;next.tabIndex=0;next.focus()}
});
$("query").oninput=()=>search(true);
$("query").onkeydown=event=>{
  if(event.isComposing)return;
  if(event.key==="ArrowDown"||event.key==="Enter"){
    event.preventDefault();
    if(event.key==="Enter"){if(searchItems.length){$("query").blur();searchItems[0]()}}
    else $("results").querySelector(".entry")?.focus();
  }
};
$("clear").onclick=()=>{$("query").value="";search(false);$("query").focus()};
$("fit").onclick=$("zoom").onclick=fitView;
$("plus").onclick=()=>zoomAt(1.5);$("minus").onclick=()=>zoomAt(1/1.5);
$("locate").onclick=locate;
$("labels").onclick=()=>{view.labels=!view.labels;$("labels").setAttribute("aria-pressed",view.labels);schedule()};
$("help").onclick=()=>$("guide").showModal();$("dismiss").onclick=()=>$("guide").close();
const pointers=new Map();
let down=null,pinch=null;
function local(e){
  const b=map.getBoundingClientRect();
  return [e.clientX-b.left,e.clientY-b.top];
}
function pairState(){
  const [a,b]=pointers.values();
  return {center:a.map((n,i)=>(n+b[i])/2),span:Math.max(1,Math.hypot(a[0]-b[0],a[1]-b[1]))};
}
map.addEventListener("wheel",e=>{
  e.preventDefault();
  const delta=e.deltaY*(e.deltaMode===1?17:e.deltaMode===2?height:1);
  zoomAt(Math.exp(clamp(-delta*(e.ctrlKey ? .011 : .0028),-.6,.6)),local(e));
},{passive:false});
map.onpointerdown=e=>{
  if(e.button!==0||pointers.size>=2)return;
  const pos=local(e);
  map.setPointerCapture(e.pointerId);pointers.set(e.pointerId,pos);clearHover();
  if(pointers.size===2){pinch=pairState();down=null}
  else down={start:pos,fixed:world(pos),moved:false};
  map.style.cursor="grabbing";schedule();
};
map.onpointermove=e=>{
  const pos=local(e);
  if(!pointers.has(e.pointerId)){
    if(!pointers.size&&e.pointerType!=="touch")hoverAt(pos);
    return;
  }
  pointers.set(e.pointerId,pos);
  if(pinch&&pointers.size===2){
    const next=pairState();
    zoomAt(next.span/pinch.span,next.center,world(pinch.center));pinch=next;
  }else if(down){
    if(Math.hypot(pos[0]-down.start[0],pos[1]-down.start[1])>4)down.moved=true;
    if(down.moved)zoomAt(1,pos,down.fixed);
  }
  map.style.cursor="grabbing";coords(world(pos));
};
function release(e){
  if(!pointers.has(e.pointerId))return;
  const pos=local(e),selected=down&&!down.moved&&e.type==="pointerup"?hit(world(pos)):null;
  pointers.delete(e.pointerId);pinch=null;down=null;
  if(pointers.size){
    const remaining=pointers.values().next().value;
    down={start:remaining,fixed:world(remaining),moved:true};
  }else map.style.cursor="grab";
  if(selected){
    const {part,pad}=selected;
    if(pad?.net)chooseNet(pad.net,part,pad,false);else choosePart(part,false,pad);
    coords(pad?.xy||part.xy);
  }
}
map.onpointerup=map.onpointercancel=map.onlostpointercapture=release;
map.onpointerleave=()=>{if(!pointers.size){clearHover();schedule()}};
map.ondblclick=e=>{
  const pos=local(e),item=hit(world(pos));
  if(item)focusOn(item.part,item.pad);
  else zoomAt(2,pos);
};
document.addEventListener("keydown",event=>{
  if(event.isComposing||event.ctrlKey||event.altKey||event.metaKey||$("guide").open)return;
  const key=event.key.toLowerCase();
  if(event.target===$("query")){
    if(key==="escape"){
      if($("query").value)$("clear").click();else $("query").blur();
    }
    return;
  }
  if(key==="/"){event.preventDefault();showPanel("search");$("query").focus();$("query").select()}
  else if(key==="f")changeFace(view.face==="F"?"B":"F");
  else if(key==="l")$("labels").click();
  else if(key==="0")fitView();
  else if(key==="+"||key==="=")zoomAt(1.5);
  else if(key==="-")zoomAt(1/1.5);
  else if(key==="?")$("help").click();
  else if(key==="escape"){
    if(view.net&&view.part)choosePart(view.part,false,view.pad);
    else if(view.net){view.net=null;inspect();updateCurrent();schedule()}
    else if($("query").value){$("query").value="";search(false)}
  }else if(event.target===map&&key.startsWith("arrow")){
    event.preventDefault();
    const x=(key==="arrowright")-(key==="arrowleft"),y=(key==="arrowdown")-(key==="arrowup");
    view.center[0]+=x*sign()*48/scale;view.center[1]+=y*48/scale;updateView();
  }
});
$("revision").textContent=DATA.revision;$("dims").textContent=`${bw} × ${bh} mm`;
resize();loadBoard();new ResizeObserver(resize).observe($("viewport"));__LOCATOR__
</script>
</body>
</html>
"""

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=HW / "output",
                        help="directory holding base/, core/ and io/ snapshots")
    family = parser.add_mutually_exclusive_group()
    family.add_argument("--g2", action="store_true", help="Read g2/base.kicad_pcb and write the G2 locator")
    family.add_argument("--g2s", action="store_true", help="Read g2s/base.kicad_pcb and write the G2S locator")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    default = "output/g2/assembly.html" if args.g2 else "output/g2s/assembly.html" if args.g2s else "output/assembly.html"
    generate(args.source, args.out or HW / default, g2=args.g2, g2s=args.source / "g2s" if args.g2s else None)
