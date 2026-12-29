#!/usr/bin/env python3
"""Build G1 manufacturing studies, STEP, print meshes and nominal fit evidence.
Use a throwaway --stage directory to pass the very same triangles to Blender.
"""
import argparse
import ast
import csv
import hashlib
import json
from pathlib import Path
from time import monotonic
import sys

from geometry import (HERE, G, E, J, P, SIDES, D, model, cq, interface_points, HGT)
import verify
from OCP.BRepBndLib import BRepBndLib
from OCP.Bnd import Bnd_Box

OUT=HERE/"output"
PALETTE={
    "alloy":"64696b", "silver":"d6d6d0", "rubber":"181b1d",
    "nickel":"a1a8ab", "screw":"505659", "steel":"cad0d1",
    "pom":"232a30", "carbon":"121619", "pcb":"134c48",
    "tape":"303539", "gold":"d5a047", "connector":"272c30","solder":"a2aaa8",
    "vermilion":"f95723", "green":"48cb5d",
    "idle":"596169","amber":"fdb848","ceramic":"eeeae1"
}

def color(name):
    return cq.Color(*(i/255 for i in bytes.fromhex(PALETTE[name])))

def dump(path,data):
    path.write_text(json.dumps(data,indent=2,ensure_ascii=False)+"\n")

def edge_table():
    # Check the pin family without importing the electrical generator.
    py=HERE.parent/"hardware"/"design"/"interface.py"
    if not py.is_file():
        return {"validated":False,"reason":"hardware/design/interface.py absent"}
    info={}
    for row in ast.parse(py.read_text()).body:
        if isinstance(row,ast.Assign) and isinstance(row.targets[0],ast.Name):
            key=row.targets[0].id
            if key in ("E28","F24","JR28"):
                info[key]=ast.literal_eval(row.value)
    assert [k+1 for k,v in enumerate(info["E28"]) if v=="GND"]== E["ground_pins"]
    assert [k+1 for k,v in enumerate(info["E28"]) if v.startswith("DET_")]==E["detect_pins"]
    assert len(info["E28"])==E["columns"]*2
    assert all(len(info[k])==J[k]["nx"]*2 for k in ("F24","JR28"))
    return {"validated":True,"pin_count":{k:len(v) for k,v in info.items()}}

def export_variant(variant,parts,args):
    assembly=cq.Assembly(name="G1_"+variant)
    manifest=[]; details=[]
    for p in parts:
        rhs=p.geom.mirror("XZ")
        # Mirroring the already transformed solid produces a right-handed CAD model.
        if not args.meshes_only:
            assembly.add(rhs,name=p.tag,color=color(p.material))
        if args.stage:
            path=args.stage/(p.tag+".stl")
            if not path.exists() or p.tag not in args.done:
                ok=rhs.exportStl(str(path),tolerance=.016,angularTolerance=.105,
                                 relative=False,parallel=False)
                assert ok and path.stat().st_size>80
                args.done.add(p.tag)
            manifest.append({"file":path.name,"tag":p.tag,"group":p.assembly,
                             "material":p.material,"scope":p.scope})
        # A triangulated OCC box includes the export mesh deflection. Take the
        # analytic dimensions instead, independently of the requested STL chord.
        bounds=Bnd_Box()
        BRepBndLib.AddOptimal_s(rhs.wrapped,bounds,False,False)
        x,y,z,X,Y,Z=bounds.Get()
        details.append((variant,p.tag,p.assembly,p.scope,p.material,len(rhs.Solids()),
                       *(f"{(v if abs(v)>1e-6 else 0.):.4f}" for v in (x,-Y,z,X,-y,Z,rhs.Volume()))))
        if p.make and not args.meshes_only and p.tag not in args.made:
            stl=OUT/"parts"/(p.tag+".stl")
            assert rhs.exportStl(str(stl),tolerance=.012,
                    angularTolerance=.1,relative=False,parallel=False)
            args.made.add(p.tag)
    if args.stage:
        dump(args.stage/(variant+".json"),manifest)
    if not args.meshes_only:
        step=OUT/f"G1-{variant}.step"
        assembly.export(str(step),write_pcurves=False)
        assert step.is_file() and step.stat().st_size>10000
    return details

def check_roundtrip(variant,entries):
    path=OUT/f"G1-{variant}.step"
    shape=cq.importers.importStep(str(path)).val()
    expected=sum(k[5] for k in entries)
    size=shape.BoundingBox()
    ret={"solids_after_import":len(shape.Solids()),"solids_before_export":expected,
         "step_bytes":path.stat().st_size,"brep_valid":shape.isValid(),
         "envelope_with_keys_mm":[round(a,4) for a in [size.xlen,size.ylen,size.zlen]]}
    assert ret["brep_valid"] and len(shape.Solids())==expected,ret
    assert abs(size.zlen-HGT)<1e-3
    return ret

def check_printables(made):
    import trimesh
    result={}
    for k in sorted(made):
        m=trimesh.load(str(OUT/"parts"/(k+".stl")),force="mesh")
        result[k]={"closed":bool(m.is_watertight),"consistent_normals":bool(m.is_winding_consistent),
                   "positive_volume":bool(m.volume>0),"faces":int(len(m.faces))}
        assert m.is_watertight and m.is_winding_consistent and m.volume>0,(k,result[k])
    return result

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--stage",type=Path,help="Mesh interchange directory, outside the deliverable folder.")
    ap.add_argument("--meshes-only",action="store_true",help="Skip outputs and fit checks, refresh Blender inputs only.")
    opts=ap.parse_args()
    if opts.meshes_only and not opts.stage:ap.error("--meshes-only requires --stage")
    if opts.stage:opts.stage.mkdir(parents=True,exist_ok=True)
    opts.done=set();opts.made=set()
    if not opts.meshes_only:
        (OUT/"parts").mkdir(parents=True,exist_ok=True)
    start=monotonic()
    data={"revision":D["revision"],"inputs_sha256":{
        f:hashlib.sha256((HERE/f).read_bytes()).hexdigest() for f in ("interface.json","geometry.py","verify.py","build.py")},
          "edge_netlist":edge_table(),**verify.limits()}
    full=[]; groups={}
    for variant in ("CORE","IO"):
        parts=model(variant)
        groups[variant]=parts
        details=export_variant(variant,parts,opts)
        print(variant,"shape export",round(monotonic()-start,2),flush=True)
        full+=details
    if opts.meshes_only:return
    with (OUT/"assembly.csv").open("w",newline="") as fh:
        w=csv.writer(fh);w.writerow(["variant","part","stage","scope","finish","solid_count",
             "x_min","y_min","z_min","x_max","y_max","z_max","nominal_volume_mm3"])
        w.writerows(full)
    data["print_meshes"]=check_printables(opts.made)
    data["joints"]=verify.check_mates(groups["CORE"])
    for variant,parts in groups.items():
        data[variant]=verify.check_assembly(variant,parts)
        data[variant]["step"]=check_roundtrip(variant,[p for p in full if p[0]==variant])
        print(variant,"checks",round(monotonic()-start,2),
              data[variant]["overlaps_mm3"][:5],flush=True)
    data["nominal_fit_ok"]=not any(x["overlaps_mm3"] for x in
             [*data["joints"].values(),data["CORE"],data["IO"]])
    dump(OUT/"verification.json",data)
    if not data["nominal_fit_ok"]:sys.exit("Geometry collision detected")
    print("G1 nominal envelope checks passed",flush=True)
if __name__=="__main__":
    main()
