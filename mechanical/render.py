"""G1 engineering renders. Run with Blender 5.1 in background, see mechanical drawing.
The enclosure and port meshes come unmodified from build.py's OCC model.
Print, surface finish, PCB detail and detachable patch leads are presentation layers.
"""
import argparse, json, math, sys
from pathlib import Path
from math import sin, cos, pi
import bpy
from mathutils import Vector
sys.dont_write_bytecode=True

HERE=Path(__file__).resolve().parent
D=json.loads((HERE/"interface.json").read_text())
G=D["grid"]; E=D["edge"]; C=D["core"]; IO=D["io"]; BB=IO["breadboard"]
W=G["body"]; MID=W/2; PITCH=G["pitch"]; TOP=G["height"]
S=.01 # one millimetre in scene units (scene is in decimetres)
ap=argparse.ArgumentParser()
ap.add_argument("--stage",type=Path,required=True)
ap.add_argument("--output",type=Path,default=HERE/"output")
ap.add_argument("--view",choices=("pair","plan","exploded","use","live","edge","stop","align","seated"),default="pair")
ap.add_argument("--fit",type=Path,default=HERE/"output"/"devkit-fit.json")
ap.add_argument("--width",type=int,default=2400)
ap.add_argument("--samples",type=int,default=56)
ap.add_argument("--cpu",action="store_true")
ap.add_argument("--save",action="store_true")
ap.add_argument("--only-scene",action="store_true")
args=ap.parse_args(sys.argv[sys.argv.index("--")+1:])
args.output.mkdir(parents=True,exist_ok=True)
fit=None
if args.view in ("align","seated"):
    sys.path.insert(0,str(HERE))
    import devkit
    fit=json.loads(args.fit.read_text())
    devkit.check(fit["inputs_sha256"]==devkit.digests(),"Regenerate the DevKit fit report for these sources")
    lit=int(fit["plan"]["mask"] if args.view=="align" else fit["focus_mask"],16)
    devkit.check(lit.bit_count()==(38 if args.view=="align" else 1),"unexpected guide count")
bpy.ops.wm.read_factory_settings(use_empty=True)
scene=bpy.context.scene
scene.unit_settings.system='METRIC'
scene.unit_settings.scale_length=.1
scene.unit_settings.length_unit='MILLIMETERS'
scene.render.engine='CYCLES'
scene.cycles.samples=args.samples
scene.cycles.use_denoising=True
scene.cycles.use_adaptive_sampling=True
scene.cycles.adaptive_threshold=.018
scene.cycles.max_bounces=7
scene.cycles.diffuse_bounces=3
scene.cycles.glossy_bounces=4
scene.cycles.transparent_max_bounces=4
scene.cycles.sample_clamp_indirect=3.
scene.render.image_settings.file_format='PNG'
scene.render.image_settings.color_mode="RGB"
scene.render.film_transparent=False
scene.render.resolution_percentage=100
scene.render.resolution_x=args.width
scene.render.resolution_y=round(args.width/({"pair":1.55,"plan":1.62,"exploded":.68,"use":1.2,"live":1.52,"edge":1.69,"stop":1.86,"align":1.28,"seated":1.08}[args.view]))
scene.render.image_settings.compression=20
scene.view_settings.view_transform='AgX'
scene.view_settings.look='AgX - Medium High Contrast'
scene.view_settings.exposure=0.
if not args.cpu:
    prefs=bpy.context.preferences.addons["cycles"].preferences
    for backend in ('METAL','OPTIX','CUDA','HIP'):
        try:
            prefs.compute_device_type=backend
            prefs.refresh_devices()
            if any(d.type==backend for d in prefs.devices):
                for d in prefs.devices:d.use=(d.type==backend)
                scene.cycles.device='GPU'
                print("Using",backend,flush=True)
                break
        except Exception:
            pass

def linear(h):
    h=h.strip("#")
    return tuple((v/255/12.92 if v<=10 else ((v/255+.055)/1.055)**2.4)
                 for v in bytes.fromhex(h))+(1.,)

M={}
def material(name,col,metal=0.,rough=.4,grain=0.,emit=0.):
    m=bpy.data.materials.new(name)
    m.use_nodes=True
    p=m.node_tree.nodes.get("Principled BSDF")
    p.inputs['Base Color'].default_value=linear(col)
    p.inputs['Metallic'].default_value=metal
    p.inputs['Roughness'].default_value=rough
    m.diffuse_color=linear(col)
    if emit:
        p.inputs["Emission Color"].default_value=linear(col)
        p.inputs["Emission Strength"].default_value=emit
    if grain:
        nodes=m.node_tree.nodes; links=m.node_tree.links
        tex=nodes.new("ShaderNodeTexNoise")
        tex.inputs["Scale"].default_value=grain
        tex.inputs["Detail"].default_value=2
        tex.inputs["Roughness"].default_value=.48
        bump=nodes.new("ShaderNodeBump")
        bump.inputs["Strength"].default_value=.19
        bump.inputs["Distance"].default_value=.00014
        links.new(tex.outputs['Fac'],bump.inputs['Height'])
        links.new(bump.outputs["Normal"],p.inputs["Normal"])
    M[name]=m
    return m

