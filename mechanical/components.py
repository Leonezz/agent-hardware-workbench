"""PCB presentation layer. Real package locations and pad arrays, simplified bodies.
Tracks, via fields and the electrical function of the assembly are not inferred.
"""
import math
from pathlib import Path
import re
from collections import defaultdict
from layout import DATA,PCB,rows

def pad_map(board):
    """Parse the line-oriented footprint section written by KiCad 10 PCBNew.
    Pad positions are local to each footprint. Pad angles are already absolute.
    Unlike the footprint library, a serialized board already has B-side mirroring.
    """
    path=DATA/board/(board+".kicad_pcb")
    data=path.read_text()
    if "(version 20260206)" not in data:raise ValueError("Check KiCad syntax before reusing the pad reader")
    found={}
    for f in data.split('\n\t(footprint "')[1:]:
        f=f.split("\n\t)\n",1)[0]
        ref=re.search(r'\(property "Reference" "([^"]+)"',f).group(1)
        at=re.search(r'\n\t\t\(at ([^)]*)\)',f).group(1)
        anchor=list(map(float,at.split()))
        a=math.radians(anchor[2] if len(anchor)>2 else 0.)
        cs,sn=math.cos(a),math.sin(a)
        pads=[]
        for m in f.split('\n\t\t(pad "')[1:]:
            m=m.split("\n\t\t)\n",1)[0]
            pin,extra=m.split('"',1)
            kind,shape=extra.split()[:2]
            if kind=="np_thru_hole" or ".Cu" not in m:continue
            loc=list(map(float,re.search(r"\(at ([^)]*)\)",m).group(1).split()))
            u,v=loc[:2]
            x=anchor[0]+u*cs+v*sn
            y=anchor[1]-u*sn+v*cs
            w,h=map(float,re.search(r"\(size ([^)]*)\)",m).group(1).split())
            if len(loc)>2 and round(loc[2]/90)%2:w,h=h,w
            pads.append((pin,kind,shape,x,y,w,h))
        if ref in found:raise ValueError("Duplicate KiCad footprint "+ref)
        found[ref]=(anchor[:2],pads)
    return found

class BatchedMesh:
    """Group copper, ceramic and chip bodies by finish to keep Blender responsive."""
    def __init__(self,ctx,coll):
        self.ctx=ctx;self.coll=coll;self.items=defaultdict(lambda:([],[]))
    def slab(self,x,y,z,w,d,h,mat,r=0,n=1):
        verts,faces=self.items[mat]
        if min(w,d,h)<=0:return
        if r:
            r=min(w*.499,d*.499,r)
            outline=[]
            for sx,sy,theta in ((1,-1,0),(-1,-1,90),(-1,1,180),(1,1,270)):
                for i in range(n+1):
                    a=math.radians(theta+90*i/n)
                    outline.append((x+sx*(w/2-r)+r*math.cos(a),y+sy*(d/2-r)-r*math.sin(a)))
        else:outline=[(x-w/2,y+d/2),(x+w/2,y+d/2),(x+w/2,y-d/2),(x-w/2,y-d/2)]
        k=len(verts);count=len(outline)
        verts.extend(self.ctx.XYZ(a,b,z0) for z0 in (z,z+h) for a,b in outline)
        faces.extend([tuple(range(k+count-1,k-1,-1)),tuple(range(k+count,k+count*2))])
        faces.extend((k+i,k+(i+1)%count,k+count+(i+1)%count,k+count+i) for i in range(count))
    def finish(self):
        for mat,(v,f) in self.items.items():
            self.ctx.mesh("ECAD / "+mat,v,f,mat,self.coll)

