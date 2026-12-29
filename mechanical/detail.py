#!/usr/bin/env python3
"""Derive view-only section meshes from the same G1 solids and kinematics."""
from pathlib import Path
import argparse
import json
from geometry import (C,U0,U1,HGT,box,core_parts,edge_parts,stop_pose, MID,S, E)

def make(stage):
    stage.mkdir(exist_ok=True,parents=True)
    def export(shape,tag,mat):
        # Presentation coordinates in this file are right handed, y toward back.
        assert shape.isValid() and shape.Volume()>0.,tag
        path=stage/("detail_"+tag+".stl")
        assert shape.exportStl(str(path),tolerance=.009,angularTolerance=.085,relative=False,parallel=False)
        return dict(file=path.name,tag=tag,material=mat)
    stop=[]
    parts=core_parts()
    shapes={p.tag:p.geom for p in parts}
    mats={p.tag:p.material for p in parts}
    x,y=C["stop"]["center"]
    bounds=box(x,y-5.65,U0-.5,23.6,11.3,HGT-U0+1.)
    pcb=box(x,y,U0,24,24,U1-U0)
    for phase,delta,dx in [("Rest",0.,-14.3),("Pressed",C["stop"]["travel"],14.3)]:
        positioned,_,_=stop_pose(shapes,delta)
        positioned["11_core_cover"]=shapes["11_core_cover"]
        positioned["pcb_crop"]=pcb
        mats["pcb_crop"]="pcb"
        mats["core_stop_pad"]="elastomer"
        for tag,shape in positioned.items():
            obj=shape.intersect(bounds).translate((-x,-y,-U0+.03)).mirror("XZ")
            obj=obj.translate((dx,0,0))
            stop.append(export(obj,phase+"_"+tag,mats[tag]))
    (stage/"stop.json").write_text(json.dumps(stop,indent=2)+"\n")
    edge=[]
    for face,dx,dy in [("N",-3.,16.5),("S",3.,-13.5)]:
        for p in edge_parts(face,free=True):
            if p.tag.endswith(("_join","_adapter","_retainer")):continue
            if p.tag=="N_contacts":
                export(p.geom.mirror("XZ"),"free_"+p.tag,p.material)
            m=p.geom.translate((-MID,0 if face=="N" else -S,-E[face]["center"][2]+5.63)).mirror("XZ")
            if face=="N":
                # Turn the part, including its key and pin order, toward the camera.
                m=m.rotate((0,0,0),(0,0,1),180.)
            edge.append(export(m.translate((dx,dy,0)),p.tag,p.material))
    contact=next(p for p in edge_parts("E",free=True) if p.tag=="E_contacts")
    export(contact.geom.mirror("XZ"),"free_"+contact.tag,contact.material)
    (stage/"edge.json").write_text(json.dumps(edge,indent=2)+"\n")

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage",type=Path,required=True)
    make(parser.parse_args().stage)