material("silver","c9cbc9",.67,.395,880)
material("alloy","51595e",.58,.34,730)
material("nickel","909c9f",.8,.3)
material("steel","c6cbcc",.86,.265)
material("screw","616767",.86,.32)
material("rubber","171a1b",.05,.65)
material("pom","22262a",.05,.36)
material("carbon","13171b",.12,.42)
material("connector","35393b",.12,.38)
material("tape","16191c",0,.65)
material("vermilion","ee4a20",.06,.365,180)
material("ceramic","eeeee8",.035,.45,490)
material("pcb","195146",.24,.32)
material("gold","e5ae51",.84,.28)
material("black","151b1f",.01,.525)
material("letters","30373a",.12,.48)
material("quiet","646c6f",.13,.47)
material("subtle","a6acaa",.14,.45)
material("white","f0f1ea",.035,.42)
material("plus","c34e37",.1,.42)
material("minus","3c7198",.1,.42)
material("green","48cb5d",.12,.23,emit=1.5)
material("amber","fd8515",.12,.27,emit=1.38)
material("idle","404b4b",.2,.23)
material("wire_blue","13788d",.01,.44)
material("wire_orange","d46125",.01,.47)
material("floor",{"live":"292d30","exploded":"d9dad7","align":"273239","seated":"273239"}.get(args.view,"d5d7d5"),.025,.72)
material("insulation","282c2f",.04,.58,320)
material("abs","34393c",.07,.41,860)
material("elastomer","137e88",.04,.44)
material("solder","9c9f9c",.77,.34)
material("resistor","242828",.08,.44)
material("capacitor","b9a27c",.08,.34)
material("trace","35685a",.28,.39)
if fit:
    material("mask","193b3e",.20,.38,620)
    material("rf","243f3b",.22,.35)
    material("tin","bdc3bf",.84,.41,590)
    material("epoxy","1b2025",.11,.52,460)
    material("ink","edeadf",.1,.40)
    material("pilot","077d7b",.16,.38,emit=.24)
    material("locator","ff7d0e",.10,.22,emit=3.45)

def collection(name,parent=None):
    c=bpy.data.collections.new(name)
    (parent or scene.collection).children.link(c);return c

def move_obj(obj,dest):
    for old in list(obj.users_collection):old.objects.unlink(obj)
    dest.objects.link(obj)

def linked(name,data,dest):
    o=bpy.data.objects.new(name,data);dest.objects.link(o);return o

def XYZ(x,y,z):
    return ((x+X0)*S,(MID-y)*S,z*S)

def gl(c):
    return tuple(a*S for a in c)

def apply(obj,name):
    obj.data.materials.clear(); obj.data.materials.append(M[name])

def add_bevel(o,amount,segs=3):
    if not amount:return
    b=o.modifiers.new("Edge finish","BEVEL")
    b.width=amount*S; b.segments=segs; b.limit_method="ANGLE"
    b.angle_limit=math.radians(38); b.harden_normals=True; b.use_clamp_overlap=True
    n=o.modifiers.new("Face normals","WEIGHTED_NORMAL"); n.keep_sharp=True; n.weight=55

def mesh(name,verts,faces,mat,coll):
    m=bpy.data.meshes.new(name);m.from_pydata(verts,[],faces); m.update()
    o=linked(name,m,coll);apply(o,mat);return o

def box(name,x,y,z,w,d,h,mat,coll,r=.035):
    verts=[XYZ(x+xx*w/2,y-yy*d/2,z+zz*h) for zz in (0,1)
           for xx,yy in ((-1,-1),(1,-1),(1,1),(-1,1))]
    faces=[(0,3,2,1),(4,5,6,7),(0,1,5,4),(1,2,6,5),(2,3,7,6),(3,0,4,7)]
    o=mesh(name,verts,faces,mat,coll)
    if r:add_bevel(o,min(r,h/3,w/3,d/3),2)
    return o

def disc(name,x,y,z,r,mat,coll,n=40):
    pts=[XYZ(x+r*cos(i*2*pi/n),y-r*sin(i*2*pi/n),z) for i in range(n)]
    return mesh(name,pts,[range(n)],mat,coll)

def arc(x,y,z,r,width,mat="quiet",a=0.,b=360.,n=84):
    vs=[]
    for i in range(n+1):
        v=math.radians(a+(b-a)*i/n)
        vs.extend(XYZ(x+rr*cos(v),y-rr*sin(v),z) for rr in (r-width/2,r+width/2))
    faces=[(k,k+1,k+3,k+2) for k in range(0,len(vs)-2,2)]
    return mesh("Screen arc",vs,faces,mat,DECAL)

def line(x1,y1,x2,y2,z,weight=.13,mat="quiet"):
    dx=x2-x1; dy=y2-y1; norm=max(.001,math.hypot(dx,dy))
    a,b=-dy*weight/(2*norm),dx*weight/(2*norm)
    return mesh("Screen line",[XYZ(x1+a,y1+b,z),XYZ(x2+a,y2+b,z),
             XYZ(x2-a,y2-b,z),XYZ(x1-a,y1-b,z)],[(0,1,2,3)],mat,DECAL)

