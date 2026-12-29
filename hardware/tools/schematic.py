"""Hierarchical KiCad schematic writer for the pin-level electrical source.
Symbols are embedded and mirrored into an editable project-local symbol library.
"""
import hashlib,json,math,re
from collections import defaultdict, namedtuple
from functools import lru_cache
from itertools import product

STEP = 1.27  # circuit coordinates are integer 50 mil grid units, drawing furniture in mm

def q(s):return json.dumps(str(s),ensure_ascii=False)
def style(size=1.27,align='',hide=False):
    return (f'(effects(font(size {size} {size}))'+(f'(justify {align})' if align else '')+
        ('(hide yes)' if hide else '')+')')
def xy(x,y):return f'{x:.4f} {y:.4f}'
def prop(name,value,x,y,hide=False,size=1.27,align=''):
    return f'(property {q(name)} {q(value)} (at {xy(x,y)} 0) {style(size,align,hide)})'
def title(pic,page,uid,paper='A3',gen='G1'):
    return f'''(kicad_sch (version 20250114) (generator "g1")
  (uuid "{uid}") (paper "{paper}")
  (title_block (title {q(gen+"  /  "+pic.upper()+"    "+page)}) (date "2026-12-29") (rev "01")
    (company "{gen}   /   electrical development")
    (comment 1 "Prototype review only. See BOM notes and pin audit before use."))
'''
def rectangle(x,y,X,Y,fill='background'):
    return f'(rectangle (start {xy(x,y)})(end {xy(X,Y)})(stroke(width 0.254)(type default))(fill(type {fill})))'
def line(*points,fill='none'):
    return ('(polyline(pts'+''.join(f'(xy {xy(x,y)})' for x,y in points)+
            f')(stroke(width 0.254)(type default))(fill(type {fill})))')

def pin_key(s):
    return [int(n) if n.isdigit() else n for n in re.split(r'(\d+)',s)]