def populate(ctx,variant,parent):
    for board in ("base",variant.lower()):
        real=pad_map(board)
        layer="base" if board=="base" else "upper"
        rise=ctx.offsets(layer)[2]
        z0=PCB[layer]["z"]+rise;z1=z0+PCB[layer]["thickness"]
        batch=BatchedMesh(ctx,ctx.collection("Placement / "+board,parent))
        block=batch.slab
        ledger=list(rows(board,variant))
        assert len(ledger)>0
        for p in ledger:
            a,pads=real[p.ref]
            assert math.dist(a,[p.ax,p.ay])<.015,(board,p.ref,a,p.ax,p.ay)
            front=(p.side=="F")
            fp=p.identifier
            w,d=p.size;x,y,z=p.x,p.y,p.z+rise
            h=p.h
            ischip=p.ref.startswith(("U","Q")) or fp.startswith("H2424-R")
            # Exposed metallic land envelopes come directly from the placed board.
            for pin,kind,shape,px,py,pw,pd in pads:
                if kind=="thru_hole":
                    # Open annular ring and through-hole post remain visible.
                    for zz in (z0-.035,z1):
                        if fp.startswith(("F24","JR28","E28","Socket_")):
                            n=20;outside=pw/2;inside=.5 if fp=="Socket_1x10" else .4
                            verts,faces=batch.items["gold"]
                            k=len(verts)
                            for i in range(n):
                                a=math.tau*i/n
                                for r in (inside,outside):
                                    verts.append(ctx.XYZ(px+r*math.cos(a),py-r*math.sin(a),zz+.015))
                            for i in range(n):
                                j=(i+1)%n
                                faces.append((k+2*i,k+2*i+1,k+2*j+1,k+2*j))
                        else:block(px,py,zz,pw,pd,.035,"solder",min(pw,pd)*.28,3)
                    continue
                mat="gold" if p.ref.startswith("TP") else "solder"
                block(px,py,z1 if front else z0-.04,pw,pd,.04,mat,
                    min(pw,pd)*(.49 if shape=="circle" else .16),3)
                if ischip:
                    # Short pin toe next to its real pad. Do not draw invented routing.
                    dxx,dyy=abs(px-x)-w/2,abs(py-y)-d/2
                    if dxx<-.025 and dyy<-.025:continue
                    wx,wy=(pw*.90,pd*.69) if dxx>dyy else (pw*.69,pd*.90)
                    block(px,py,z1+.04 if front else z0-.16,wx,wy,.12,"steel",.03,1)
            if p.cad or p.ref.startswith("TP"):continue
            if p.fp.startswith("LED_"):
                block(x,y,z,w,d,h*.48,"ceramic",.09,2)
                block(x,y,z+h*.48,w*.71,d*.71,h*.52,"green" if board=="core" else "amber",.11,3)
            elif p.ref.startswith(("R","C","FB")) and h>0:
                hor=w>=d
                block(x,y,z+.04,w,d,h-.04,"solder",.04)
                block(x,y,z+h*.19,w*(.65 if hor else 1.01),d*(1.01 if hor else .65),
                        h*.82,"resistor" if not p.ref.startswith("C") else "capacitor",.035)
            else:
                mat="steel" if p.ref.startswith("Y") else ("connector" if p.ref.startswith(("L","T")) else "carbon")
                block(x,y,z+.035,w,d,max(.01,h-.035),mat,min(.35,min(w,d)*.09),3)
                if front and min(w,d)>3.8:
                    txt=p.value.split()[0].split("/")[0][:13]
                    cap=min(.85,d*.19)
                    ctx.text(txt,x,y,z+h+.017,cap,"tall","white",maxwidth=w*.81)
                    ctx.disc("Index",x-w*.34,y-d*.34,z+h+.01,min(w,d)*.037,"quiet",batch.coll,18)
                    if w>7.5:
                        ctx.text(p.ref,x,y+1.50,z+h+.017,.7,"tall","quiet",maxwidth=w*.63)
        batch.finish()
        print("Placement",board,len(ledger),"components,",sum(len(t[1]) for t in real.values()),"pads",flush=True)
