"""G1 hardware build. Run with KiCad's Python and KL set to KiCad SharedSupport.
A board is never silently overwritten. Use --fresh only for an unrouted layout,
--session FILE with a session exported against the same component positions,
or --reuse-copper to refresh the component data of an existing routed project.
"""
import argparse, csv, importlib, json, math, os, re, sys
from collections import defaultdict
from pathlib import Path
from uuid import uuid5, NAMESPACE_URL
HERE=Path(__file__).resolve().parent
HW=HERE.parent
sys.path.insert(0,str(HW))
from design.interface import Circuit, assign_roles
from design.common import connector, GEO, LOCAL_MODELS
from footprints import build_lib
LIB=HW/'G1.pretty'
KROOT=Path(os.getenv('KL','/Applications/KiCad/KiCad.app/Contents/SharedSupport'))

def idof(*args):
    return str(uuid5(NAMESPACE_URL,'g1/01/'+'/'.join(map(str,args))))

def circuit(name):
    c=Circuit(name)
    connector(c)
    importlib.import_module('design.'+name).populate(c)
    if name=='base':
        from design import power
        power.populate(c)
    assign_roles(c)
    return c

def writecsv(path,fields,lines):
    with path.open('w',encoding='utf-8',newline='') as fd:
        w=csv.writer(fd,lineterminator='\n')
        w.writerow(fields.split())
        w.writerows(lines)

def netinfo(c,folder):
    nets=defaultdict(list)
    for a in c.parts.values():
        for p,(s,n) in a.pins.items():
            if n is not None:nets[n].append((a.ref,p,s))
    writecsv(folder/'pins.csv','net ref pin function',(
        (net,ref,pin,sig) for net in sorted(nets) for ref,pin,sig in nets[net]))
    # 'fitted' describes the union design. For an actual stack use just one
    # assembly column across the three sheets. J7 and J8 are mutually exclusive.
    writecsv(folder/'bom.csv','ref value footprint lcsc sheet fitted fit_core fit_io source notes',(
        (a.ref,a.value,a.fp,a.lcsc,a.pg, int(not a.dnp),
         int(not a.dnp and c.name!='io' and (c.name!='base' or a.ref!='J7')),
         int(not a.dnp and c.name!='core' and (c.name!='base' or a.ref!='J8')),a.url,a.note)
        for a in c.parts.values()))
    solo={n:p[0][:2] for n,p in nets.items() if len(p)==1}
    print(c.name,len(c.parts),'footprints,',len(nets),'nets. Singleton nets:',solo,flush=True)
    return nets

def project(c,folder,layers,pages):
    # Keep KiCad defaults for all checks, no DRC exclusions. Production stackup is not specified.
    mintrace,spacing,via,drill={
        'io':(.125,.125,.5,.25), 'core':(.1,.1,.45,.2), 'base':(.1,.1,.35,.15),
    }[c.name]
    project=folder/(c.name+'.kicad_pro')
    data=json.loads(project.read_text()) if project.exists() else {}
    ds=data.setdefault('board',{}).setdefault('design_settings',{})
    ds.setdefault('rules',{}).update(min_track_width=mintrace,min_clearance=spacing,
        min_copper_edge_clearance=.3,min_hole_clearance=.20,min_hole_to_hole=.25,
        min_via_diameter=via,min_via_annular_width=.1,min_through_hole_diameter=drill)
    ds['track_widths']=[0.0,mintrace,.15,.20,.25,.35,.5,.75,1.0]
    ds['via_dimensions']=[{'diameter':0,'drill':0},{'diameter':via,'drill':drill}]
    if c.name=='base':
        ds['via_dimensions'].extend([{'diameter':.4,'drill':.2},{'diameter':.45,'drill':.2}])
    nc=data.setdefault('net_settings',{})
    nc['meta']={'version':4}
    def netclass(name,w,v,d):
        return dict(name=name,clearance=spacing,track_width=w,via_diameter=v,via_drill=d,
                    diff_pair_width=.14,diff_pair_gap=.16,diff_pair_via_gap=.25,
                    pcb_color='rgba(0, 0, 0, 0.000)',schematic_color='rgba(0, 0, 0, 0.000)',
                    microvia_diameter=.3,microvia_drill=.1,bus_width=12,wire_width=6,line_style=0)
    nc['classes']=[netclass('Default',mintrace,via,drill),netclass('Supply',.2,.5,.25),
                   netclass('Trunk',.55,.6,.3)]
    nc['netclass_patterns']=[dict(netclass='Supply',pattern=n) for n in
        ['F_MAIN_3V3','F_MAIN_5V','SW3V3','SW1V1','AON3V3','FP3V3','FP1V2','SYS5','ID_3V3',
         'NIC_5V','HUB_1V2','HUB_3V3','NIC_1V0','NIC_3V3','PD_3V3','*_APWR','*_AUX','*_A_SEND','AON_IN','AON3V3_SW','SW3V3_SW']]+[
        dict(netclass='Trunk',pattern=n) for n in ['BUS20','ROOT20','*_MAIN','*_MP','PD_VBUS','FUSED20','PD_MOUT','LOCAL20','*_M_SRC','*_M_SEND','SW5']]
    data.setdefault('meta',{}).update(filename=project.name,version=1)
    data['sheets']=[[idof(c.name,'root'),'Root']]+[[pid,pg] for (pid,pg) in pages]
    project.write_text(json.dumps(data,indent=2,ensure_ascii=False)+'\n')
    (folder/'fp-lib-table').write_text('(fp_lib_table\n  (version 7)\n  (lib (name "G1")(type "KiCad")(uri "'+chr(36)+'{KIPRJMOD}/../../G1.pretty")(options "")(descr "G1 mating and device footprints"))\n)\n')