def screen_rect(x,y,z,w,d,mat):
    return line(x-w/2,y,x+w/2,y,z,d,mat)

def radial(x,y,z,r1,r2,n,mat,width=.12):
    for i in range(n):
        theta=i*2*pi/n
        line(x+r1*cos(theta),y-r1*sin(theta),x+r2*cos(theta),
             y-r2*sin(theta),z,width,mat)

def outline(x,y,z,w,d,r,weight,mat):
    x1=x-w/2;x2=x+w/2;y1=y-d/2;y2=y+d/2
    for yy in (y1,y2):line(x1+r,yy,x2-r,yy,z,weight,mat)
    for xx in (x1,x2):line(xx,y1+r,xx,y2-r,z,weight,mat)
    for u,v,a in [(x2-r,y1+r,0),(x1+r,y1+r,90),(x1+r,y2-r,180),(x2-r,y2-r,270)]:
        arc(u,v,z,r,weight,mat,a,a+90,18)

def fontpath(name):
    path=Path("/System/Library/Fonts/Supplemental")/name
    return bpy.data.fonts.load(str(path)) if path.exists() else bpy.data.fonts[0]
fonts={"black":fontpath("Arial Bold.ttf"),"book":fontpath("Arial.ttf"),
       "din":fontpath("DIN Alternate Bold.ttf"),"tall":fontpath("Arial Narrow Bold.ttf")}

def text(s,x,y,z,cap=1.3,style="book",mat="letters",align="CENTER",spacing=1.0,angle=0.,maxwidth=None):
    # Convert to standalone meshes so the .blend does not depend on local fonts.
    f=bpy.data.curves.new("Legend "+s,"FONT")
    f.font=fonts[style];f.size=.1;f.align_x=align;f.align_y='CENTER';f.body=s
    f.space_character=spacing; f.resolution_u=6
    o=linked(s,f,DECAL)
    dg=bpy.context.evaluated_depsgraph_get()
    m=bpy.data.meshes.new_from_object(o.evaluated_get(dg))
    bpy.data.objects.remove(o,do_unlink=True)
    bpy.data.curves.remove(f)
    v=list(m.vertices)
    if not v:return
    low=min(vert.co.y for vert in v);high=max(vert.co.y for vert in v)
    left=min(vert.co.x for vert in v);right=max(vert.co.x for vert in v)
    k=cap*S/(high-low)
    kx=k if maxwidth is None else min(k,maxwidth*S/(right-left))
    ox=(right+left)/2 if align=="CENTER" else left if align=="LEFT" else right
    for vert in v:
        vert.co.x=(vert.co.x-ox)*kx;vert.co.y=(vert.co.y-(low+high)/2)*k
    o=linked(s,m,DECAL);o.location=XYZ(x,y,z);o.rotation_euler.z=math.radians(angle)
    apply(o,mat);return o

def mark(x,y,z):
    # Four precision slashes on a common baseline.
    for i,h in enumerate((2.1,3.45,4.75,3.45)):
        u=x+1.26*i
        line(u-.25,y+h/2,u+.25,y-h/2,z,.82,"black")

def brand(variant,z):
    mark(16,94.3,z)
    text("G1",23.15,94.3,z,3.4,"black","black","LEFT")
    line(31.6,92.3,31.6,96.3,z,.2,"quiet")
    text("CORE" if variant=="CORE" else "I/O",35.,94.3,z,2.1,"black","black","LEFT",1.16)
    text("01" if variant=="CORE" else "02",90.1,94.3,z,3.3,"din","letters","RIGHT")
    text("1U",80.2,94.3,z,1.55,"din","quiet","RIGHT",1.07)

def symbol_ground(x,y,z,w=1.2):
    line(x,y-.6,x,y-.08,z,.13,"black")
    for i in range(3):
        ww=w*(1-i*.30)/2
        line(x-ww,y-.08+i*.26,x+ww,y-.08+i*.26,z,.125,"black")

