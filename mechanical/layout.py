#!/usr/bin/env python3
"""Cross-check fitted ECAD placement bodies against both G1 nominal solids.

The loader is pure Python so the rendering code consumes the same rows. The
mechanical test imports CadQuery lazily and uses the actual untriangulated model.
"""
from dataclasses import dataclass
from pathlib import Path
from itertools import combinations
from collections import Counter
from math import sqrt, hypot
import argparse
import csv
import hashlib
import json
import re

HERE=Path(__file__).resolve().parent
DATA=HERE.parent/"hardware"/"output"
OUT=HERE/"output"
D=json.loads((HERE/"interface.json").read_text())
PCB=D["pcbs"];EDGE=D["edge"];CORE=D["core"];IO=D["io"]
SW=CORE["stop"]
EPS=1e-4
def source(board):
    return DATA/board.lower()/"placement.csv"

@dataclass(frozen=True)
class Component:
    board: str
    ref: str
    value: str
    fp: str
    side: str
    x: float
    y: float
    z: float
    w: float
    d: float
    h: float
    angle: float
    ax: float
    ay: float

    @property
    def tag(self):return self.board+"/"+self.ref
    @property
    def size(self):
        if abs(self.angle%90)>EPS:raise ValueError(f"Non-orthogonal component {self.tag}")
        return (self.d,self.w) if int(round(self.angle/90))%2 else (self.w,self.d)
    @property
    def limits(self):
        w,d=self.size
        return ((self.x-w/2,self.x+w/2),(self.y-d/2,self.y+d/2),(self.z,self.z+self.h))
    @property
    def identifier(self):
        k=self.fp.split(":")[-1]
        return k[:-2] if k in ("F24_B","JR28_B") else k
    @property
    def cad(self):
        return self.identifier in ("M25","F24","JR28","Socket_1x10",SW["part"],
                                    CORE["usb"]["part"]) or self.identifier.startswith("E28_")
    def coords(self):
        return (self.x,self.y,self.z)

def rows(board,variant):
    selection="F24" if variant=="IO" else "JR28"
    with source(board).open(newline="") as f:
        for row in csv.DictReader(f):
            if row["fitted"].lower() in ("0","no","false","dnp"):continue
            if board=="base" and row["footprint"] in ("G1:F24","G1:JR28") and row["value"]!=selection:continue
            yield Component(board,row["ref"],row["value"],row["footprint"],row["side"],
                     *(float(row[k]) for k in ("x_mm","y_mm","z_mm","width_mm","depth_mm",
                                            "height_mm","rot_deg","anchor_x_mm","anchor_y_mm")))