class Symbol:
    def __init__(self,a,gen='G1'):
        self.gen=gen
        self.a=a
        self.t=re.sub('[0-9].*','',a.ref)
        pins=sorted(a.pins,key=pin_key)
        passive=len(pins)==2 and self.t in ('R','C','L','D','FB','F')
        self.compact=passive or self.t in ('TP','H')
        half=(len(pins)+1)//2
        longest=max([len(a.pins[n][0]) for n in pins]+[3])
        self.h=1.27 if passive else 1.27*max(half+1,3)
        self.w=2.54 if self.compact else 1.27*max(8,math.ceil(longest*.95)+4)
        self.len=2.54
        self.ports=[]
        for i,n in enumerate(pins):
            name,net=a.pins[n]
            sign=1 if i>=half else -1
            y=1.27*(half-1)-2.54*(i%half)
            self.ports.append((n,name,net,sign*(self.w+self.len),y,180 if sign==1 else 0))
        desc=[self.t,[(n,name,a.roles.get(n,'passive')) for n,name,*_ in self.ports]]
        self.key=self.t+'_'+hashlib.sha256(json.dumps(desc).encode()).hexdigest()[:10]
        # Keep identity tied to the physical pins and roles, not to the layout.
        # Functional rows expose real pin numbers even when package order is unhelpful.
        def rows(left, right, hh, hw):
            if set(map(str, left)) | set(map(str, right)) != set(pins) or len(left)+len(right)!=len(pins):
                raise ValueError(("bad functional symbol",a.ref))
            self.h,self.w=hh*STEP,hw*STEP
            self.ports=[]
            for face,side in ((-1,left),(1,right)):
                for num,dy in side.items():
                    n=str(num)
                    self.ports.append((n,*a.pins[n],face*(self.w+self.len),-dy*STEP,180 if face>0 else 0))
        if self.t=='RN' and a.value.startswith('YC124-'):
            rows({1:-6,2:-2,3:2,4:6},{8:-6,7:-2,6:2,5:6},8,9)
        elif a.value=='WSK2512R0100DEA':
            rows({1:-8,4:8},{2:-8,3:8},10,7)
        elif a.value=='SN74LV595APWR':
            y=list(range(-28,29,8))
            rows(dict(zip([14,11,12,10,13,9,16,8],y)),dict(zip([15,1,2,3,4,5,6,7],y)),30,10)
        elif a.value=='INA226AIDGSR':
            rows({10:-8,9:8},dict(zip([6,7,8,5,4,1,2,3],[-11,-8,-5,-2,1,5,8,11])),13,9)
        elif gen in ('G2','G2S') and a.value=='LS2406ERQ23':
            rows({6:-11,16:-8,4:-5,5:-2,1:1,2:4,3:7,13:10},
                 {8:-11,14:-8,7:-5,15:-2,9:1,10:4,11:7,12:10},13,9)
        elif gen in ('G2','G2S') and a.value=='TVS2200DRVR':
            rows({1:-4,2:-1,3:2,7:5},{4:-3,5:0,6:3},7,10)
        elif a.value=='H2424-R':
            numbers={name:num for num,(name,_) in a.pins.items()}
            def winding(side):
                return {numbers[side+lane+kind]:12*i+delta-22 for i,lane in enumerate('ABCD')
                        for kind,delta in [('P',0),('N',3),('CT',8)]}
            rows(winding('LINE_'),winding('PHY_'),24,13)
        elif a.value=='TCA9539PWR':
            rows(dict(zip([22,23,1,3,4,5,6,7,8,9,10,11],range(-17,17,3))),
                 dict(zip([24,12,2,21,13,14,15,16,17,18,19,20],range(-17,17,3))),19,10)
        elif a.value=='SN74LVC244APWR':
            rows(dict(zip([1,19,2,4,6,8,11,13,15,17],range(-14,14,3))),
                 dict(zip([20,10,18,16,14,12,9,7,5,3],range(-14,14,3))),16,9)
        elif not self.compact and 2 < len(pins) <= 32:
            ys=[3*i-(3*(half-1)//2) for i in range(half)]
            rows(dict(zip(pins[:half],ys)),dict(zip(pins[half:],ys)),
                 max(4,2+max(map(abs,ys))),round(self.w/STEP))

    def definition(self,internal):
        lib=(self.gen+'_' if internal else '')+self.key
        name=self.gen+':'+self.key if internal else self.key
        head=f'(symbol {q(name)} (pin_names(offset 0.635)'+('(hide yes)' if self.compact else '')+')'
        if self.compact:head+='(pin_numbers(hide yes))'
        head+='(exclude_from_sim no)(in_bom yes)(on_board yes)'
        head+=prop('Reference',self.t,0,self.h+5.08)+prop('Value',self.t,0,self.h+2.54)
        head+=prop('Footprint','',0,0,True)+prop('Datasheet','',0,0,True)+prop('Description',self.gen+' electrical source / '+self.t,0,0,True)
        w,h=self.w,self.h
        if self.t=='C':
            body=line((-w,0),(-.508,0))+line((.508,0),(w,0))
            body+=line((-.508,-2),(-.508,2))+line((.508,-2),(.508,2))
        elif self.t=='D' and len(self.ports)==2:
            # K is pad 1. If a validated part reverses the numbering, reverse the graphical mark.
            sense=-1 if self.ports[0][1].upper() in ['A','ANODE'] else 1
            body=line((-w,0),(w,0))+line((-sense*1.27,-1.6),(-sense*1.27,1.6))
            body+=line((sense*1.27,-1.6),(-sense*1.27,0),(sense*1.27,1.6),(sense*1.27,-1.6))
        elif self.t=='RN' and self.a.value.startswith('YC124-'):
            body=rectangle(-w,h,w,-h)
            for dy in (-6,-2,2,6):
                y=dy*STEP
                body+=line((-5,y),(-2.54,y))+rectangle(-2.54,y+.89,2.54,y-.89,'none')+line((2.54,y),(5,y))
        elif self.t=='H':
            body='(circle (center 0 0)(radius 2.54)(stroke(width 0.635)(type default))(fill(type none)))'
        elif self.t=='TP':body=line((-w,0),(0,0),(0,1.27))+'(circle(center 0 2.032)(radius 0.762)(stroke(width 0.254)(type default))(fill(type none)))'
        elif self.t=='L':
            body=''.join(f'(arc(start {xy(x,0)})(mid {xy(x+.635,.635)})(end {xy(x+1.27,0)})(stroke(width 0.254)(type default))(fill(type none)))' for x in (-2.54,-1.27,0,1.27))
        else:body=rectangle(-w,h,w,-h,'none' if self.compact else 'background')
        head+=f'(symbol "{self.key}_0_1"{body})\n    (symbol "{self.key}_1_1"'
        for n,label,_,x,y,ang in self.ports:
            role=self.a.roles.get(n,'passive')
            head+=f'\n      (pin {role} line (at {xy(x,y)} {ang})(length {self.len}) (name {q(label)} {style(1.016)})(number {q(n)} {style(.889)}))'
        return head+'))'

    def instance(self,x,y,angle,caption,uid,project,path):
        a=self.a
        out=[f'(symbol (lib_id "{self.gen}:{self.key}") (at {xy(x,y)} {angle}) (unit 1) (exclude_from_sim no)(in_bom {"no" if self.t=="TP" else "yes"})(on_board yes)(dnp {"yes" if a.dnp else "no"})(uuid "{uid(a.ref)}")']
        def field(name,value,dx,dy,size,align='',hide=False):
            # KiCad property angles are relative to the parent symbol.
            rot=90 if angle in (90,270) else 0
            point=xy(x+dx*STEP,y+dy*STEP)
            out.append(f'(property {q(name)} {q(value)} (at {point} {rot}) {style(size,align,hide)})')
        if caption=='side':
            field('Reference',a.ref,3,-1.1,1.20,'left')
            field('Value',a.value,3,1.1,1.05,'left')
        elif caption=='inline':
            field('Reference',a.ref,-.75,-2.8,1.17,'left' if angle==180 else 'right')
            field('Value',a.value,.75,-2.8,1.05,'right' if angle==180 else 'left')
        elif self.t=='TP':
            field('Reference',a.ref,1,0,1.22,'left')
            field('Value',a.value,0,0,1.05,hide=True)
        else:
            top=-self.h/STEP
            field('Reference',a.ref,0,top-3.9,1.397)
            field('Value',a.value,0,top-1.75,1.143)
        for fieldname,value in [('Footprint',a.fp),('Datasheet',a.url),('Description',a.note),('LCSC',a.lcsc)]:
            out.append(prop(fieldname,value,x,y,True))
        for n,*_ in self.ports:
            out.append(f'(pin {q(n)} (uuid "{uid(a.ref,n)}"))')
        out.append(f'(instances(project "{project}" (path "{path}"(reference "{a.ref}")(unit 1)))))')
        return '\n    '.join(out)


INK='33 56 70'
TEAL='0 105 105'
MUTED='78 100 115'
OCHRE='152 73 18'
RULE='144 174 180'

def text(value,x,y,size,uid,color=INK,bold=False):
    font=f'(font(size {size} {size})(color {color} 1)'+('(bold yes)' if bold else '')+')'
    return (f'(text {q(value)} (exclude_from_sim no) (at {xy(x,y)} 0)'
            f'(effects{font}(justify left bottom))(uuid "{uid}"))')

def rule(x,y,X,Y,uid,color=RULE,width=.254):
    return (f'(polyline(pts(xy {xy(x,y)})(xy {xy(X,Y)}))'
            f'(stroke(width {width})(type default)(color {color} 1))(fill(type none))(uuid "{uid}"))')

def box(x,y,w,h,uid,color=RULE):
    return (f'(rectangle(start {xy(x,y)})(end {xy(x+w,y+h)})'
            f'(stroke(width 0.254)(type default)(color {color} 1))(fill(type none))(uuid "{uid}"))')

Point=namedtuple('Point','x y net')

def tag_width(net):
    return 4+math.ceil(.86*len(net or ''))

class Block:
    """One movable electrical unit. All wires and labels inherit actual pin nets.

    The only connections inferred between blocks are global labels. Local
    buses are split at each tap and checked against both endpoints before
    emission. No implicit power symbols or ERC exceptions are introduced.
    """
    def __init__(self,w,h):
        self.w,self.h=w,h
        self.parts=[]
        self.pins={}
        self.wires=[]
        self.labels=[]
        self.notes=[]

    def add(self,s,x,y,angle=0,caption='top'):
        self.parts.append((s,x,y,angle,caption))
        pins={}
        for n,_,net,dx,dy,ang in s.ports:
            u,v=round(dx/STEP),-round(dy/STEP)
            for _ in range(angle//90):u,v=v,-u
            p=Point(x+u,y+v,net)
            pins[n]=p
            self.pins[p]=(s.a.ref,n,(ang+angle)%360)
        return pins

    def wire(self,a,b):
        if not a.net or a.net!=b.net or (a.x!=b.x and a.y!=b.y):
            raise ValueError(('invalid wire',a,b))
        if a!=b:self.wires.append((a,b))
        return b

    def lead(self,p,dx=0,dy=0):
        return self.wire(p,Point(p.x+dx,p.y+dy,p.net))

    def label(self,p,side=1):
        self.labels.append((p,side))

    def rail(self,points,side=1):
        for a,b in zip(points,points[1:]):self.wire(a,b)
        end=points[-1] if side>0 else points[0]
        self.label(self.lead(end,dx=2*side),side)

    def finish(self):
        # Coalesce repeated adjacent supply pins on a single vertical bus.
        used={p for pair in self.wires for p in pair}
        groups=defaultdict(list)
        for p,(ref,n,ang) in self.pins.items():
            if not p.net or p in used:continue
            if ang not in (0,180):raise ValueError(('unwired vertical pin',ref,n))
            groups[ref,ang,p.net,p.x].append(p)
        for (_,ang,_,_),pins in groups.items():
            side=1 if ang==180 else -1
            bus=[]
            for p in sorted(pins,key=lambda p:p.y):
                if bus and p.y-bus[-1].y>3:
                    self.label(bus[-1],side)
                    bus=[]
                tip=self.lead(p,dx=2*side)
                if bus:self.wire(bus[-1],tip)
                bus.append(tip)
            self.label(bus[-1],side)
        # A label at a wire bend with a third departing line must also
        # have an explicit junction in the editable schematic.
        counts=defaultdict(int)
        for a,b in self.wires:
            counts[a]+=1
            counts[b]+=1
        for p in self.pins:counts[p]+=1
        self.dots=[p for p,n in counts.items() if n>=3]
        for p in counts:
            if not 0<=p.x<=self.w or not 0<=p.y<=self.h:
                raise ValueError(('circuit exceeds its cell',self.parts[0][0].a.ref,p,self.w,self.h))

    def render(self,x,y,uid,project,path):
        def at(p):return xy((x+p.x)*STEP,(y+p.y)*STEP)
        def local(*key):return uid(self.parts[0][0].a.ref,'drawing',*key)
        out=[]
        for sym,u,v,angle,caption in self.parts:
            out.append(sym.instance((x+u)*STEP,(y+v)*STEP,angle,caption,uid,project,path))
        for p,(ref,n,_) in self.pins.items():
            if p.net is None:out.append(f'(no_connect(at {at(p)})(uuid "{uid(ref,n,"nc")}"))')
        stubs={}
        for i,(a,b) in enumerate(self.wires):
            if a in self.pins:stubs[b]=self.pins[a][:2]
            key=uid(*self.pins[a][:2],'w') if a in self.pins else local('wire',i)
            out.append(f'(wire (pts(xy {at(a)})(xy {at(b)}))(stroke(width 0)(type default))(uuid "{key}"))')
        for i,p in enumerate(self.dots):
            out.append(f'(junction(at {at(p)})(diameter 0)(color 0 0 0 0)(uuid "{local("junction",i)}"))')
        for i,(p,direction) in enumerate(self.labels):
            angle,align=(0,'left') if direction>0 else (180,'right')
            key=uid(*stubs[p],'g') if p in stubs else local('label',i)
            out.append(f'(global_label {q(p.net)}(shape bidirectional)(at {at(p)} {angle})'
                       f'{style(1.016,align)} (uuid "{key}"))')
        for i,(s,u,v) in enumerate(self.notes):
            out.append(text(s,(x+u)*STEP,(y+v)*STEP,1.35,local('note',i),TEAL,True))
        return out


def one(s):
    left,right=[max([tag_width(net) for _,_,net,_,_,ang in s.ports if ang==side]+[4])
                for side in (0,180)]
    mw,mh=round(s.w/STEP),round(s.h/STEP)
    text_width=math.ceil(.50*len(s.a.value))+2
    x=max(mw+5+left,text_width)
    cell=Block(x+max(mw+5+right,text_width),2*mh+8)
    cell.add(s,x,mh+6)
    return cell


def bank(caps,feed=None):
    """Parallel bypass capacitors with one pair of actual rails, optionally after an inductor."""
    net=caps[0].a.pins['1'][1]
    positions=[]
    x=tag_width(feed.a.pins['1'][1])+19 if feed else tag_width(net)+3
    for c in caps:
        positions.append(x)
        x+=max(12,math.ceil(.88*len(c.a.value))+5)
    cell=Block(x+(tag_width(net)+3 if feed else 0),21 if feed else 16)
    y=12 if feed else 8
    rails=[[],[]]
    for c,u in zip(caps,positions):
        ps=cell.add(c,u,y,270,'side')
        for i in range(2):rails[i].append(cell.lead(ps[str(i+1)],dy=4*i-2))
    if feed:
        p=cell.add(feed,positions[0]-11,y-6)
        cell.wire(p['2'],rails[0][0])
    cell.rail(rails[0],1 if feed else -1)
    cell.rail(rails[1],-1)
    return cell


def ladder(parts):
    """Series R/C, divider, or LED. Each internal tap keeps its original net name."""
    start=tag_width(parts[0].a.pins['1'][1])+8
    last=parts[-1]
    end_net=last.a.pins['1' if last.t=='D' else '2'][1]
    span=max(22,max(tag_width(s.a.pins['2'][1]) for s in parts[:-1])+4)
    width=start+(len(parts)-1)*span+max(9+tag_width(end_net),len(last.a.value)+3)
    cell=Block(width,13)
    previous=None
    for i,s in enumerate(parts):
        reverse=s.t=='D'
        pins=cell.add(s,start+i*span,7,180 if reverse else 0)
        if previous:
            tap=cell.lead(previous,dx=4)
            cell.wire(tap,pins['2' if reverse else '1'])
            cell.label(cell.lead(tap,dy=3))
        previous=pins['1' if reverse else '2']
    return cell


def common_return(parts):
    """One grounded or biased leg shared by a row of independent pulls."""
    x=max(tag_width(s.a.pins['1'][1]) for s in parts)+9
    tail=tag_width(parts[0].a.pins['2'][1])
    reach=max(10,max(len(s.a.value) for s in parts)+3)
    cell=Block(x+reach+tail+4,8*len(parts)+1)
    taps=[]
    for i,s in enumerate(parts):
        pins=cell.add(s,x,6+i*8,0,'inline')
        taps.append(cell.lead(pins['2'],dx=reach-4))
    cell.rail(taps)
    return cell


def access(parts):
    x=0
    positions=[]
    for s in parts:
        x+=7 if s.t=='H' else tag_width(s.a.value)+8
        positions.append(x)
        x+=7 if s.t=='H' else 9
    cell=Block(x,11 if parts[0].t=='H' else 8)
    for s,u in zip(parts,positions):cell.add(s,u,8 if s.t=='H' else 5)
    return cell


def meter(ic,rp,rn,cap,shunt=None):
    """Four-wire sense front end. The VBUS lead is not a Kelvin lead."""
    offset=32 if shunt else 0
    cell=Block(89+offset,37)
    inp=cell.add(ic,55+offset,19)
    bridge=cell.add(cap,31+offset,19,270,'side')
    if shunt:kelvin=cell.add(shunt,23,19)
    for i,r in enumerate([rp,rn]):
        sign=2*i-1
        leg=cell.add(r,19+offset,19+sign*8)
        if shunt:
            src=cell.lead(kelvin[str(i+2)],dx=4)
            cell.wire(src,leg['1'])
            cell.label(cell.lead(src,dy=3*sign))
        tap=cell.lead(bridge[str(i+1)],dy=4*sign)
        cell.wire(leg['2'],tap)
        mid=cell.lead(tap,dx=6)
        cell.wire(mid,inp[str(10-i)])
        cell.label(cell.lead(mid,dy=3*sign),-1)
    return cell


def edge_path(shunt,tx,clamp,rx=None):
    """Rectifiers, TVS and sense strip share the board side of each E28 shunt."""
    cell=Block(86,26)
    export=cell.add(tx,23,7,180)
    measure=cell.add(shunt,64,7)
    tvs=cell.add(clamp,34,16,270,'side')
    tap=cell.lead(export['1'],dx=7)
    cell.wire(tap,tvs['1'])
    cell.label(cell.lead(tvs['2'],dy=3))
    sense=cell.lead(tap,dx=7)
    cell.label(cell.lead(sense,dy=-3),-1)
    if rx:
        take=cell.add(rx,60,21,180)
        branch=cell.lead(sense,dx=8)
        cell.wire(cell.lead(branch,dy=14),take['2'])
        cell.wire(branch,measure['1'])
    else:cell.wire(sense,measure['1'])
    return cell


def magnetics(transformer,loads):
    """Align the four line/PHY pairs even on the two rotated E28 windings."""
    cell=Block(118,68)
    pins=cell.add(transformer,56,31)
    common=[]
    ground=[]
    for pin,(_,net) in transformer.a.pins.items():
        if not net.endswith('CT'):continue
        s=loads[net]
        p=pins[pin]
        side=-1 if s.t=='R' else 1
        part=cell.add(s,17 if side<0 else 94,p.y,180 if side<0 else 0)
        tap=cell.lead(part['1'],dx=-8*side)
        cell.wire(tap,p)
        cell.label(cell.lead(tap,dy=3),side)
        (common if side<0 else ground).append(cell.lead(part['2'],dx=8*side))
    common.sort(key=lambda p:p.y)
    ground.sort(key=lambda p:p.y)
    for a,b in zip(common,common[1:]):cell.wire(a,b)
    cell.rail(ground)
    # Only line-side centre taps share this common-mode return.
    cap=cell.add(loads[common[0].net],28,64)
    down=cell.lead(common[-1],dy=64-common[-1].y)
    tap=cell.lead(down,dx=4)
    cell.wire(tap,cap['1'])
    cell.label(cell.lead(tap,dy=-3))
    return cell


def guide(reg,by_net,bypass):
    """A complete 595 stage. QH_S is the serial output, QH drives an LED."""
    cell=Block(135,76)
    pins=cell.add(reg,33,36)
    cell.add(bypass,33,72)
    returns=[]
    indices=[]
    for pin in ('15','1','2','3','4','5','6','7'):
        qpin=pins[pin]
        if qpin.net is None:continue
        indices.append(int(qpin.net[3:]))
        r=by_net[qpin.net]
        d=by_net[r.a.pins['2'][1]]
        rp=cell.add(r,74,qpin.y,0,'inline')
        dp=cell.add(d,105,qpin.y,180,'inline')
        for start,end in [(qpin,rp['1']),(rp['2'],dp['2'])]:
            tap=cell.lead(start,dx=6)
            cell.wire(tap,end)
            cell.label(cell.lead(tap,dy=2))
        returns.append(cell.lead(dp['1'],dx=12))
    cell.rail(returns)
    cell.notes.append(('OUTPUTS    /    LED '+str(indices[0])+' - '+str(indices[-1]),55,2.1))
    return cell


def channel(parts,i):
    """One J10 contact, two distinct paths: protected input and optional low sink."""
    cell=Block(72,75)
    ref=210+10*i
    def get(prefix,k=0):return parts[prefix+str(ref+k)]
    cell.notes.append((f'D{i}     /     J10.{i+2}     +     P0.{i} READ     +     P1.{i} SINK',2,3))
    sense=cell.add(get('R'),30,13)
    pull=cell.add(get('R',1),55,13)
    limit=cell.add(get('R',2),40,26)
    gate=cell.add(get('R',3),29,59)
    cell.add(get('R',4),29,70)
    switch=cell.add(get('Q'),42,49)
    esd=cell.add(get('D'),16,34,270,'side')
    tap=cell.lead(sense['2'],dx=6)
    cell.wire(tap,pull['1'])
    cell.label(cell.lead(tap,dy=3))
    probe=cell.lead(esd['1'],dy=-4)
    cell.label(cell.lead(probe,dx=-4),-1)
    cell.wire(cell.lead(probe,dy=-13),sense['1'])
    cell.wire(probe,limit['1'])
    cell.label(cell.lead(esd['2'],dy=3))
    sink=cell.lead(limit['2'],dx=switch['3'].x-limit['2'].x)
    node=cell.lead(sink,dy=7)
    cell.wire(node,switch['3'])
    cell.label(cell.lead(node,dx=3))
    pullup=cell.lead(gate['1'],dy=switch['1'].y-gate['1'].y)
    cell.wire(pullup,switch['1'])
    cell.label(cell.lead(pullup,dx=-8),-1)
    return cell


SUPPLIES={'GND','ROOT20','BUS20','SYS5','AON3V3','SW3V3','SW1V1','FP1V2','FP3V3',
          'F_MAIN_3V3','F_MAIN_5V','PD_3V3','HUB_3V3','NIC_3V3','BOOT3V3','ID_3V3'}

def chunks(items,n):
    for start in range(0,len(items),n):yield items[start:start+n]


def circuits(group,syms):
    """Recognise only circuits keyed by pin identity, never by PCB position."""
    parts={s.a.ref:s for s in syms}
    if group.startswith('Channels '):
        return [channel(parts,i) for i in range(8) if 'Q'+str(210+i*10) in parts]
    if group in ('Guide back','Guide front'):
        by_net={s.a.pins['2' if s.t=='D' else '1'][1]:s for s in syms if s.t in ('D','R')}
        return [guide(s,by_net,parts['C'+s.a.ref[1:]]) for s in syms if s.t=='U']
    if group.startswith('Isolation ') or group=='GIGABIT MDI':
        loads={s.a.pins['1'][1]:s for s in syms if s.t in ('R','C')}
        return [magnetics(next(s for s in syms if s.t=='T'),loads)]

    result=[]
    def remaining(*kinds):
        return [s for s in parts.values() if not kinds or s.t in kinds]
    def take(cell):
        for s,*_ in cell.parts:parts.pop(s.a.ref)
        result.append(cell)
    def net(s,n):
        return s.a.pins[str(n)][1]

    if group.startswith('Edge ') and group.endswith(' power') and syms[0].gen in ('G2','G2S'):
        from g2_sheets import power_paths
        for path in power_paths(group.split()[1],parts):
            take(path)
    if group.startswith('Edge ') and group.endswith(' power') and syms[0].gen=='G1':
        prefix=group.split()[1]+'_'
        for rail,point in [('MAIN','MP'),('AUX','APWR')]:
            node=prefix+point
            strip=next(s for s in remaining('R') if (net(s,1),net(s,2))==(node,prefix+rail))
            clamp=next(s for s in remaining('D') if (net(s,1),net(s,2))==(node,'GND'))
            tx=next(s for s in remaining('D') if net(s,1)==node and net(s,2).endswith('_SEND'))
            rx=next((s for s in remaining('D') if net(s,2)==node and net(s,1)==prefix+'M_SRC'),None)
            take(edge_path(strip,tx,clamp,rx))
    for ic in remaining('U'):
        if ic.a.value=='INA226AIDGSR':
            plus,minus=net(ic,10),net(ic,9)
            def leg(signal):
                return next(r for r in remaining('R') if net(r,2)==signal)
            cap=next(c for c in remaining('C') if net(c,1)==plus and net(c,2)==minus)
            take(meter(ic,leg(plus),leg(minus),cap,parts.get('R140') if group=='ROOT METER' else None))
    for s in sorted(remaining(),key=lambda s:-len(s.ports)):
        if not s.compact:take(one(s))

    # Feed capacitors from the actual switched output, not a parallel drawing
    # with a second set of logical rail names.
    banks=defaultdict(list)
    for s in remaining('C'):
        if net(s,2)=='GND':banks[net(s,1)].append(s)
    for rail,items in banks.items():
        feed=next((s for s in remaining('L','FB') if net(s,2)==rail),None)
        if len(items)<2 and not feed:continue
        while items:
            n=3 if feed else 4
            if len(items)==n+1:n-=1
            take(bank(items[:n],feed))
            items=items[n:]
            feed=None

    # Explicit series pairs and three-resistor UV/OV dividers. A tap gets
    # a global tag too, so standalone intermediate nets retain their names.
    for r in remaining('R'):
        if r.a.ref not in parts:continue
        chain=[r]
        while len(chain)<3:
            tap=net(chain[-1],2)
            if not tap or tap in SUPPLIES:break
            nxt=[s for s in remaining('R','C') if s not in chain and net(s,1)==tap]
            if not nxt:
                nxt=[s for s in remaining('D') if net(s,2)==tap and
                     (net(s,1)=='GND' or tap.endswith(('_A','_TAP')))]
            if not nxt:break
            nxt.sort(key=lambda s:(s.t!='R',net(s,2)!='GND',pin_key(s.a.ref)))
            s=nxt[0]
            if s.t!='D' and net(s,2) in {net(k,1) for k in chain}:break
            chain.append(s)
            if s.t!='R':break
        if len(chain)>1:take(ladder(chain))
    pulls=defaultdict(list)
    for r in remaining('R'):
        if net(r,2) in SUPPLIES:pulls[net(r,2)].append(r)
    for resistors in pulls.values():
        for row in chunks(resistors,6):
            if len(row)>1:take(common_return(row))
    for s in remaining():
        if s.t not in ('TP','H'):take(one(s))
    for kind,n in [('TP',2),('H',4)]:
        for row in chunks(remaining(kind),n):take(access(row))
    if parts:raise ValueError(('ungrouped circuit',group,list(parts)))
    return result


# Logical pages, their engineering notes, and left-to-right reading order.
# The section names after each heading refer to the untouched BOM groups.
def sections(name):
    if name=='core':
        return [
            ('USB ingress and hub',
             'J1 senses HOST_VBUS. The hub takes SYS5 from the base. Do not join HOST_VBUS and PD_VBUS.',
             [('Host receptacle and protection','UPLINK'),('P1 uplink   /   P3 Ethernet   /   P4 MCU','USB HUB')]),
            ('Ethernet and stack',
             'Keep all four PHY taps separate. J8 carries P4 pairs and USB_DP / USB_DM. Signal ground is shared.',
             [('USB to Ethernet','USB ETHERNET'),('P4 magnetics and JR28','GIGABIT MDI','Mezzanine','Assembly')]),
            ('PD sink and protection',
             'Program the STUSB4500 before enabling the stack. Qualify the 20 V PDO2 contract, input window and eFuse cutoff.',
             [('J2 and PD negotiation','PD SINK'),('Protected input and supervisors','ROOT PROTECTION')]),
            ('Stop, metering and indicators',
             'One start per PD_3V3 power cycle. STOP or a fault clears RUN. Cycle POWER through POR before rearming.',
             [('Independent start and stop','START AND STOP'),
              ('Kelvin sense   /   0x40','ROOT METER'),('Status   /   0x41','STATUS')]),
        ]
    if name=='io':
        return [
            ('Identification and permits',
             'ID remains on ID_3V3. Keep P1 low before enabling outputs. Only a live card with RESET_N and PERMIT can sink current.',
             [('F24 and 0x50 identity','Mezzanine','Assembly','Card identification'),
              ('0x74 read, sink and shift controls','Sense and permit','Probe header','Guide logic')]),
            ('Probe circuits',
             'J10 pins 1 and 10 are ground. 3.3 V nominal only. Use jumpers to the passive BB400. No DUT power or high drive.',
             [('D0 to D7   /   read, clamp and limited low sink','Channels 0 to 3','Channels 4 to 7')]),
            ('Guide stages 1 to 4',
             'LED0 to LED29 mark the back row. LED30 and LED31 already start the front row. SER_4 continues on the next page.',
             [('SPI_MOSI to SER_4   /   QA to QH in physical LED order','Guide back')]),
            ('Guide stages 5 to 8',
             'LED32 to LED59 continue the front row. Last four outputs are NC. Shift 64 bits MSB first and latch on rising SPI_CS_N.',
             [('SER_4 to end of chain   /   60 fitted lamps, 64 shift positions','Guide front')]),
        ]
    pages=[
        ('Power conversion',
         'ROOT20 is protected upstream. Only local conversion crosses the 1.5 A nominal fuse. Check combined SYS5 load and outgoing AUX.',
         [('Root and local fuse','Root power','Local fuse'),('SYS5 and switched 3.3 V','Local 5V','Switch 3V3')]),
        ('Cold start and AON',
         'BOOT3V3 samples the parent once per bias cycle. A non-root keeps its AON input on the selected AUX after MAIN comes up.',
         [('Bias and timing','Cold bias'),('AON supervision and buck','Management')]),
        ('Parent selection',
         'Accept one qualified wet side only. Loss of AUX or DET clears selection. Discharge all sources before another arbitration.',
         [('Contact voltage and wet flags','Port voltage'),('One-hot capture and root intake','Parent latch')]),
        ('Power grants',
         'MAIN_GOOD includes the bus window and regulator PG. PD_OK gates root exports. A fault must inhibit both export groups.',
         [('Role and export interlock','Power grants'),('Four MAIN switches','Main outputs')]),
        ('Function slot',
         'ID_3V3 is separate from the working rails. SLOT_READY requires F3_ON, HEALTH and BASE_OK. PERMIT also requires the guard.',
         [('Protected rails','F24 supplies'),('Data switches','F24 data'),('Hard inhibit','Hard inhibit')]),
        ('Controller and recovery',
         'No 5 V I/O. Keep SWD active on SPI1 remap. U31 stores application backup and staging. U32 is the write-protected board identity.',
         [('CH32V307 and watchdog','Controller'),('Factory access and storage','Recovery storage','Factory access')]),
        ('Guard startup',
         'Sequence the core, I/O and VPP rails. Hold CRESET_N low for factory programming. U820 is separate from the MCU recovery flash.',
         [('Sequenced rails','Guard sequence'),('Configuration and reset','Guard boot')]),
        ('Hardware guard',
         'Side vector bits 0 through 3 map to N, E, S, W. Check the PCF against these package pin numbers before loading a bitstream.',
         [('U850   /   iCE40HX4K','Hardware guard'),('FP1V2, FP3V3 and PLL bypass','Guard decoupling')]),
        ('Guard isolation',
         'Inputs cross into sequenced VCCIO. Output enables stay high impedance before CDONE. Verify default pulls at power loss.',
         [('Input and output buffers   /   SPI isolation','Guard isolation')]),
        ('Gigabit switch',
         'EXT2 uses MII PHY mode. Verify straps under reset. Block and read back each port before forwarding.',
         [('Five PHY ports and MII','Gigabit switch'),('SW3V3 and SW1V1 bypass','Switch supplies')]),
        ('Stack interfaces',
         'Fit J7 for IO or J8 for Core. P4 joins the Core through J8. The MII switches isolate AON from the switched domain.',
         [('F24 and JR28','Mezzanine','Assembly'),('MII isolation','MII isolation'),('P4 winding map','Isolation P4')]),
    ]
    for i,side in enumerate('NESW'):
        a=0x42+2*i
        pages.extend([
            (side+'   /   Data and meters',
             f'J{i+1} is E28-{side}. MAIN meter 0x{a:02X}, AUX meter 0x{a+1:02X}. Positive current points out of the board. Each channel uses a separate VBUS tap.',
             [('E28 and sideband','Perimeter '+side),('P'+str(i)+' windings and Kelvin inputs','Isolation '+side,'Current '+side)]),
            (side+'   /   Power and detect',
             f'{side}_MP and {side}_APWR are board-side shunt nodes. MAIN and AUX are separately gated. AUX is regenerated from local SYS5.',
             [('MAIN path and AUX export','Edge '+side+' power'),('AUX intake and qualification','Edge '+side+' receive')]),
        ])
    return pages


def columns(blocks,height):
    """Preserve circuit order. Minimize accumulated column width at a fixed height."""
    @lru_cache(None)
    def best(first):
        if first==len(blocks):return (0,0,())
        width=used=0
        options=[]
        for i in range(first,len(blocks)):
            used+=blocks[i].h
            if used>height:break
            width=max(width,blocks[i].w)
            rest=best(i+1)
            if rest:
                options.append((width+rest[0],(height-used)**2+rest[1],((first,i+1,width,used),)+rest[2]))
        return min(options) if options else None
    packed=best(0)
    if not packed:raise ValueError(('oversize block',height))
    return packed[0],[(blocks[a:b],w,h) for a,b,w,h in packed[2]]


def plan(c):
    pages=defaultdict(list)
    for a in c.parts.values():pages[a.pg].append(Symbol(a,getattr(c,'generation','G1')))
    seen=set()
    for title_,note,zones in c.sections if hasattr(c,'sections') else sections(c.name):
        layout=[]
        for heading,*groups in zones:
            blocks=[]
            for pg in groups:blocks.extend(circuits(pg,pages.pop(pg)))
            for cell in blocks:
                cell.finish()
                for sym,*_ in cell.parts:
                    if sym.a.ref in seen:raise ValueError(('repeated reference',sym.a.ref))
                    seen.add(sym.a.ref)
            layout.append((heading,blocks))
        yield title_,note,layout
    if pages or seen!=set(c.parts):raise ValueError(('schematic coverage',list(pages),seen^set(c.parts)))


def arrange(layout):
    """Fit A3 between KiCad's border and title block. Prefer electrical order."""
    height=156
    options=[]
    for heading,blocks in layout:
        # The special IO arrays are read across the page, then down.
        if heading.startswith(('D0 to D7','SPI_MOSI to','SER_4 to')):
            mid=len(blocks)//2
            blocks=[b for pair in zip(blocks[:mid],blocks[mid:]) for b in pair]
        orders=[blocks, [blocks[0]]+sorted(blocks[1:],key=lambda b:-b.w),
                sorted(blocks,key=lambda b:-b.w),sorted(blocks,key=lambda b:(-b.h,-b.w)),
                sorted(blocks,key=lambda b:(-b.w,-b.h))]
        options.append([columns(order,height) for order in orders])
    # Try the original reading order before regrouping similar-sized cells.
    gaps=2*(len(options)-1)
    fits=[]
    for ranks in product(range(5),repeat=len(options)):
        proposal=[opts[r] for opts,r in zip(options,ranks)]
        width=sum(w for w,_ in proposal)+gaps
        if width<=300:
            fits.append(((sum(ranks),sum((height-used)**2 for _,cols in proposal for _,_,used in cols)),proposal))
    if not fits:raise ValueError(('page too wide',[(h,min(k for k,_ in opts)) for (h,_),opts in zip(layout,options)]))
    widths=min(fits,key=lambda item:item[0])[1]
    extra=300-gaps-sum(w for w,_ in widths)
    ncols=sum(len(cols) for _,cols in widths)
    start,idx=15,0
    placements=[]
    for (heading,_),(w,cols) in zip(layout,widths):
        x0=start
        local=[]
        for blocks,cw,used in cols:
            cw+=round((idx+1)*extra/ncols)-round(idx*extra/ncols)
            idx+=1
            pad=height-used
            top=35
            for i,block in enumerate(blocks):
                x=start+round((cw-block.w)/2)
                y=top+round((i+.5)*pad/len(blocks))
                local.append((block,x,y))
                top+=block.h
            start+=cw
        placements.append((heading,x0,start,local))
        start+=2
    return placements


# Functional diagrams on the index are non-electrical graphics. Each stage
# names a real reference and links it to its destination sheet via the index.
OVERVIEW={
  'core':(
    'Host bridge and protected supply',
    [('HOST DATA',('J1','Host USB-C','HOST_DP / DM + SS'),('U1','CH634X hub','P1 uplink, P3 NIC'),('U2','RTL8153B','T1 to P4 on J8')),
     ('CONTROL DATA',('U1','Hub port 4','HUB_FS_DP / DM'),('U4','USB switch','FS_OE_N'),('J8','JR28 to base','USB_DP / USB_DM')),
     ('POWER INPUT',('J2','Power USB-C','PD_VBUS'),('U10','Input eFuse','FUSED20'),('R140','10 mOhm shunt','ROOT20 to J8')),
     ('HARDWARE ENABLE',('U7','STUSB4500','20 V PDO2 requested'),('U14','Stop and fault','SW1 + HW_ALLOW'),('U15','One-shot latch','RUN_LATCH'))],
    ['J1 is the host link. J2 is the only PD power input. Keep the two VBUS nets separate.',
     'The base returns SYS5 and AON3V3. Pre-eFuse logic runs from PD_3V3.',
     'After a stop or fault, cycle POWER through POR. Verify PDO programming before connecting the stack.']),
  'io':(
    'Eight probes and sixty guide LEDs',
    [('CARD IDENTITY',('J7','F24 mezzanine','ID_3V3 + ID_CTL'),('U1','24LC02B','Read identity at 0x50'),('U2','Work bus switch','CARD_OK gates IO')),
     ('READ INPUTS',('J10','Probe D0 to D7','Pins 2 to 9'),('U43','Schmitt inputs','U43 through U46'),('U40','TCA9539 at 0x74','P0 reads READ0..7')),
     ('PULL LOW',('U40','Command latch','P1 drives CMD0..7'),('U42','Permit buffers','U41 gates DRV_OE_N'),('Q210','Eight sink FETs','470R to each D pin')),
     ('GUIDE LIGHTS',('U20','Reset and blank','U21 holds BLANK_N'),('U100','First 32 bits','Shift on SPI_SCK'),('U140','Last 32 bits','Latch on SPI_CS_N'))],
    ['BB400 is passive. Jumper J10 to individual contacts. The two outer pins are ground.',
     'Use 3.3 V nominal logic only. Outputs sink through a resistor. They never source DUT power.',
     'Clear the output latch before enabling drive. Confirm CARD_OK, RESET_N and PERMIT at the card.']),
  'base':(
    'Shared network, power and interlock',
    [('ROOT POWER',('J8','JR28 root source','Protected ROOT20'),('Q301','Ideal diode path','BUS20 to local fuse'),('U303','Local conversion','SYS5 for this board')),
     ('NON-ROOT START',('J1','One of four E28','AUX + DET, MAIN dry'),('U318','One-hot selection','U319 / U320 latch'),('U306','Always-on buck','AON_IN to AON3V3')),
     ('NETWORK FABRIC',('J8','Core P4 pairs','T5 line winding'),('U50','RTL8367S switch','P0 N, P1 E, P2 S, P3 W'),('T1','Four side links','T1 to T4 and J1 to J4')),
     ('OUTPUT PERMIT',('U1','CH32V307','ARM_REQ + SPI'),('U850','Hardware guard','GUARD_PERMIT'),('U556','Final hard gate','PERMIT to F24'))],
    ['Fit JR28 for Core or F24 for an IO card. Connect E28 only while unpowered. Never parallel root sources.',
     'A selected child keeps its AUX supply. Reserve 400 mA per outgoing AUX on each regenerated SYS5.',
     'Use one power parent. Treat thermal, inrush, fault timing and reverse blocking as open bench checks.']),
}


def overview(c,root,index,idof):
    name=c.name
    subtitle,lanes,warnings=getattr(c,'overview',OVERVIEW[name])
    where={s.a.ref:i+1 for i,(_,_,_,_,symbols) in enumerate(index) for s in symbols}
    gen=getattr(c,'generation','G1')
    main=[title(name,'Functional overview',root,gen=gen),'(lib_symbols)']
    def ident(*args):return idof(name,'overview',*args)
    main.extend([
        text(gen+'   /   '+name.upper(),19,29,4.6,idof(name,'ttl'),INK,True),
        text(subtitle,97,29,3.0,idof(name,'sub'),TEAL,True),
        text(f'{len(c.parts)} COMPONENTS     /     {len(index)} CIRCUIT SHEETS',285,28.5,1.75,ident('count'),MUTED),
        rule(19,35,401,35,ident('rule'),TEAL,.6),
        text('01    /    FUNCTIONAL PATHS',19,44,2.05,ident('paths'),TEAL,True),
        text('02    /    OPEN A CIRCUIT SHEET',253,44,2.05,ident('directory'),TEAL,True),
    ])
    for row,(heading,*stages) in enumerate(lanes):
        y=55+43*row
        main.append(text(heading,19,y,1.7,ident(row,'lane'),MUTED,True))
        for j,(ref,label,signal) in enumerate(stages):
            x=19+77*j
            k=(row,j)
            main.extend([
                box(x,y+3,66,26,ident(*k,'border')),
                text(f'{ref}     /     SHEET {where[ref]:02d}',x+3,y+10,1.48,ident(*k,'ref'),TEAL,True),
                text(label,x+3,y+18,2,ident(*k,'name'),INK,True),
                text(signal,x+3,y+25,1.48,ident(*k,'net'),MUTED),
            ])
            if j==2:continue
            for t,(dx,dy) in enumerate(((67,0),(72,-2),(72,2))):
                main.append(rule(x+dx,y+16+dy,x+75,y+16,ident(*k,'arrow',t),TEAL,.38))
    main.append(text('03    /    REVIEW BEFORE POWER',19,229,2.05,ident('warn'),OCHRE,True))
    for j,s in enumerate(warnings):
        main.append(text(f'{j+1:02d}    '+s,19,239+9*j,1.65,ident('note',j)))
    main.append(text('Arrows show intent. Actual connectivity follows wires and exact global labels on the circuit sheets.',
                     19,272,1.47,ident('legend'),MUTED))
    cols=2 if len(index)>10 else 1
    rows=math.ceil(len(index)/cols)
    pitch=min(39,193/rows)
    for i,(sheet,key,filename,note,symbols) in enumerate(index):
        x,y=253+(i//rows)*76,52+(i%rows)*pitch
        width=72 if cols==2 else 148
        h=pitch-3
        size=1.55 if cols==2 else 2.05
        main.append(f'''(sheet(at {xy(x,y)})(size {xy(width,h)})
          (exclude_from_sim no)(in_bom yes)(on_board yes)(dnp no)
          (stroke(width 0.254)(type default)(color {RULE} 1))(fill(color 0 0 0 0))(uuid "{sheet}")
          {prop('Sheetname',key,x+3,y+h*.31,False,size,'left')}
          {prop('Sheetfile',filename,x,y+h,True)}
          (instances(project "{name}"(path "/{root}"(page "{i+2}")))))''')
        refs=sorted([s.a.ref for s in symbols if not s.compact],key=pin_key)
        snippet='  '.join(refs[:4 if cols==2 else 9])
        main.append(text(f'{len(symbols)} parts    /    '+snippet,x+3,y+.80*h,1.26 if cols==2 else 1.58,ident(i,'list'),MUTED))
        if cols==1:
            main.append(rule(x+3,y+h*.49,x+width-3,y+h*.49,ident(i,'sep')))
    main.append('(sheet_instances(path "/"(page "1")))(embedded_fonts no))')
    return '\n  '.join(main)+'\n'


def generate(c,folder,idof):
    """Write the hierarchy and return the same PCB path map consumed by build.py."""
    name=c.name
    gen=getattr(c,'generation','G1')
    root=idof(name,'root')
    byref,lib,index={},{},[]
    def uid(*args):return idof(name,'component',*args)
    for i,(heading,note,layout) in enumerate(plan(c),1):
        sheetkey=f'{i:02d}  {heading}'
        filename=f'{name}-{i:02d}.kicad_sch'
        sheet=idof(name,'sheet',sheetkey)
        fileid=idof(name,'page',sheetkey)
        placed=arrange(layout)
        symbols=[s for _,_,_,cells in placed for cell,_,_ in cells for s,*_ in cell.parts]
        index.append((sheet,sheetkey,filename,note,symbols))
        local={s.key:s for s in symbols}
        lib.update(local)
        out=[title(name,sheetkey,fileid,gen=gen),'(lib_symbols\n  '+'\n  '.join(s.definition(True) for s in local.values())+'\n)']
        out.extend([
            text(gen+'   /   '+name.upper()+'      '+sheetkey,19,26,3.1,idof(name,sheet,'ttl'),INK,True),
            text(f'{len(symbols)} PARTS     /     PIN NUMBERS FOLLOW PACKAGE     /     X = NC',270,26,1.50,idof(name,sheet,'meta'),MUTED),
            rule(19,30,400,30,idof(name,sheet,'rule'),TEAL,.5),
        ])
        for j,(caption,x0,x1,cells) in enumerate(placed):
            out.append(text(f'{chr(65+j)}    /    '+caption,x0*STEP+1,39,1.82,idof(name,sheet,'zone',j),TEAL,True))
            if j:out.append(rule((x0-1)*STEP,34,(x0-1)*STEP,244,idof(name,sheet,'column',j)))
            for cell,x,y in cells:
                out.extend(cell.render(x,y,uid,name,f'/{root}/{sheet}'))
                for s,*_ in cell.parts:
                    byref[s.a.ref]=(f'/{sheet}/{uid(s.a.ref)}','/'+sheetkey+'/',filename)
        out.extend([
            rule(19,249,400,249,idof(name,sheet,'footrule')),
            text('REVIEW    /    '+note,19,259,1.52,idof(name,sheet,'note'),OCHRE),
            text('Same-name global tags connect across all sheets. Dots mark branches. See each part for its source, footprint and notes.',
                 19,269,1.46,idof(name,sheet,'legend'),MUTED),
            '(embedded_fonts no))',
        ])
        (folder/filename).write_text('\n  '.join(out)+'\n')
    (folder/(name+'.kicad_sch')).write_text(overview(c,root,index,idof))
    (folder/(gen+'.kicad_sym')).write_text('(kicad_symbol_lib(version 20241209)(generator "g1")\n'+'\n'.join(s.definition(False) for s in lib.values())+'\n)\n')
    (folder/'sym-lib-table').write_text('(sym_lib_table\n  (version 7)\n  (lib (name "'+gen+'")(type "KiCad")(uri "'+chr(36)+'{KIPRJMOD}/'+gen+'.kicad_sym")(options "")(descr "'+gen+' local symbols")))\n')
    return byref,[(sheet,key) for sheet,key,*_ in index]