def etched(variant,shift):
    z=TOP+.018+shift
    brand(variant,z)
    if variant=="CORE":
        for label,x in (("HOST",24),("PD IN",52)):
            text(label,x,28.7,z,1.8,"black","black",spacing=1.11)
            outline(x,21,z,12.6,7.25,3.54,.18,"quiet")
        # Stop symbol is printed onto the actual button, below the cover datum.
        text("STOP",81,31.8,z,1.8,"black","black",spacing=1.12)
        screen_rect(81,21,TOP-.15+.015+shift,4.15,4.15,"white")
        arc(81,21,z,7.99,.19,"quiet")
        # Graphic is a legend for the four independent link indicators.
        for theta in (0,90,180,270):
            arc(53,57,z,11,.17,"quiet",theta+12,theta+78,31)
            line(53+8.7*cos(math.radians(theta)),57-8.7*sin(math.radians(theta)),
                 53+5.9*cos(math.radians(theta)),57-5.9*sin(math.radians(theta)),z,.18,"quiet")
            arc(53+11*cos(math.radians(theta)),57-11*sin(math.radians(theta)),
                z,1.74,.15,"quiet",n=34)
        for k,(x,y) in {"N":(53,41.2),"E":(69.1,57),"S":(53,72.8),"W":(36.7,57)}.items():
            text(k,x,y,z,1.55,"black","letters")
        outline(53,57,z,8.6,8.6,2.1,.44,"letters")
        for x in (51.5,54.5):
            for y in (55.5,58.5):disc("Matrix",x,y,z+.001,.74,"letters",DECAL)
        line(15.8,81.5,90.2,81.5,z,.16,"subtle")
        text("ETH",16,77.4,z,1.21,"black","quiet","LEFT",1.1)
        text("1000",90.,77.4,z,1.25,"din","quiet","RIGHT",1.1)
        for x in (16,90):
            line(x,56.16,x,57.84,z,.14,"quiet")
            line(x-.84,57,x+.84,57,z,.14,"quiet")
    else:
        hdr=IO["header"]; cx,cy=hdr["center"]
        for i,net in enumerate(hdr["pin_order"]):
            x=cx+(i-4.5)*hdr["pitch"]
            if net=="GND":symbol_ground(x,16.75,z,1.63)
            else:text(net,x,16.75,z,1.26,"tall","black",maxwidth=2.01)
        text("GPIO",15.7,10.5,z,1.56,"black","letters","LEFT",1.1)
        text("OPEN DRAIN",90.4,10.5,z,1.42,"tall","quiet","RIGHT",1.06)
        for i in (0,4,9,14,19,24,29):
            x=IO["guide_leds"]["first_x"]+2.54*i
            text(str(i+1),x,21.97,z,1.32,"din","letters")
        # A removable, unpowered breadboard insert. The exact printed graphics are our own.
        zb=z-.15
        for sign in (-1,1):
            for yoffset,mat in ((25.15,"plus"),(18.55,"minus")):
                yy=57+sign*yoffset
                line(16.45,yy,89.55,yy,zb,.31,mat)
                for x in (14.05,91.95):
                    line(x-.8,yy,x+.8,yy,zb,.24,mat)
                    if mat=="plus":line(x,yy-.8,x,yy+.8,zb,.24,mat)
        for i,s in enumerate("ABCDEFGHIJ"):
            yy=57+(-1 if i<5 else 1)*(1.5+(4-i if i<5 else i-5))*2.54
            for x in (13.4,92.6): text(s,x,yy,zb,1.13,"din","letters")
        for i in (0,4,9,14,19,24,29):
            x=16.17+2.54*i
            for yy in (40.92,73.08):text(str(i+1),x,yy,zb,1.07,"din","quiet")

def cubic_wire(name,points,r,mat,coll):
    c=bpy.data.curves.new(name,"CURVE");c.dimensions="3D"
    c.resolution_u=28;c.bevel_depth=r*S;c.bevel_resolution=5;c.use_fill_caps=True
    s=c.splines.new("BEZIER");s.bezier_points.add(len(points)-1)
    for pt,xyz in zip(s.bezier_points,points):
        pt.co=XYZ(*xyz);pt.handle_left_type="AUTO";pt.handle_right_type="AUTO"
    o=linked(name,c,coll);apply(o,mat)

def leads(coll):
    for idx,target,mat,delta in [(3,6,"wire_orange",0.),(6,23,"wire_blue",4.)]:
        sx=53+(idx-4.5)*2.54;sy=10.5
        xx=16.17+target*2.54;yy=57-5.5*2.54
        for k,(x,y) in enumerate(((sx,sy),(xx,yy))):
            seat=31.6 if not k else TOP-.15
            box("Crimp collar",x,y,seat+.25,2.35,2.35,9.4,"carbon",coll,.18)
            box("Insulated lead",x,y,seat+7.92,2.5,2.5,1.30,mat,coll,.13)
            box("Probe pin",x,y,seat-5.1,.56,.56,5.4,"gold",coll,.025)
        s=-1 if sx<53 else 1
        cubic_wire("Signal lead",[(sx,sy,41.12),(sx,sy,47.5),(sx+3*s,15,55+delta),
            ((sx+xx)/2+1.5*s,26,57+delta),(xx,yy-6,54+delta),(xx,yy,47),(xx,yy,41.95)],.62,mat,coll)

def extrusion(name,x,y,z,w,d,h,r,mat,coll,bevel=0.):
    ring=[]
    for sx,sy,theta in ((1,-1,0),(-1,-1,90),(-1,1,180),(1,1,270)):
        for i in range(10):
            a=math.radians(theta+90*i/9)
            ring.append((x+sx*(w/2-r)+r*cos(a),y+sy*(d/2-r)-r*sin(a)))
    n=len(ring)
    verts=[XYZ(u,v,h0) for h0 in (z,z+h) for u,v in ring]
    faces=[tuple(reversed(range(n))),tuple(range(n,2*n))]
    faces.extend((i,(i+1)%n,n+(i+1)%n,n+i) for i in range(n))
    o=mesh(name,verts,faces,mat,coll)
    if bevel:add_bevel(o,bevel,4)
    return o