def mm(n):return round(n*1e-6,6)
def vec(x,y):return k.VECTOR2I(round(x*1e6),round(y*1e6))
def bounds(items):
    boxes=[a.GetBoundingBox() for a in items]
    if not boxes:return None
    return tuple(mm(q) for q in (min(b.GetLeft() for b in boxes),min(b.GetTop() for b in boxes),
                                   max(b.GetRight() for b in boxes),max(b.GetBottom() for b in boxes)))
def union(l,r):
    if not l:return r
    if not r:return l
    return min(l[0],r[0]),min(l[1],r[1]),max(l[2],r[2]),max(l[3],r[3])
def expand(rect,d):
    x,y,X,Y=rect
    return (x-d,y-d,X+d,Y+d)
def translate(rect,x,y):
    u,v,U,V=rect
    return (u+x,v+y,U+x,V+y)
def overlaps(l,r):
    return l[0]<r[2] and l[1]<r[3] and r[0]<l[2] and r[1]<l[3]

def body(h,fp,box):
    # Nominal package proxy dimensions for clearance inspection only.
    a,b,X,Y=box
    w,d=X-a,Y-b
    height=h.height or next((v for key,v in [
        ('TestPoint',.01),('0402',.5),('0603',.85),('0805',1.25),('1206',1.5),('1210',2.1),
        ('SOT-23',1.25),('SOIC-',1.75),('SOP-',1.2),('QFP-',1.6),('SOD-',1.1),
        ('QFN-',1.0),('Crystal',1.1),('H2424',6.2)] if key in h.fp),1.4)
    if h.fp=='G1:M25':height=0
    if h.fp=='G1:Socket_1x10':w,d=25.4,2.54
    if h.fp=='G1:H2424-R':w,d=18.10,12.15
    if h.fp.startswith(('G1:JR28','G1:F24')):w,d=(28 if h.fp.startswith('G1:JR28') else 24),4
    return w,d,height

