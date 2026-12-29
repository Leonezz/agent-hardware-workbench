"""G1 — solid model in mm. Design coordinates are top-view, Y towards the operator.
All STEP, STL and Blender exports use the corresponding right-handed (X, -Y, Z).
Run through build.py. Nominal mating volumes represent parts to procure or prototype.
"""
from dataclasses import dataclass
from functools import cache
from pathlib import Path
import json
import math
import csv
import cadquery as cq

HERE = Path(__file__).resolve().parent
D = json.loads((HERE / "interface.json").read_text())
G, H, P, J, E, C, I = (D[k] for k in ("grid", "housing", "pcbs", "slots", "edge", "core", "io"))
S, HGT = G["body"], G["height"]
MID = S / 2
R = G["outer_corner_r"]
BASE, UPPER = P["base"], P["upper"]
B0, B1 = BASE["z"], BASE["z"] + BASE["thickness"]
U0, U1 = UPPER["z"], UPPER["z"] + UPPER["thickness"]
L0 = HGT - H["cover_thickness"]
WALL_TOP = L0 - H["gasket"]
FLOOR = H["foot"] + H["bottom_thickness"]
MOUNTS = P["mounts"]
SIDES = "NESW"
BB = I["breadboard"]
BOARD_SEAT = HGT - BB["size"][2] - 0.15
POCKET_FLOOR = BOARD_SEAT - 1.45
EPS = 0.001

# Part geometry may be shared across configurations. "assembly" is the removal stage.
@dataclass
class Part:
    tag: str
    geom: cq.Shape
    material: str
    assembly: str
    make: bool = False
    scope: str = "mechanism"

def box(cx, cy, z, width, depth, height, radius=0.0, along_y=False,
        upper=0.0, lower=0.0):
    """Rounded XY or XZ end face, referenced from the bottom face."""
    o = cq.Workplane("XY").box(width, depth, height)
    if radius:
        o = o.edges("|Y" if along_y else "|Z").fillet(radius)
    if upper:
        o = o.faces(">Z").edges().chamfer(upper)
    if lower:
        o = o.faces("<Z").edges().chamfer(lower)
    return o.val().translate((cx, cy, z + height/2))

def cz(x, y, z, d, length):
    return cq.Solid.makeCylinder(d/2, length, (x, y, z))

def cy(x, y0, y1, z, d):
    return cq.Solid.makeCylinder(d/2, y1-y0, (x, y0, z), (0, 1, 0))

def joined(shapes):
    """Keep an assembly of separate parts, no union of the individual solids."""
    shapes = list(shapes)
    return cq.Compound.makeCompound(shapes) if len(shapes) != 1 else shapes[0]

def remove(part, cutters):
    cutters = list(cutters)
    return part.cut(joined(cutters)) if cutters else part

def edge_at(obj, face):
    """Place local edge (x=tangent, y=inward) preserving *global* pin order."""
    if face == "N":
        return obj.translate((MID, 0, 0))
    if face == "S":
        return obj.mirror("XZ").translate((MID, S, 0))
    if face == "E":
        return obj.rotate((0,0,0), (0,0,1), 90).translate((S, MID, 0))
    if face == "W":
        return obj.mirror("XZ").rotate((0,0,0), (0,0,1), 90).translate((0, MID, 0))
    raise ValueError(face)

def land_positions(count):
    return [(i - (count-1)/2)*E["pitch"] for i in range(count)]

def interface_points(face):
    for index in range(2 * E["columns"]):
        row, col = divmod(index, E["columns"])
        t = land_positions(E["columns"])[col]
        yield index + 1, t, E["rows_z"][row]

def guide_positions(face):
    z = E[face]["center"][2]
    for t, dz, d in E["guides"]:
        yield t, z + dz*E["guide_z_sign"][face], d

def footprints(variant,level):
    """Every land is specified in global X/Y, including the upper-side THT view."""
    for name in ("F24","JR28"):
        cfg=J[name]
        if level=="upper" and cfg["variant"]!=variant:
            continue
        for i in range(cfg["nx"]):
            for r in (0,1):
                yield (name, cfg["pin1"][0]+i*cfg["pitch"],cfg["pin1"][1]+r*cfg["pitch"])
    if level=="base":
        for face in SIDES:
            for key in ("pad1","pad15"):
                x,y=E[face][key]
                for col in range(E["columns"]):
                    dx,dy=(col*E["pitch"],0) if face in "NS" else (0,col*E["pitch"])
                    yield ("E28",x+dx,y+dy)
    if level=="upper" and variant=="IO":
        cfg=I["header"]
        for i in range(cfg["count"]):
            yield ("J10",cfg["center"][0]+(i-(cfg["count"]-1)/2)*cfg["pitch"],cfg["center"][1])