def cords(coll):
    # Visible part of each attached plug. The 1.90 mm exposed Type-C shell and
    # the overmold use the datum from the selected receptacle's mating drawing.
    usb=C["usb"]
    top=D["pcbs"]["upper"]["z"]+D["pcbs"]["upper"]["thickness"]+usb["body"][2]
    start=top+usb["mated_overmold_gap"]
    for i,side in enumerate(("host","power")):
        x,y=usb[side]
        extrusion("Mating shell",x,y,top,*usb["plug_shell"],start-top,1.21,"steel",coll)
        extrusion("Overmold",x,y,start,12.8,6.6,15.3,2.59,"abs",coll,.46)
        extrusion("Lip",x,y,start+1.6,12.86,6.66,.24,2.57,"insulation",coll)
        for k in (0,1,2):
            extrusion("Strain relief",x,y,start+15.3+k*2.1,5.8-.36*k,5.8-.36*k,
                      2.15,2.88-.18*k,"insulation",coll,.14)
        cubic_wire("USB-C",[(x,y,start+19.7),(x,y,start+24),
            (x-.7,y-4,70+i*3),(x-5,y-21,77+i*4),(x-14,y-46,67+i*6),
            (x-22,y-90,37+i*5),(x-28,y-137,20),(x-29,y-240,8)],1.94,"insulation",coll)

# The presentation mesh is read from the same right-handed output as STEP. The
# global grid is still in mm and is never re-scaled to make neighboring parts fit.
import struct
MESHES={}
def read_stl(path):
    if path in MESHES:return MESHES[path]
    stream=path.read_bytes()
    count=struct.unpack_from("<I",stream,80)[0]
    if len(stream)!=84+50*count:raise ValueError(path)
    verts={};tris=[]
    for rec in struct.iter_unpack("<12fH",memoryview(stream)[84:]):
        f=tuple(verts.setdefault(rec[i:i+3],len(verts)) for i in (3,6,9))
        if len(set(f))==3:tris.append(f)
    m=bpy.data.meshes.new(path.stem)
    m.from_pydata(([(x*S,y*S,z*S) for x,y,z in verts]),[],tris)
    m.update()
    # The CAD solids already include edge breaks. Keep planar triangle normals
    # exact, even on the very narrow faces between drilled holes.
    for p in m.polygons:p.use_smooth=False
    MESHES[path]=m;return m

def offsets(group):
    if args.view!="exploded":return (0,0,0)
    if group.startswith("port_"):
        return {"port_E":(22.,0.,0.),"port_S":(0.,18.,0.),"port_N":(0.,-18.,0.),"port_W":(-22.,0.,0.)}[group]
    return (0,0,{"tray":0.,"base":59.,"pillars":79.,"upper":114.,"ties":135.,
        "seal":172.,"controls":196.,"panel":196.,"screws":217.,"insert":218.}[group])

def illuminate(obj):
    # The CAD light pipes are combined into two meshes. Assign each face to
    # its own physical guide, retaining the inserted collar and lens exactly.
    ll=IO["guide_leds"]
    data=obj.data
    apply(obj,"idle")
    data.materials.append(M["locator"])
    bits=[]
    for v in data.vertices:
        x,y=v.co.x/S,-v.co.y/S
        col=round((x-ll["first_x"])/ll["pitch"])
        bank=int(y>BB["center"][1])
        bit=bank*ll["columns"]+col
        devkit.check(0<=col<ll["columns"] and abs(y-ll["rows_y"][bank])<1.01,"guide geometry")
        bits.append(bit)
    for face in data.polygons:
        bit=bits[face.vertices[0]]
        devkit.check(all(bits[i]==bit for i in face.vertices),"guide short")
        face.material_index=(lit>>bit)&1
    return set(bits)