def prepare(c,board):
    cache={};fps={};boxes={};physical={}
    for a in c.parts.values():
        if a.fp not in cache:
            lib,name=a.fp.split(':')
            where=HW/(lib+'.pretty') if lib in ('G1','G2') else KROOT/'footprints'/(lib+'.pretty')
            if not (where/(name+'.kicad_mod')).exists():raise FileNotFoundError((a.ref,where,name))
            orig=k.FootprintLoad(str(where),name)
            if not orig:raise RuntimeError(a.fp)
            orig.SetFPID(k.LIB_ID(lib,name))
            if a.fp in LOCAL_MODELS:
                if len(orig.Models())!=1:raise ValueError(('model count',a.fp))
                orig.Models()[0].m_Filename='${KIPRJMOD}/../../G1.3dshapes/'+LOCAL_MODELS[a.fp]+'.step'
            if a.fp in getattr(c,'model_overrides',{}):
                if len(orig.Models())!=1:raise ValueError(('model count',a.fp))
                orig.Models()[0].m_Filename=c.model_overrides[a.fp]
            cache[a.fp]=orig
        f=k.FOOTPRINT(cache[a.fp])
        for index,it in enumerate([f,*f.Pads(),*f.GraphicalItems(),*f.GetFields()]):
            it.SetUuidDirect(k.KIID(idof(c.name,a.ref,"fp",index)))
        board.Add(f)
        f.SetReference(a.ref);f.SetValue(a.value)
        f.Reference().SetVisible(False);f.Value().SetVisible(False)
        f.SetDNP(a.dnp)
        f.SetExcludedFromBOM(a.ref.startswith('TP'))
        for key,val in [('LCSC',a.lcsc),('Description',a.note),('Datasheet',a.url)]:
            f.SetField(key,val)
            f.GetField(key).SetVisible(False)
            f.GetField(key).SetUuidDirect(k.KIID(idof(c.name,a.ref,'prop',key)))
        numbered=set(p.GetNumber() for p in f.Pads() if p.GetNumber())
        if set(a.pins)!=numbered:
            raise ValueError((a.ref,a.fp,'pin map mismatch',set(a.pins)-numbered,numbered-set(a.pins)))
        # Measurement before flipping / rotation yields unrotated body dimensions for CAD.
        fab=bounds(t for t in f.GraphicalItems() if t.GetLayer()==k.F_Fab and 'TEXT' not in t.GetClass())
        w,d,h=body(a,f,fab or bounds(f.Pads()) or (-1,-1,1,1))
        w,d=getattr(c,'body_dimensions',{}).get(a.ref,(w,d))
        if a.side=='B':f.Flip(vec(0,0),k.FLIP_DIRECTION_TOP_BOTTOM)
        f.SetOrientationDegrees(a.rot)
        fab=bounds(t for t in f.GraphicalItems() if t.GetLayer() in (k.F_Fab,k.B_Fab) and 'TEXT' not in t.GetClass())
        pads=bounds(f.Pads())
        courty=bounds(t for t in f.GraphicalItems() if t.GetLayer() in (k.F_CrtYd,k.B_CrtYd))
        b=union(courty,expand(union(fab,pads),.19))
        if not b:raise ValueError('empty land pattern '+a.ref)
        both=any(p.GetDrillSize().x>0 for p in f.Pads())
        envelope=fab or pads
        cx=(envelope[0]+envelope[2])/2;cy=(envelope[1]+envelope[3])/2
        physical[a.ref]=(cx,cy,w,d,h)
        boxes[a.ref]=(b,both)
        fps[a.ref]=f
    return fps,boxes,physical

class Occupancy:
    """Small spatial hash for deterministic two-sided courtyard packing."""
    def __init__(self):self.units=defaultdict(list)
    def cells(self,box,side):
        for s in side:
            for i in range(math.floor(box[0]/6),1+math.floor(box[2]/6)):
                for j in range(math.floor(box[1]/6),1+math.floor(box[3]/6)):
                    yield s,i,j
    def check(self,box,side):
        for key in self.cells(box,side):
            for b,ref in self.units[key]:
                if overlaps(box,b):return ref
    def add(self,box,side,ref):
        for key in self.cells(box,side):
            self.units[key].append((box,ref))

def walk(x,y,step=.4):
    yield x,y
    r=1
    while r<235:
        for i in range(r+1):
            for u,v in ((i,r),(r,-i),(-i,-r),(-r,i)):
                yield round(x+step*u,4),round(y+step*v,4)
                if i and i<r:yield round(x+step*v,4),round(y+step*u,4)
        r+=1