def through_parts(variant):
    selected="JR28" if variant=="CORE" else "F24"
    out=[]
    for level in ("base","upper"):
        parts={"base": [],"upper":[]}
        for tag,x,y in footprints(variant,level):
            if tag in ("F24","JR28") and tag != selected:
                continue
            side=P["through"][tag][2]
            layer=level if tag!="J10" else "base"
            # The socket header J10 is mounted on top. Upper mezzanine headers
            # are seated against the underside and all other headers face up.
            z=(B0 if level=="base" else U0)-P["through"]["tail"]*(layer=="base")
            h=(B1-B0 if level=="base" else U1-U0)+P["through"]["tail"]
            parts[layer].append(box(x,y,z,side,side,h))
        for load,items in parts.items():
            if items:
                out.append(Part(variant.lower()+"_"+level+"_pins_"+load,joined(items),"gold",level,scope="through"))
    return out

def pcb(z,variant="BASE"):

    w,d = P["size"]
    t = (BASE if z == B0 else UPPER)["thickness"]
    holes=[cz(x,y,z-.5,P["hole_d"],t+1) for x,y in MOUNTS]
    holes.extend(cz(x,y,z-.5,P["through"][tag][0],t+1)
                 for tag,x,y in footprints(variant,"base" if z==B0 else "upper"))
    if variant=="CORE" and z==U0:
        cfg=C["usb"]
        for x,y in [cfg["host"],cfg["power"]]:
            holes.extend(cz(x+dx,y+dy,z-.5,d,t+1) for dx,dy,d in cfg["posts"])
            for dx,dy,a,b in cfg["shield_slots"]:
                holes.append(cq.Workplane("XY").slot2D(a,b).extrude(t+1).val().translate((x+dx,y+dy,z-.5)))
    return remove(box(P["xy"][0]+w/2, P["xy"][1]+d/2,z,w,d,t,P["corner_r"]),holes)

def blank_cover():
    panel = box(MID, MID, L0, S, S, HGT-L0, R, upper=.45)
    bores = []
    for x,y in MOUNTS:
        # 90-degree countersink for M2.5, 0.10 below the face at nominal size.
        bores.append(cz(x,y,L0-1,2.90,4).fuse(cq.Solid.makeCone(1.45,2.90,1.45,(x,y,HGT-1.25))))
    return remove(panel, bores)

def light_points(variant):
    if variant=="CORE":
        for side in SIDES:
            x,y=C["status"][side]
            yield x,y,C["status"]["lens_d"]
    else:
        ll = I["guide_leds"]
        for y in ll["rows_y"]:
            for i in range(ll["columns"]):
                yield ll["first_x"]+i*ll["pitch"],y,ll["lens_d"]

def slot(variant):
    name = "JR28" if variant=="CORE" else "F24"
    s = J[name]
    x,y = s["center"]
    nc,p = s["nx"],s["pitch"]
    width = (nc-1)*p+5.2
    def body(z,h):
        # Twin mating shells and the asymmetric rib identify the polarized envelope.
        a = box(x,y,z,width,5.5,h,0.36)
        keyy = y+2.75 if variant=="CORE" else y-2.75
        return a.fuse(box(x-3,keyy,z,4.1,1.1,h,.19)).clean()
    z = B1 + 7.0
    return [
        Part(name+"_base",body(B1,z-B1),"pom","base",scope="envelope"),
        Part(name+"_card",body(z,U0-z),"connector","upper",scope="envelope")
    ]