def board_profile(board,issues):
    """Independent comparison with the as-placed Edge.Cuts, drills and slots."""
    text=(DATA/board/(board+".kicad_pcb")).read_text()
    expected_size=PCB["base" if board=="base" else "upper"]["thickness"]
    thickness=float(re.search(r"\(general\s+\(thickness ([^)]+)\)",text).group(1))
    if abs(thickness-expected_size)>EPS:issues.append(["thickness",board,thickness])
    x,y=PCB["xy"];w,h=PCB["size"];r=PCB["corner_r"]
    def key(coords):
        # Order of drawing an arc may differ. Compare both endpoints and mid.
        return tuple(sorted(tuple(round(v,4) for v in xy) for xy in coords))
    expected=set();actual=set()
    for sx in (-1,1):
        a=x if sx==1 else x+w
        expected.add(key([(a,y+r),(a,y+h-r)]))
        for sy in (-1,1):
            b=y if sy==1 else y+h
            mid=r-r/sqrt(2)
            expected.add(key([(a,b+sy*r),(a+sx*mid,b+sy*mid),(a+sx*r,b)]))
    for b in (y,y+h):expected.add(key([(x+r,b),(x+w-r,b)]))
    curves=re.findall(r"\n\t\(gr_(?:line|arc|rect|poly|circle).*?\n\t\)",text,re.S)
    for section in curves:
        if '(layer "Edge.Cuts")' not in section:continue
        actual.add(key([list(map(float,t.split())) for t in re.findall(r"\((?:start|end|mid) ([^)]+)\)",section)]))
    if expected!=actual:issues.append(["Edge.Cuts",board,sorted(expected-actual),sorted(actual-expected)])
    through=0;mounts=0;usb_holes=0
    for f in text.split('\n\t(footprint "')[1:]:
        f=f.split("\n\t)\n",1)[0]
        name=f.split('"',1)[0].split(":")[-1]
        keyname="E28" if name.startswith("E28_") else ("J10" if name=="Socket_1x10" else name.removesuffix("_B"))
        if name not in ("M25",CORE["usb"]["part"]) and keyname not in ("F24","JR28","E28","J10"):continue
        drilled=[]
        for p in f.split('\n\t\t(pad "')[1:]:
            p=p.split("\n\t\t)\n",1)[0]
            match=re.search(r"\(drill (?:oval )?([^)]+)\)",p)
            if match is None:continue
            offset=list(map(float,re.search(r"\(at ([^)]+)\)",p).group(1).split()))[:2]
            drill=list(map(float,match.group(1).split()))
            drilled.append([*offset,*drill])
            if keyname in ("F24","JR28","E28","J10"):
                d,land,_=PCB["through"][keyname]
                size=list(map(float,re.search(r"\(size ([^)]+)\)",p).group(1).split()))
                if drill!=[d] or size!=[land,land]:issues.append(["PTH dimensions",board,name,offset,drill,size])
                through+=1
        if name=="M25":
            mounts+=1
            if drilled!=[[0,0,PCB["hole_d"]]]:issues.append(["M2.5 drill",board,drilled])
        if name==CORE["usb"]["part"]:
            usb_holes+=len(drilled)
            spec=CORE["usb"]
            if sorted(drilled)!=sorted(spec["posts"]+spec["shield_slots"]):
                issues.append(["USB shell holes",board,drilled])
    if mounts!=len(PCB["mounts"]) or usb_holes!=(16 if board=="core" else 0):
        issues.append(["mechanical hole count",board,mounts,usb_holes])
    return {"edge_curves":len(actual),"pcb_thickness_mm":thickness,"mounts":mounts,
            "plated_drills_including_alternate":through,"usb_stake_slots_and_posts":usb_holes}