def place(c,folder,fps,boxes,physical):
    m=Occupancy();xy={};assembly=[];homes={}
    reserved=Occupancy()
    for area,layers,label in getattr(c,'reserved',()):
        reserved.add(area,layers,label)
    def sortkey(a):
        (x,y,X,Y),both=boxes[a.ref]
        rank=9
        if c.name=='base':
            # Floorplan large devices first, then keep converter, input
            # protection and shunts together before packing digital glue.
            if a.ref in ('U1','U50','U850','T1','T2','T3','T4','T5'):rank=0
            elif a.pg in ('Local 5V','Local fuse','Root power','Management','Switch 3V3','Main outputs'):rank=1
            elif a.pg.startswith('Edge ') or a.ref in ('Y1','Y50','Y820','L80'):rank=2
            elif a.pg in ('Guard decoupling','Switch supplies','Controller','Guard sequence'):rank=3
            elif a.pg in ('Current N','Current E','Current S','Current W','Cold bias','Parent latch','Port voltage'):rank=4
            elif a.pg.startswith('Isolation '):rank=5
        return (not a.fixed, not both, rank,-((X-x)*(Y-y)),a.ref)
    order=sorted(c.parts.values(),key=sortkey)
    companions=defaultdict(list)
    if c.name=='base':
        # Reserve each local bypass immediately. Waiting until every logic IC is
        # placed leaves little usable perimeter around a high-density block.
        followers=set()
        for a in order:
            if not a.ref.startswith('C') or not a.value.startswith(('100n','1u ','4u7 ')):continue
            parents=[p for p in order if p.pg==a.pg and p.side==a.side and p.ref.startswith(('U','Y'))]
            if not parents:continue
            owner=min(parents,key=lambda p:math.hypot(p.x-a.x,p.y-a.y))
            if math.dist((owner.x,owner.y),(a.x,a.y))<6.5:
                companions[owner.ref].append(a);followers.add(a.ref)
        order=[p for a in order if a.ref not in followers for p in [a,*companions[a.ref]]]
    for a in order:
        b,both=boxes[a.ref]
        # A through-hole side adapter only occupies its tails on the rear.
        # Its full front envelope remains a keepout on the mounting side.
        rear=getattr(c,'tail_envelopes',{}).get(a.ref)
        layers='FB' if both and rear is None else a.side
        # Move bypass components along with their nearest large device when it was displaced.
        target=(a.x,a.y)
        candidates=[(math.dist(target,(u,v)),dx,dy) for u,v,dx,dy,pg,side in homes.values() if pg==a.pg and a.side==side]
        if candidates and a.ref[0] in 'RC' and not a.fixed:
            dist,dx,dy=min(candidates)
            if dist<8:target=(a.x+dx,a.y+dy)
        for x,y in walk(*target):
            area=translate(b,x,y)
            if a.fixed:
                hit=m.check(area,layers)
                if hit:raise ValueError((a.ref,'fixed component overlap',area,hit))
                break
            if min(area[:2])<4.65 or max(area[2:])>101.35:continue
            if not m.check(area,layers) and not reserved.check(area,layers):break
        else:raise ValueError(('packing failed',a.ref))
        if rear is not None:
            if not a.fixed or not both or layers!='F':raise ValueError(a.ref)
            if m.check(rear,'B'):raise ValueError(('tail overlap',a.ref,m.check(rear,'B')))
            m.add(expand(rear,.08),'B',a.ref)
        if a.ref.startswith(('U','T','Y')):homes[a.ref]=(a.x,a.y,x-a.x,y-a.y,a.pg,a.side)
        m.add(expand(area,.08),layers,a.ref)
        xy[a.ref]=(x,y)
        fps[a.ref].SetPosition(vec(x,y))
        fps[a.ref].SetLocked(a.ref in c.locks if hasattr(c,'locks') else a.fixed)
        cx,cy,w,d,h=physical[a.ref]
        pcb=GEO['pcbs']['base' if c.name=='base' else 'upper']
        side=a.side
        z=pcb['z']+pcb['thickness'] if side=='F' else pcb['z']-h
        row=(a.ref,a.value,a.fp,*[round(v,4) for v in (x+cx,y+cy,z,w,d,h,a.rot)],side,
            int(not a.dnp),round(x,6),round(y,6),round(math.hypot(x-a.x,y-a.y),2))
        assembly.append(row)
    writecsv(folder/'placement.csv','ref value footprint x_mm y_mm z_mm width_mm depth_mm height_mm rot_deg side fitted anchor_x_mm anchor_y_mm moved_mm',
        sorted(assembly))
    print('Displacement > 8 mm:',[(r[0],r[-1]) for r in assembly if r[-1]>8][:20],flush=True)
    return xy