def target_board(parent):
    """Illustrative removable target. Only the PCB outline, pitch and antenna
    projection are dimensioned. Do not include these bodies in a production BOM.
    """
    global DECAL
    col=collection("ESP32-DevKitC V4  /  illustrative DUT",parent)
    DECAL=collection("Target silkscreen",col)
    ref=fit["reference"]
    devkit.check(ref["rows"]=="BJ" and ref["usb"]=="right","render expects the reference orientation")
    mx,my=ref["center_mm"]
    study=fit["z_study_mm"]
    lift=23. if args.view=="align" else 0.
    bottom=study["lower_face"]+lift
    z=bottom+study["pcb"]
    seat=study["top"]
    length,width=fit["plan"]["mechanical"]["pcb_mm"]
    extrusion("Carrier",mx,my,bottom,length,width,study["pcb"],.86,"mask",col,.045)
    outline(mx,my,z+.009,length-.44,width-.44,.72,.09,"trace")
    # Square posts, plastic spacers and solder meniscus at all 38 locations.
    ll=IO["guide_leds"]
    for p in fit["plan"]["pins"]:
        b=p["led_bit"]
        x=ll["first_x"]+ll["pitch"]*(b%ll["columns"])
        v=1 if b>=ll["columns"] else -1
        y=my+v*devkit.SPAN/2
        y0=BB["center"][1]+(-4.5 if v<0 else 5.5)*BB["pitch"]
        devkit.check(abs(y-y0)<1e-6,"hole drift")
        pin=p["pin"]
        base=seat+lift-study["insertion"]
        side=study["post"]
        box(pin+" pin",x,y,base,side,side,study["insertion"]+study["shoulder"],"gold",col,.065)
        extrusion(pin+" spacer",x,y,bottom-study["collar"],2.54,2.50,study["collar"],.35,"epoxy",col,.07)
        extrusion(pin+" land",x,y,z,1.75,1.75,.045,.20 if pin.endswith(".1") else .86,"gold",col)
        extrusion(pin+" fillet",x,y,z+.04,1.35,1.35,.47,.67,"solder",col,.15)
        box(pin+" tail",x,y,z+.48,side,side,.43,"tin",col,.09)
        label=p["label"].replace("IO","")
        text(label,x,y-2.14*v,z+.025,.74,"tall","ink",angle=90,maxwidth=1.87)
        if lift and (pin.endswith(".1") or pin.endswith(".19")):
            # Registration lines mark the four corner sockets in the lifted
            # drawing. They have no material equivalent in the seated view.
            for k in range(9):
                guide=box("Alignment axis",x,y,seat+.2+2*k,.162,.162,1.16,"pilot",col,0)
                guide.visible_shadow=False
            arc(x,y,seat+.022,1.04,.21,"pilot")
    # RF daughterboard with a projected antenna end and castellated edges.
    tip=-length/2-devkit.OVERHANG
    extrusion("RF laminate",mx+tip+12.75,my,z+.16,25.5,18.,.8,.17,"rf",col,.04)
    for i in range(14):
        for sign in (-1,1):
            x=mx-23.35+i*1.27
            box("RF pad",x,my+9.1*sign,z,.73,1.52,.15,"gold",col)
            box("RF solder",x,my+9.06*sign,z+.1,.55,.72,.80,"solder",col,.14)
    for i in range(10):
        box("RF heel",mx-4.65,my+(i-4.5)*1.27,z,.9,.64,.30,"solder",col,.09)
    for i in range(7):
        y=my-7.38+i*2.46
        screen_rect(mx+tip+3.10,y,z+.987,4.06,.49,"gold")
        if i<6:
            a=mx+tip+(1.31 if i%2==0 else 4.89)
            line(a,y,a,y+2.46,z+.987,.49,"gold")
    line(mx+tip+4.89,my+7.38,mx-23.,my+7.38,z+.989,.49,"gold")
    extrusion("RF cover",mx-14.53,my,z+.95,18.85,17.28,2.13,.70,"tin",col,.30)
    outline(mx-14.53,my,z+3.095,17.69,16.19,.59,.10,"nickel")
    text("ESP32",mx-14.55,my-1.25,z+3.11,2.3,"black","letters",spacing=1.05)
    text("WROOM-32",mx-14.55,my+1.71,z+3.11,.98,"book","letters",spacing=1.14)
    disc("Shield mark",mx-21.98,my+6.68,z+3.10,.43,"quiet",DECAL)
    for k in range(6):
        box("RF slot",mx-8.29+k*.36,my+6.37,z+3.097,.14,1.64,.013,"quiet",col,0)
    # The regulator, USB bridge and two tactile keys help distinguish the
    # antenna end from the USB end even when the pin legends are unreadable.
    def part(x,y,w,d,h,mat,r=.04):
        return box("SMD",mx+x,my+y,z,w,d,h,mat,col,r)
    def passive(x,y,orientation=False,body="capacitor"):
        for step,mat in ((0,body),(-.61,"solder"),(.61,"solder")):
            span=.89 if not step else .33
            a,b=(.74,span) if orientation else (span,.74)
            part(x+(0 if orientation else step),y+(step if orientation else 0),a,b,.49,mat)
    part(4.0,-1.9,3.1,4.0,.29,"tin")
    part(4.0,.36,6.2,3.72,1.72,"epoxy",.18)
    for x in (1.7,4.,6.3):
        part(x,2.96,.78,1.8,.32,"tin")
    for a in (-1,1):
        for i in range(7):
            offset=(i-3)*.65
            part(13.15+offset,2.72*a,.32,.91,.25,"tin")
            part(13.15+2.72*a,offset,.91,.32,.25,"tin")
    part(13.15,0,5.,5.,.91,"epoxy",.13)
    disc("Index",mx+11.45,my-1.66,z+.92,.27,"quiet",DECAL)
    for x in (-2.65,-.91,8.88,10.52,12.23,13.98,15.73):
        passive(x,7.45,True,"resistor" if x in (-.91,8.88,12.23) else "capacitor")
        if x<-.5:passive(x,4.93,True)
    for x in (1.75,5.85):
        part(x,-7.55,2.87,1.52,1.07,"epoxy",.1)
        for dy in (-1.02,1.02):
            for dx in ((-.82,.82) if dy>0 else (0.,)):part(x+dx,-7.55+dy,.52,.65,.23,"tin")
    for x in (9.21,11.23,13.05,15.10,17.02):passive(x,-7.58,True)
    for y in (-7.87,7.87):
        x=mx+20.53
        extrusion("Key base",x,my+y,z,4.48,3.38,1.77,.41,"black",col,.09)
        extrusion("Key face",x,my+y,z+1.77,4.36,3.29,.28,.37,"steel",col,.05)
        extrusion("Plunger",x,my+y,z+2.03,2.40,2.40,.84,1.19,"epoxy",col,.11)
        for s in (-1,1):
            part(20.53+s*2.58,y,.64,1.76,.31,"tin")
        text("BOOT" if y<0 else "EN",mx+16.62,my+(5.44 if y>0 else -5.44),z+.022,.83,
             "tall","ink")
    # Open Micro-B receptacle. No cable or implied power on the target.
    for i in range(5):
        part(18.79,(i-2)*.65,1.73,.33,.27,"tin")
    for dz in (.12,2.55):
        box("Micro-B shell",mx+22.,my,z+dz,5.86,7.44,.24,"steel",col,.06)
    for sy in (-1,1):
        part(22.,sy*3.60,5.86,.24,2.64,"steel")
    part(20.,0,1.50,6.97,2.6,"epoxy")
    box("Micro-B tongue",mx+22.11,my,z+1.50,4.11,5.77,.62,"carbon",col,.08)
    for i in range(5):box("USB contact",mx+22.34,my+(i-2)*.65,z+1.43,3.57,.26,.1,"gold",col)
    for i in (-1,1):screen_rect(mx+21.4,my+i*2.01,z+2.816,1.89,.91,"quiet")