def alignment(load,variant,issues):
    """Compare fixed footprint origins, side, top/bottom datum and lens counts."""
    def check(tag,actual,expected):
        if len(actual)!=len(expected) or not all(abs(a-b)<EPS for a,b in zip(actual,expected)):
            issues.append(["datum",tag,actual,expected])
    perboard={}
    for p in load:
        b=PCB["base" if p.board=="base" else "upper"]
        plane=b["z"]+(b["thickness"] if p.side=="F" else -p.h)
        check(p.tag+" z",[p.z],[plane])
        seen=perboard.setdefault(p.board,[])
        seen.append(p)
        name=p.identifier
        if name.startswith("E28_"):
            check(p.tag+" E28 pin 1",[p.ax,p.ay,p.h,p.angle],[*EDGE[name[-1]]["pad1"],8.9,0])
        elif name=="M25":
            check(p.tag+" mount",[p.ax,p.ay],PCB["mounts"][int(p.ref[1:])-1])
        elif name in ("F24","JR28"):
            base=p.board=="base"
            if p.side!=("F" if base else "B"):issues.append(["wrong slot side",p.tag])
            check(p.tag+" "+name,[p.ax,p.ay,p.h,p.angle],[*D["slots"][name]["center"],7 if base else 5,0])
        elif name==SW["part"]:
            check(p.tag+" switch",[p.ax,p.ay,p.h],[*SW["center"],SW["total_h"]])
        elif name==CORE["usb"]["part"]:
            k=CORE["usb"]
            check(p.tag+" USB",[p.ax,p.ay,p.h,p.angle],[*k["host" if p.ref=="J1" else "power"],k["body"][2],0])
        elif name=="Socket_1x10":
            k=IO["header"]
            check(p.tag+" socket",[p.ax,p.ay,p.w,p.d,p.h,p.angle],[*k["center"],*k["body"],0])
    for board,items in perboard.items():
        names=Counter(p.identifier for p in items)
        required=["M25"]*4+["F24" if variant=="IO" else "JR28"]
        other="JR28" if variant=="IO" else "F24"
        if names[other]:issues.append(["wrong slot installed",board,other])
        if board=="base":required.extend("E28_"+s for s in "NESW")
        if board=="core":required.extend([SW["part"],CORE["usb"]["part"],CORE["usb"]["part"]])
        if board=="io":required.append("Socket_1x10")
        for k,n in Counter(required).items():
            if names[k]!=n:issues.append(["wrong fit count",board,k,names[k],n])
        if board=="base":continue
        l=IO["guide_leds"]
        points=([(l["first_x"]+i*l["pitch"],y) for y in l["rows_y"] for i in range(l["columns"])]
                if board=="io" else [CORE["status"][s] for s in "NESW"])
        for index,(x,y) in enumerate(points):
            leds=[p for p in items if p.fp.startswith("LED_") and p.side=="F" and hypot(p.x-x,p.y-y)<.015]
            # A mirror or swapped strip still fills every lens. Require the
            # actual designator reached by that bit in check_interfaces.py.
            ref="D"+str(100+10*(index//8)+index%8 if board=="io" else index+1)
            if len(leds)!=1 or leds[0].ref!=ref:
                issues.append(["LED datum",x,y,ref,[p.ref for p in leds]])

def verify(variant,available):
    from geometry import model,box,cz,S,MOUNTS,H,FLOOR,U0,U1,B0,B1,L0,POCKET_FLOOR
    from verify import overlap,bb,volume_intersection,V_EPS
    from components import pad_map
    full=[];provenance={};issues=[];counts=Counter()
    for board in ("base",variant.lower()):
        if not source(board).exists():
            if available:continue
            raise FileNotFoundError(source(board))
        items=list(rows(board,variant));full.extend(items)
        placed=pad_map(board)
        holes=0
        for part in items:
            anchor,pads=placed[part.ref]
            if hypot(part.ax-anchor[0],part.ay-anchor[1])>.015:
                issues.append(["placement_vs_pcb",part.tag,anchor,[part.ax,part.ay]])
            k=part.identifier
            expected=[]
            if k in ("F24","JR28"):
                cfg=D["slots"][k];a,b=cfg["pin1"]
                expected=[(a+(i//2)*cfg["pitch"],b+(i%2)*cfg["pitch"]) for i in range(2*cfg["nx"])]
            elif k.startswith("E28_"):
                t=k[-1]
                for row in ("pad1","pad15"):
                    a,b=EDGE[t][row]
                    expected.extend((a+i*EDGE["pitch"],b) if t in "NS" else (a,b+i*EDGE["pitch"])
                                    for i in range(EDGE["columns"]))
            elif k=="Socket_1x10":
                cfg=IO["header"];a,b=cfg["center"]
                expected=[(a+(i-(cfg["count"]-1)/2)*cfg["pitch"],b) for i in range(cfg["count"])]
            if expected:
                actual={pin:(x,y) for pin,kind,shape,x,y,w,d in pads if kind=="thru_hole"}
                for n,(x,y) in enumerate(expected,1):
                    q=actual.get(str(n))
                    if not q or hypot(x-q[0],y-q[1])>.005:
                        issues.append(["through_hole_xy",part.tag,n,q,[x,y]])
                    holes+=1
                if len(expected)!=len(actual):issues.append(["through_hole_count",part.tag,len(actual),len(expected)])
        provenance[board]={"sha256":hashlib.sha256(source(board).read_bytes()).hexdigest(),
             "kicad_sha256":hashlib.sha256((DATA/board/(board+".kicad_pcb")).read_bytes()).hexdigest(),
             "board_profile":board_profile(board,issues),
             "numbered_interface_holes_compared":holes,
             "fitted_rows":len(items),"modeled_in_cad":sum(p.cad for p in items),
             "envelopes":sum(not p.cad for p in items),"front":sum(p.side=="F" for p in items)}
    if not full:return {}
    alignment(full,variant,issues)
    physical=[p for p in full if not p.cad]
    bodies=[(p,p.limits) for p in physical]
    for (a,ab),(b,bc) in combinations(bodies,2):
        counts["component_pairs"]+=1
        if not overlap(ab,bc):continue
        volume=1.
        for (u,v),(x,y) in zip(ab,bc):volume*=min(v,y)-max(u,x)
        if volume>V_EPS:issues.append(["component",a.tag,b.tag,round(volume,6)])
    # Shell and PCB are continuous away from mounting holes. Check package bodies
    # analytically against the floor/walls/board surfaces, then narrow-phase test
    # the local hardware. Countersinks and light guides remain actual OCC solids.
    parts=model(variant)
    obstacles=[]
    for p in parts:
        if p.tag=="01_shell" or p.scope=="pcb" or p.assembly=="tray":continue
        for s in p.geom.Solids():obstacles.append((p.tag,s,bb(s)))
    distances={}
    def gap(name,x,p):
        if name not in distances or distances[name][0]>x:
            distances[name]=[round(x,5),p.tag]
        if x < -EPS:issues.append(["negative gap",name,p.tag,round(x,5)])
    for p,b in bodies:
        (x,X),(y,Y),(z,Z)=b
        if not p.h>0 or min(p.size)<=0:issues.append(["dimensions",p.tag]);continue
        gap("wall_axis",min(x,y,S-X,S-Y)-H["wall"],p)
        # Signed distance to the inside of the rounded shell.
        r=D["grid"]["outer_corner_r"]
        dx=max(0,r-x,X-S+r);dy=max(0,r-y,Y-S+r)
        gap("shell_corner",r-H["wall"]-hypot(dx,dy),p)
        if p.board=="base":
            if p.side=="B":gap("base_to_floor",z-FLOOR,p)
            else:gap("base_to_upper_laminate",U0-Z,p)
        elif p.side=="F":gap("upper_to_panel",L0-Z,p)
        else:gap("upper_to_base_laminate",z-B1,p)
        body=None
        for name,solid,limits in obstacles:
            if not overlap(b,limits):continue
            if body is None:body=box(*p.coords(),*p.size,p.h)
            counts["cad_boolean_tests"]+=1
            vol=volume_intersection(solid,body)
            if vol>V_EPS:issues.append(["mechanism",p.tag,name,round(vol,6)])
        for u,v in MOUNTS:
            radial=hypot(max(0,x-u,u-X),max(0,y-v,v-Y))
            gap("installed_pillar",radial-H["spacer_d"]/2,p)
            if p.side=="F":
                gap("assembly_driver_from_above",radial-4.,p)
    print(variant,provenance,"clearances",distances,"issues",issues[:15],flush=True)
    return {"fitted":provenance,"checks":dict(counts),"minimum_mm_and_reference":distances,
            "issues":issues,"ok":not issues}
def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--available",action="store_true",help="Inspect partial placement files without writing release evidence.")
    opts=ap.parse_args()
    data={v:verify(v,opts.available) for v in ("CORE","IO") if not opts.available or source(v).exists()}
    ok=len(data)==2 and all(x.get("ok") for x in data.values())
    if not opts.available:
        data["description"]="ECAD fitted package boxes in assembly coordinates vs. mechanical CAD, plus component box pairs. Common board selected per mating variant. Axial driver checks assume lid removed. No routing or physical sample certification."
        data["script_hashes"]={n:hashlib.sha256((HERE/n).read_bytes()).hexdigest()
                                  for n in ("layout.py","components.py","interface.json","geometry.py","verify.py")}
        data["nominal_fit_ok"]=ok
        (OUT/"placement-check.json").write_text(json.dumps(data,indent=2,ensure_ascii=False)+"\n")
        if not ok:raise SystemExit("Component clearance failure")
if __name__=="__main__":main()