def outline(board,c):
    geom=GEO['pcbs']
    v=geom['xy'][0];span=geom['size'][0];r=geom['corner_r'];f=v+span
    a=v+r;b=f-r;m=r/math.sqrt(2)
    loop=[[(a,v),(b,v)],[(b,v),(b+m,a-m),(f,a)],[(f,a),(f,b)],[(f,b),(b+m,b+m),(b,f)],
          [(b,f),(a,f)],[(a,f),(a-m,b+m),(v,b)],[(v,b),(v,a)],[(v,a),(a-m,a-m),(a,v)]]
    for i,seg in enumerate(loop):
        shape=k.PCB_SHAPE(board,k.SHAPE_T_ARC if len(seg)==3 else k.SHAPE_T_SEGMENT)
        if len(seg)==3:shape.SetArcGeometry(*(vec(*pt) for pt in seg))
        else:shape.SetStart(vec(*seg[0]));shape.SetEnd(vec(*seg[-1]))
        shape.SetUuidDirect(k.KIID(idof(c.name,'edge',i)))
        shape.SetLayer(k.Edge_Cuts);shape.SetWidth(100000);board.Add(shape)
    for i,(x,y) in enumerate(geom['mounts']):
        area=k.ZONE(board);area.SetIsRuleArea(True);area.SetDoNotAllowTracks(True)
        area.SetDoNotAllowZoneFills(True);area.SetDoNotAllowVias(True)
        area.SetDoNotAllowPads(False);area.SetDoNotAllowFootprints(False)
        area.SetLayerSet(k.LSET.AllCuMask(board.GetCopperLayerCount()))
        pts=k.VECTOR_VECTOR2I()
        for j in range(32):
            angle=j*math.pi/16
            pts.append(vec(x+3.75*math.cos(angle),y+3.75*math.sin(angle)))
        area.AddPolygon(pts)
        area.SetUuidDirect(k.KIID(idof(c.name,'mount',i)))
        board.Add(area)
    def label(x,y,s,h=1.0,back=False):
        txt=k.PCB_TEXT(board)
        txt.SetText(s);txt.SetLayer(k.B_SilkS if back else k.F_SilkS);txt.SetPosition(vec(x,y))
        if back:txt.SetMirrored(True)
        txt.SetTextSize(vec(h,h));txt.SetTextThickness(round(h*135000))
        txt.SetUuidDirect(k.KIID(idof(c.name,'silk',s)))
        board.Add(txt)
    for legend in getattr(c,'silk_labels',()):
        label(*legend)
    if c.name=='io':
        label(53,96,'G1    /    IO - 08       +       01     REV A       /       3V3 ONLY',1.15)
        label(53,7.45,'G    0    1    2    3    4    5    6    7    G',.82)
        label(52,23,'01          GUIDE   A         /         30',.85)
        label(52,91,'01          GUIDE   B         /         30',.85)
        label(53,60,'BB400   /   PASSIVE      +      DO NOT POWER THE DUT HERE',1.2)
    elif c.name=='base':
        # Two short north-side MDI pairs use In3 and reference this In4 ground
        # patch. Keep control tracks outside its perimeter. Vias are permitted.
        fence=k.ZONE(board);fence.SetLayer(k.In4_Cu);fence.SetIsRuleArea(True)
        fence.SetDoNotAllowTracks(True);fence.SetDoNotAllowVias(False)
        fence.SetDoNotAllowZoneFills(False);fence.SetDoNotAllowPads(False)
        fence.SetDoNotAllowFootprints(False)
        pts=k.VECTOR_VECTOR2I()
        for a,b in ((48,34.6),(62,34.6),(62,45),(48,45)):pts.append(vec(a,b))
        fence.AddPolygon(pts);fence.SetUuidDirect(k.KIID(idof('base','reference')))
        board.Add(fence)

def plane(board,signal,layer,rect=(4,4,102,102),priority=0,clearance=200000,*,polygon=None):
    zone=k.ZONE(board)
    zone.SetLayer(layer)
    zone.SetNet(board.FindNet(signal))
    thickness=180000 if polygon else 150000
    if signal=='GND' and board.GetCopperLayerCount() in (6,10):
        # Preserve a copper web through the USB and MDI fan-outs. Only the
        # reference pours use this setting. Hole clearance still applies.
        clearance,thickness=120000,110000
    zone.SetMinThickness(thickness);zone.SetLocalClearance(clearance)
    zone.SetAssignedPriority(priority)
    zone.SetIslandRemovalMode(k.ISLAND_REMOVAL_MODE_ALWAYS)
    zone.SetPadConnection(k.ZONE_CONNECTION_FULL)
    v=k.VECTOR_VECTOR2I()
    x0,y0,x1,y1=rect
    for x,y in polygon or [(x0,y0),(x1,y0),(x1,y1),(x0,y1)]:v.append(vec(x,y))
    zone.AddPolygon(v)
    zone.SetUuidDirect(k.KIID(idof('local' if polygon else 'plane',signal,layer)))
    board.Add(zone)