@cache
def tray():
    wall=H["wall"]
    # Single open-top shell with integral pilot bosses. The blind holes are shown by
    # their minor diameter, with no helical thread geometry.
    outer=box(MID,MID,H["foot"], S,S,WALL_TOP-H["foot"],R,upper=.16,lower=.72)
    clear=box(MID,MID,FLOOR, S-2*wall,S-2*wall,HGT,R-wall)
    part=outer.cut(clear)
    for x,y in MOUNTS:
        part=part.fuse(cz(x,y,FLOOR,H["post_d"],B0-FLOOR))
    part=remove(part,(cz(x,y,H["foot"]+.85,2.18,5.25) for x,y in MOUNTS))
    sw,sh=E["cutout"]
    aperture=box(0,1.5,E["N"]["center"][2]-sh/2,sw,6.5,sh,E["cutout_r"],along_y=True)
    return remove(part,(edge_at(aperture,k) for k in SIDES)).clean()

@cache
def frame_parts():
    seal = box(MID,MID,WALL_TOP,S-.48,S-.48,H["gasket"],R-.24)
    seal=seal.cut(box(MID,MID,WALL_TOP-.2,S-3.86,S-3.86,H["gasket"]+.4,R-1.93))
    feet=[]; spacers=[]; posts=[]; tops=[]; slots=[]
    for x,y in MOUNTS:
        feet.append(cz(x,y,0,H["feet_d"],H["foot"]))
        # Pin envelopes are set to the clear tap core. Thread engagement is checked
        # dimensionally, not by volume interference with an untapped solid.
        def pillar(z0,z1,pin):
            core=cz(x,y,z0,H["spacer_d"],z1-z0)
            stud=cz(x,y,z0-pin,2.12,pin)
            return core.fuse(stud).cut(cz(x,y,z1-5.3,2.18,5.9))
        spacers.append(pillar(B1,U0,4.9))
        posts.append(pillar(U1,L0,5.3))
        # Threaded shaft + 90° screw, with an actual hex socket.
        screw=cz(x,y,HGT-5.8,2.12,4.16)
        screw=screw.fuse(cq.Solid.makeCone(1.06,2.5,1.44,(x,y,HGT-1.64)))
        key=cq.Workplane("XY").polygon(6,1.73).extrude(1.0).val().translate((x,y,HGT-1.0))
        tops.append(screw.cut(key))
    return [
      Part("01_shell",tray(),"alloy","tray",True),
      Part("02_feet",joined(feet),"rubber","tray"),
      Part("03_base_pcb",pcb(B0),"pcb","base",scope="pcb"),
      Part("04_pillars",joined(spacers),"nickel","pillars"),
      Part("05_card_ties",joined(posts),"nickel","ties"),
      Part("06_bumper",seal,"rubber","seal",True),
      Part("07_countersunk_M25",joined(tops),"screw","screws")
    ]