def assembly(variant,xoffset):
    global X0,DECAL
    X0=xoffset
    top=collection("G1  •  "+variant)
    groups={}
    seen=set()
    data=json.loads((args.stage/(variant+".json")).read_text())
    for record in data:
        tag=record["tag"];mat=record["material"];grp=record["group"]
        if not args.save and args.view!="exploded" and (grp in ("base","pillars","ties")
                or record["scope"] in ("pcb","through")):continue
        if grp not in groups:groups[grp]=collection(grp,top)
        path=args.stage/record["file"]
        # STEP describes the reference mated position. In the studio, expose
        # the free spring length on every unpaired edge.
        compressed=(tag=="E_contacts" and variant=="CORE" and args.view in ("pair","live","plan"))
        if tag in ("N_contacts","E_contacts") and not compressed:
            path=args.stage/("detail_free_"+tag+".stl")
        obj=linked(tag,read_stl(path),groups[grp])
        ox,oy,oz=offsets(grp);obj.location=XYZ(ox,oy,oz)
        obj["assembly_stage"]=grp;obj["model_scope"]=record["scope"]
        apply(obj,mat)
        if fit and tag.startswith("io_light_"):
            seen.update(illuminate(obj))
    DECAL=collection("Optical legends",top)
    etched(variant,offsets("panel")[2])
    if fit:
        devkit.check(seen==set(range(60)), "incomplete light guide set")
        target_board(top)
    if args.view in ("use","live") and variant=="IO":
        leads(collection("Removable patch leads",top))
    if args.view=="live" and variant=="CORE":
        cords(collection("Host and PD leads",top))
    if args.view=="exploded":
        from components import populate
        from types import SimpleNamespace
        populate(SimpleNamespace(**globals()),variant,collection("ECAD",top))
    return top

if args.view in ("stop","edge"):
    X0=0.
    DECAL=collection("Drawing notes")
    study=collection(args.view.upper())
    for record in json.loads((args.stage/(args.view+".json")).read_text()):
        o=linked(record["tag"],read_stl(args.stage/record["file"]),study)
        apply(o,record["material"])
elif args.view=="use" or fit:
    assembly("IO",-MID)
elif args.view=="exploded":
    sys.path.insert(0,str(HERE))
    assembly("CORE",-MID)
else:
    assembly("CORE",-MID-PITCH/2)
    assembly("IO",-MID+PITCH/2)

SET=collection("Optical bench")
def area(name,xyz,power,size,color,aim=(0,0,0),width=None):
    data=bpy.data.lights.new(name,"AREA");data.energy=power
    data.shape="RECTANGLE" if width else "DISK";data.size=size*S
    if width:data.size_y=width*S
    data.color=color
    lamp=linked(name,data,SET);lamp.location=gl(xyz)
    lamp.rotation_euler=(Vector(gl(aim))-lamp.location).to_track_quat('-Z','Y').to_euler()