def local_power(board):
    # Quieter low-voltage feeds occupy the centre, leaving the edge supplies
    # and the U332 / L301 trunks continuous. The P0 reference has priority 5.
    for rail,level,points in [
        ('AON3V3',k.In4_Cu,[(15,25),(25,25),(25,13),(81,13),(81,26),
                             (60,26),(60,32),(39,32),(39,56),(15,56)]),
        ('SW3V3',k.In4_Cu,[(39.6,33),(61,33),(61,26.6),(82.4,26.6),
                            (82.4,42.7),(68.6,42.7),(68.6,64.1),(39.6,64.1)]),
        ('SW1V1',k.In5_Cu,[(41.8,36.5),(64.6,36.5),(64.6,62.9),(41.8,62.9)]),
        ('FP3V3',k.In5_Cu,[(56.8,19.4),(90,19.4),(90,29.5),(81.6,29.5),(81.6,33.3),
                            (90,33.3),(90,51.6),(65.2,51.6),(65.2,35.9),(56.8,35.9)]),
    ]:
        plane(board,rail,level,priority=3,clearance=160000,polygon=points)

def reuse_copper(board, path):
    """Transfer all routing, including capped vias, without modifying any pad or its net."""
    if not path.is_file():raise FileNotFoundError(path)
    old=k.LoadBoard(str(path.resolve()))
    def xy(p):return p.x,p.y
    def pads(b):
        result={}
        for f in b.GetFootprints():
            result[f.GetReference()]=sorted(
                (p.GetNumber(),p.GetNetname(),xy(p.GetPosition()),xy(p.GetDrillSize()),
                 xy(p.GetSize()),p.GetShape(),round(p.GetOrientationDegrees(),5)%360,
                 tuple(layer for layer in p.GetLayerSet().CuStack() if b.IsLayerEnabled(layer)))
                for p in f.Pads())
        return result
    before,after=pads(old),pads(board)
    diff=sorted(r for r in set(before)|set(after) if before.get(r)!=after.get(r))
    if old.GetCopperLayerCount()!=board.GetCopperLayerCount() or diff:
        detail=next(((a,b) for r in diff for a,b in zip(before.get(r,[]),after.get(r,[])) if a!=b),None)
        raise ValueError(('copper incompatible: layer count or pad changes',diff,detail))
    def copy_item(item):
        # Copy the whole object rather than rebuilding segments. Preserve layer
        # spans, mask options, via fill, UUID, locks and zone overrides.
        obj=k.Cast_to_ZONE(item.Duplicate(False)) if item.GetClass()=='ZONE' else item.Duplicate()
        obj.SetParent(board)
        obj.SetUuidDirect(item.m_Uuid)
        net=board.FindNet(item.GetNetname())
        if not net:raise ValueError(('missing copper net',item.GetNetname()))
        obj.SetNet(net)
        board.Add(obj)
    for track in old.GetTracks():copy_item(track)
    for zone in old.Zones():
        if not zone.GetIsRuleArea():copy_item(zone)
    if len(board.GetTracks())!=len(old.GetTracks()):raise ValueError('lost copper')
    print('Preserved',len(board.GetTracks()),'tracks and vias',flush=True)