def edge_parts(face,free=False):
    """Replaceable side cassette. A pre-mounted board adapter mates behind it.
    Mirrored contact order differs from mirroring the whole electrical footprint.
    Pin tips are modelled at nominal mated compression.
    """
    kind=E[face]["side"]
    a=(kind=="spring")
    z=E[face]["center"][2]
    pw,ph=E["pod"]
    lip=E[kind+"_lip_projection"]
    outer=box(0,(-lip+3.0)/2,z-ph/2,pw,3.0+lip,ph,2.0,True)
    flange=box(0,(-lip-.13)/2,z-5.6,66.4,lip-.13,11.2,2.8,True)
    outer=outer.fuse(flange).clean()
    adhesive=box(0,-.065,z-5.5,66.20,.13,11.,2.7,True)
    adhesive=adhesive.cut(box(0,0,z-4.66,64.15,.6,9.32,2.26,True))
    # The 2.5 mm magnet pockets open to the inside. Keep the face polymer intact.
    magnets=[]; bores=[]
    for x in (-E["magnet_offset"],E["magnet_offset"]):
        # Isolated compression stops land on the target's flat polymer face.
        # They set the seam before either the guides or spring plungers bottom.
        if a:
            endstop=cy(x,-E["stop_projection"],-lip+.10,z,E["stop_d"])
            outer=outer.fuse(endstop)
        magnets.append(cy(x,.22,.22+E["magnet_thickness"],z,E["magnet_d"]))
        bores.append(cy(x,.17,3.3,z,E["magnet_d"]+.15))
    outer=remove(outer,bores)
    for x,h,diam in guide_positions(face):
        if a:
            length = E["guide_projection"]
            pin=cy(x,-length+.26,-lip+.02,h,diam)
            tip=cq.Solid.makeCone((diam-.52)/2,diam/2,.26,(x,-length,h),(0,1,0))
            outer=outer.fuse(pin).fuse(tip)
        else:
            outer=outer.cut(cy(x,-lip-.25,-lip+E["socket_depth"],h,
                               diam+2*E["guide_radial_play"]))
    recess=box(0,-lip+.04,z-2.03,30.8,.48,4.06,.83,True)
    outer=outer.cut(recess)
    metal=[]; sockets=[]
    field=-lip+.28
    for pin,x,h in interface_points(face):
        sockets.append(cy(x,field-.12,3.2,h,E["feedthrough_d"]))
        if a:
            # Mated tip plane at the opposing target. GND and DET spring travel
            # differ only in the open state and are reported in validation.
            tip = G["seam"] - E["target_projection"]
            if free:
                offset=E["mate"]["ground_extra"] if pin in E["ground_pins"] else (
                    E["mate"]["detect_extra"] if pin in E["detect_pins"] else 0.)
                tip=E["spring_free_projection"]+offset
            sleeve=cy(x,-.8,3.,h,E["barrel_d"])
            neck=cy(x,-tip,-.8,h,E["tip_d"])
            metal.append(sleeve.fuse(neck))
        else:
            metal.append(cy(x,-E["target_projection"],field,h,E["target_d"]).fuse(
                        cy(x,field,3.,h,E["barrel_d"])))
    outer=remove(outer,sockets)
    # Short soldered board adapter; the cassette engages the adapter only after
    # lowering the base PCB into the tub. This is a mating-volume placeholder.
    adapter=box(0,6.60,B1,32.0,7.0,8.9,.60)
    back=box(0,3.05,z-2.3,28,.1,4.6,.35,True)
    pod_asm="port_"+face
    def at(tag,geom,mat,asm=pod_asm,fab=False,scope="mechanism"):
        return Part(face+"_"+tag,edge_at(geom,face),mat,asm,fab,scope)
    return [
      at("cassette_"+kind,outer.clean(),"pom",fab=True),
      at("retainer",adhesive,"tape"),
      at("magnets",joined(magnets),"nickel"),
      at("contacts",joined(metal),"gold",scope="envelope"),
      at("adapter",adapter,"connector","base",scope="envelope"),
      at("join",back,"carbon",scope="envelope")
    ]