def studio():
    scene.world=bpy.data.worlds.new("Soft cyclorama")
    scene.world.use_nodes=True
    bg=scene.world.node_tree.nodes.get("Background")
    bg.inputs["Color"].default_value=(.69,.755,.815,1)
    bg.inputs["Strength"].default_value=.28 if args.view=="live" or fit else .49
    # Seamless, very slightly warm matte tabletop, no HDR image dependency.
    floor=mesh("Desk plane",[(-350,-350,-.0002),(350,-350,-.0002),
                 (350,350,-.0002),(-350,350,-.0002)],[(0,1,2,3)],"floor",SET)
    z=119 if args.view=="exploded" else 16
    if args.view=="live" or fit:
        area("Desk lamp",(-160,-165,280),132,200,(1.0,.946,.875),(0,0,z),142)
        area("Soft strip",(22,225,233),70,325,(.825,.92,1.0),(0,0,z),53)
        area("Edge",(245,128,130),119,140,(.78,.91,1.0),(0,0,z),125)
        area("Bounce",(120,-223,84),48,230,(.89,.93,1.0),(0,0,z),100)
        return
    area("Key",(-180,-110,350),161,304,(1.0,.946,.868),(0,0,z),205)
    area("Strip",(140,160,235),117,235,(.91,.972,1.0),(0,0,z),59)
    area("Window",(-290,90,170),90,230,(.81,.893,1.0),(0,0,z),175)
    area("Reflector",(80,-200,99),22,200,(.82,.91,1.0),(0,0,z),85)
    if args.view=="exploded":
        area("Assembly highlights",(180,-12,235),62,120,(.92,.96,1.0),(0,0,98),64)
        area("Cap finish",(-135,-68,395),42,153,(.91,.95,1.0),(0,0,222),71)

def take(name,pos,target,scale,lens=None):
    c=bpy.data.cameras.new(name);o=linked(name,c,SET);scene.camera=o
    o.location=gl(pos)
    o.rotation_euler=(Vector(gl(target))-o.location).to_track_quat('-Z','Y').to_euler()
    c.clip_start=.01;c.clip_end=1000
    if lens:
        c.type="PERSP";c.lens=lens;c.sensor_width=36
    else:
        c.type="ORTHO";c.ortho_scale=scale*S

studio()
if args.view=="pair":take("Assembly",(127.,-322.,374.),(0,0,15.7),279.)
if args.view=="live":take("On the bench",(112.,-341.,364.),(0,0,24.),278.)
if args.view=="plan":take("Plan",(0.,0.,430.),(0,0,16),246.)
if args.view=="exploded":take("Exploded",(164.,-311.,307.),(0,0,119.),335.)
if args.view=="use":take("Probe",(105.,-190.,281.),(0.,0.,23.),169.)
if args.view=="edge":take("E28",(38.,-175.,110.),(0,0,4.3),89.)
if args.view=="stop":take("Section",(0.,-179.,65.),(0,0,8.6),63.)
if args.view=="align":take("Place on B and J",(122.,-263.,225.),(0.,-2.,17.5),158.)
if args.view=="seated":take("Check IO0",(1.325,1.325,430.),(1.325,1.325,36.),126.)

def callout(label,u,v,cap,mat="letters",style="black",align="LEFT",spacing=1.04):
    # Face the orthographic camera. Coordinates are drawing mm, without perspective.
    bpy.context.view_layer.update()
    cam=scene.camera
    graphic=text(label,0,0,0,cap,style,mat,align,spacing)
    graphic.location=cam.matrix_world@Vector((u*S,v*S,-.3))
    graphic.rotation_euler=cam.rotation_euler
    graphic.visible_shadow=False
    graphic.visible_diffuse=False
    graphic.visible_glossy=False

if args.view=="stop":
    callout("01   /   REST",-26.1,13.55,.96)
    callout("02   /   LIMIT",2.5,13.55,.96)
    callout("0.40 mm   /   CAP TO LIMIT",-26.1,-11.3,.80)
    callout("0.55 mm   /   PAD AT REST",-26.1,-13.55,.80,"elastomer")
    callout("0.25 mm   /   SWITCH TRAVEL",2.5,-11.3,.80)
    callout("0.15 mm   /   PAD COMPRESSION",2.5,-13.55,.80,"elastomer")
if args.view=="edge":
    callout("N    /    SPRING",-36.4,21.04,1.08)
    callout("S    /    TARGET",-36.4,-21.04,1.08)
    callout("E28     2  x  14      /      2.00 mm",36.4,-21.04,.91,"letters",align="RIGHT")
for area in bpy.context.screen.areas if bpy.context.screen else []:
    if area.type=="VIEW_3D":
        area.spaces.active.region_3d.view_perspective="CAMERA"
        area.spaces.active.overlay.show_overlays=False
        area.spaces.active.shading.color_type='MATERIAL'
image_name="G1-"+args.view+".png"
scene["revision"]=D["revision"]
scene["mm_per_scene_unit"]=1./S
scene["presentation_scope"]="Parametric G1 geometry. Finishes, removable leads and chip bodies are illustrative."
if args.save:
    bpy.context.preferences.filepaths.save_version=0
    scene.render.filepath="//"+image_name
    bpy.ops.wm.save_as_mainfile(filepath=str((args.output/("G1-"+args.view+".blend")).resolve()),compress=True)
scene.render.filepath=str((args.output/image_name).resolve())
print("objects",len(bpy.data.objects),"render",scene.render.filepath,flush=True)
if not args.only_scene:bpy.ops.render.render(write_still=True)