def layout(c,folder,nets,layers,sheets,args):
    global k
    import pcbnew as k
    path=folder/(c.name+'.kicad_pcb')
    board=k.BOARD()
    board.SetFileName(str(path))
    board.SetCopperLayerCount(layers)
    outline(board,c)
    netcodes={}
    for n in sorted(nets):
        ni=k.NETINFO_ITEM(board,n);board.Add(ni);netcodes[n]=ni
    fps,boxes,physical=prepare(c,board)
    place(c,folder,fps,boxes,physical)
    for ref,f in fps.items():
        a=c.parts[ref]
        root,pg,fn=sheets[ref]
        f.SetPath(k.KIID_PATH(root))
        f.SetSheetname(pg);f.SetSheetfile(fn)
        for p in f.Pads():
            n=p.GetNumber()
            if n:
                sig,net=a.pins[n]
                p.SetPinFunction(sig);p.SetPinType(a.roles.get(n,'passive'))
                if net is None:
                    net=f'unconnected-({ref}-{sig}-Pad{n})'.replace('/','{slash}')
                    if net not in netcodes:
                        ni=k.NETINFO_ITEM(board,net);board.Add(ni);netcodes[net]=ni
                p.SetNet(netcodes[net])
    if args.reuse_copper:
        reuse_copper(board,path)
    else:
        plane(board,'GND',k.In1_Cu)
        if layers==4:
            plane(board,'F_MAIN_3V3',k.In2_Cu)
        else:
            plane(board,'GND',getattr(k,f'In{layers-2}_Cu'))
        if hasattr(c,'power_planes'):
            c.power_planes(board,k,plane)
        elif c.name=='base':
            # Dedicated inner power layers. Neither is shared with routed
            # signals. EF_RTN is the isolated thermal return of U302 only.
            plane(board,'BUS20',k.In4_Cu,clearance=250000)
            plane(board,'EF_RTN',k.In4_Cu,(47.6,75.2,55.4,82.1),5,300000)
            plane(board,'SYS5',k.In5_Cu)
            plane(board,'GND',k.In4_Cu,(47.8,34.4,62.2,45.2),5)
            local_power(board)
        if c.name in ('base','core'):
            import critical
            critical.seed(board,k,vec,idof,c.name,thermal=getattr(c,'thermal',None))
    if args.session:
        if not k.ImportSpecctraSES(board,str(args.session.resolve())):raise RuntimeError('SES import failed')
        for track in board.GetTracks():
            if track.GetClass()=='PCB_TRACK':
                track.SetWidth(max(track.GetWidth(),125000 if c.name=='io' else 100000))
    if not k.SaveBoard(str(path),board,True):raise IOError(path)
    if args.dsn:
        # Reload with project netclasses and board rules.
        actual=k.LoadBoard(str(path))
        if not k.ExportSpecctraDSN(actual,str(args.dsn.resolve())):raise IOError(args.dsn)
        # The KiCad exporter labels every plane as signal. An auto-router may
        # then cut long slots through USB and MDI return paths. Reserve planes.
        data=args.dsn.read_text()
        signals=[]
        for i in range(1,layers-1):
            reserved={1,layers-2}
            if c.name=='base':reserved.update((4,5))
            if i not in reserved:
                signals.append(f'In{i}.Cu')
                continue
            layer=f'(layer In{i}.Cu\n      (type signal)'
            if layer not in data:raise ValueError('KiCad DSN layer syntax changed')
            data=data.replace(layer,layer.replace('type signal','type power'))
        legal=' '.join(['F.Cu',*signals,'B.Cu'])
        data=data.replace('(circuit\n        (use_via',f'(circuit\n        (use_layer {legal})\n        (use_via')
        args.dsn.write_text(data)
    print(path,flush=True)

def main():
    import schematic
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('name',choices=['base','core','io'])
    ap.add_argument('--out',type=Path,default=HW/'output')
    action=ap.add_mutually_exclusive_group()
    action.add_argument('--fresh',action='store_true',help='create unrouted PCB, replacing any existing copper')
    action.add_argument('--reuse-copper',action='store_true',help='preserve tracks and planes after validating pad geometry and nets')
    ap.add_argument('--dsn',type=Path,help='with --fresh, write a routing exchange file')
    action.add_argument('--session',type=Path,help='replace PCB and load the selected reviewed Specctra session')
    args=ap.parse_args()
    folder=args.out/args.name
    folder.mkdir(parents=True,exist_ok=True)
    c=circuit(args.name)
    layers={'base':10,'core':6,'io':4}[args.name]
    build_lib(LIB)
    nets=netinfo(c,folder)
    sheets,pages=schematic.generate(c,folder,idof)
    project(c,folder,layers,pages)
    if args.fresh or args.session or args.reuse_copper:
        layout(c,folder,nets,layers,sheets,args)
    elif args.dsn:ap.error('--dsn needs --fresh or --session')
    else:print('Schematic and BOM only. Existing PCB preserved.')

if __name__=='__main__':main()