def core_parts():
    cfg=C["usb"]
    ax,ay=cfg["aperture"]
    outer=cfg["body"]
    sx,sy=C["stop"]["center"]
    usb=blank_cover()
    ports=[]
    for side in ("host","power"):
        x,y=cfg[side]
        usb=usb.cut(box(x,y,L0-.25,ax,ay,3.,ay*.49))
        h=U1+outer[2]
        foot=box(x,y,U1,*cfg["foot"],radius=.35)
        body=box(x,y,U1+cfg["foot"][2],outer[0],outer[1],outer[2]-cfg["foot"][2],1.575)
        body=body.cut(box(x,y,h-6.5,8.34,2.56,7.,1.27))
        # Receptacle represents the retained shield, insert and tongue at the
        # manufacturer's mated datum. Pin tails and compliant fingers are omitted.
        tongue=box(x,y,h-6.5,cfg["tongue_width"],.70,6.20,.18)
        pads=joined(box(x+(i-5.5)*.5,y+sgn*.365,h-4.56,.21,.03,3.56)
                    for sgn in (-1,1) for i in range(12))
        stakes=joined(box(x+dx,y+dy,U0-.6,a-b+.08,b*.46,U1-U0+.6)
                      for dx,dy,a,b in cfg["shield_slots"])
        bosses=joined(cz(x+dx,y+dy,U1-1.2,d-.15,1.2) for dx,dy,d in cfg["posts"])
        ports.append(Part(f"usb_{side}_anchors",stakes,"steel","upper",scope="through"))
        ports.append(Part(f"usb_{side}_posts",bosses,"pom","upper",scope="through"))
        for tag,geom,mat in [("base",foot,"connector"),("shield",body,"steel"),("tongue",tongue,"pom"),("pads",pads,"gold")]:
            ports.append(Part(f"usb_{side}_{tag}",geom,mat,"upper",scope="envelope"))
    usb=usb.cut(cz(sx,sy,L0-.3,C["stop"]["aperture_d"],3))
    # Assemble the cap/pad first, bond the retainer under the panel second.
    # The retainer takes the excess force at the stroke limit, off the PCB.
    k=C["stop"]
    floor=L0-k["flange_below_panel"]
    rim=L0-k["cap_play"]
    head=U1+k["total_h"]
    seat=floor-k["travel"]
    p0=head+k["contact_gap"]
    cap=cz(sx,sy,floor,k["flange_d"],rim-floor).fuse(
        cz(sx,sy,rim,k["cap_d"],HGT-.15-rim)).clean()
    cap=cap.cut(cz(sx,sy,floor-.3,k["pad_recess_d"],p0+k["pad_thick"]-floor+.3))
    cap=cq.Workplane("XY").newObject([cap]).faces(">Z").edges().fillet(.45).val()
    isolator=cz(sx,sy,p0,k["pad_d"],k["pad_thick"])
    basket=cz(sx,sy,seat-k["seat_t"],k["retainer_d"],L0-seat+k["seat_t"])
    basket=basket.cut(cz(sx,sy,seat,k["retainer_id"],L0-seat+.5))
    basket=basket.cut(cz(sx,sy,seat-k["seat_t"]-.5,k["seat_id"],k["seat_t"]+1.))
    dw,dd,dh=k["body"]
    stop=cq.Workplane("XY").box(dw,dd,dh-.29).edges("|Z").chamfer(1.).val()
    stop=stop.translate((sx,sy,U1+(dh-.29)/2))
    plate=box(sx,sy,U1+dh-.29,10.55,10.45,.29,.95)
    plate=plate.cut(cz(sx,sy,U1+dh-.4,k["plunger_d"]+.34,.7))
    studs=joined(cz(sx+u*3.92,sy+v*3.92,U1+dh,1.16,.33)
               for u in (-1,1) for v in (-1,1))
    feet=joined(box(sx+u*6.85,sy+v*2.5,U1,1.7,1.,.3)
                for u in (-1,1) for v in (-1,1))
    neck=cz(sx,sy,U1+dh-.29,k["plunger_d"],k["total_h"]-dh+.29)
    return [
        Part("11_core_cover",usb,"silver","panel",True),
        Part("core_stop_cap",cap,"vermilion","controls",True),
        Part("core_stop_retainer",basket,"pom","controls",True),
        Part("core_stop_pad",isolator,"rubber","controls",True),
        Part("core_stop_body",stop,"carbon","upper",scope="envelope"),
        Part("core_stop_plate",plate,"nickel","upper",scope="envelope"),
        Part("core_stop_rivets",studs,"pom","upper",scope="envelope"),
        Part("core_stop_legs",feet,"solder","upper",scope="envelope"),
        Part("core_stop_plunger",neck,"pom","upper",scope="envelope")
    ]+ports

def stop_pose(shapes,delta):
    """Return rigid stops and the nominal pressed elastomer envelope."""
    k=C["stop"]
    if not 0.<=delta<=k["travel"]+.00001:raise ValueError("beyond hard stop")
    x,y=k["center"]
    gap=k["contact_gap"];pad=k["pad_thick"];top=U1+k["total_h"]
    moved=min(max(delta-gap,0),k["switch_travel"])
    compressed=max(0.,delta-moved-gap)
    height=pad-compressed
    static=U1+k["body"][2]-.29
    positioned={name:shape for name,shape in shapes.items() if name.startswith("core_stop_")}
    positioned["core_stop_cap"]=shapes["core_stop_cap"].translate((0,0,-delta))
    positioned["core_stop_plunger"]=cz(x,y,static,k["plunger_d"],top-static-moved)
    positioned["core_stop_pad"]=cz(x,y,top+gap+pad-delta-height,k["pad_d"],height)
    return positioned,moved,compressed

def bread_holes():
    x,y=BB["center"];p=BB["pitch"]
    for sign in (-1,1):
        for n in range(BB["terminal_rows"]//2):
            for col in range(BB["columns"]):
                yield x+(col-14.5)*p,y+sign*(1.5+n)*p
        for n in range(BB["rail_rows"]//2):
            for bank in range(BB["rail_groups"]):
                for k in range(BB["rail_group_size"]):
                    yield x+(bank*6+k-14)*p,y+sign*(8+n)*p

@cache
def breadboard():
    # Purchased insert represented by its actual outer volume and 400 pin wells.
    x,y=BB["center"];w,d,h=BB["size"]
    top=BOARD_SEAT+h
    insert=box(x,y,BOARD_SEAT,w,d,h,1.35,upper=.22,lower=.18)
    grooves=[box(x,y,top-2.35,76.5,2.35,3.,.45)]
    grooves += [box(x,y+sy*17.3,top-.63,w+1,.32,1.) for sy in (-1,1)]
    insert=remove(insert,grooves)
    holes=[box(x,y,top-4.9,1.12,1.12,5.3) for x,y in bread_holes()]
    return remove(insert,holes)

def io_parts():
    x,y=BB["center"];ax,ay=BB["aperture"]
    cover=blank_cover()
    # Integral tray carries insertion load via the top frame and four corner pillars.
    carrier=box(x,y,POCKET_FLOOR,ax+2.55,ay+2.55,L0-POCKET_FLOOR,2.80)
    cover=cover.fuse(carrier)
    cover=cover.cut(box(x,y,BOARD_SEAT,ax,ay,HGT-BOARD_SEAT+1,1.58))
    for xx in (x-26,x+26):
        cover=cover.cut(cz(xx,y,POCKET_FLOOR-.3,4.5,2.2))
    cfg=I["header"]
    hx,hy=cfg["center"]
    deep=cfg["body"][2]
    width,depth=cfg["aperture"]
    entry=box(hx,hy,L0-.30,width,depth,3.,.62)
    cover=cover.cut(entry)
    # Small chamfer on the panel side only; keep the internal aperture nominal.
    top_edges=[e for e in cover.Edges() if abs(e.Center().z-HGT)<.0001 and
               abs(e.Center().x-hx)<width/2+.1 and abs(e.Center().y-hy)<depth/2+.1]
    cover=cq.Workplane("XY").newObject([cover]).newObject(top_edges).chamfer(.46).val()
    hdr=box(hx,hy,U1,*cfg["body"],radius=.22,upper=.14)
    hx0=hx-(cfg["count"]-1)*cfg["pitch"]/2
    pads=[]; slots=[]
    for index in range(cfg["count"]):
        x=hx0+cfg["pitch"]*index
        sq=box(x,hy,U1+deep-7.35,1.08,1.08,8.0)
        lead=(cq.Workplane("XY").rect(1.08,1.08).workplane(offset=.41)
                .rect(1.90,1.90).loft().val().translate((x,hy,U1+deep-.4)))
        slots.append(sq.fuse(lead))
        pads += [box(x,hy+s*.47,U1+deep-7.35,.82,.14,5.92) for s in (-1,1)]
    hdr=remove(hdr,slots)
    return [Part("io_jump_10",hdr,"pom","upper",scope="envelope"),
            Part("io_jump_pads",joined(pads),"gold","upper",scope="envelope"),
            Part("12_io_cover",cover.clean(),"silver","panel",True),
            Part("io_breadboard",breadboard(),"ceramic","insert",scope="envelope")]

def lights(variant,parts):
    idx=next(i for i,part in enumerate(parts) if part.tag.endswith("_cover"))
    points=list(light_points(variant))
    parts[idx].geom=remove(parts[idx].geom,
                 (cz(x,y,L0-.2,d+.22,HGT-L0+.6) for x,y,d in points))
    # Individual light guides are retained at the panel, with an optical gap to SMT.
    groups={}
    for i,(x,y,d) in enumerate(points):
        body=cz(x,y,U1+1.45,d,HGT-.05-U1-1.45).fuse(cz(x,y,L0-.55,d+.55,.55))
        if variant=="CORE":
            mat="green" if i==1 else "idle"
        else:
            mat="amber" if i in (6,7,8,9,20,21,22,23,36,37,38,39,50,51,52,53) else "idle"
        groups.setdefault(mat,[]).append(body)
    for mat,shapes in groups.items():
        parts.append(Part(variant.lower()+"_light_"+mat,joined(shapes),mat,"controls",scope="envelope"))

@cache
def side_hardware():
    return [p for k in SIDES for p in edge_parts(k)]

def model(variant):
    assert variant in ("CORE","IO")
    parts=frame_parts()+side_hardware()+slot(variant)+through_parts(variant)
    parts.append(Part(variant.lower()+"_pcb",pcb(U0,variant),"pcb","upper",scope="pcb"))
    parts+=core_parts() if variant=="CORE" else io_parts()
    lights(variant,parts)
    return parts
