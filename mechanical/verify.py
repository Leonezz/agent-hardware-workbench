"""Independent fit checks on nominal solids and G1 design budgets.
Nothing here measures a connector, adhesion, spring force or SI on a real assembly.
"""
from itertools import combinations
from pathlib import Path
from collections import Counter
import math
import json
from geometry import (D,G,H,P,J,E,C,I,S,MID,R,B0,B1,U0,U1,L0,HGT,FLOOR,SIDES,BB,
                      MOUNTS,POCKET_FLOOR,BOARD_SEAT,guide_positions,bread_holes,box,cz,
                      interface_points,footprints,stop_pose,cq)
T=D["tolerance_budget"]
V_EPS=1e-5
def volume_intersection(a,b):
    return sum(abs(s.Volume()) for s in a.intersect(b).Solids())

def bb(geom):
    b=geom.BoundingBox()
    return ((b.xmin,b.xmax),(b.ymin,b.ymax),(b.zmin,b.zmax))

def overlap(a,b):
    return all(min(s,t)-max(p,q)>2e-6 for (p,s),(q,t) in zip(a,b))

def matrix():
    """Nominal key coincidence for all 16 relative orientations.
    A/B keyed signature includes the left/right pilot and the bore-row height.
    """
    output=[]
    for n,left in enumerate(SIDES):
        for k in range(4):
            right=SIDES[(n+2-k)%4]
            vx,vy=(1,0) if right in "NS" else (0,1)
            for _ in range(k):
                vx,vy=-vy,vx
            sign=vx if left in "NS" else vy
            assert abs(sign)==1
            rr=[(sign*x,z,d) for x,z,d in guide_positions(right)]
            ll=list(guide_positions(left))
            if E[left]["side"]==E[right]["side"]:
                if E[left]["side"]=="spring":
                    clashing=any(math.hypot(x-y,z-w)<(d+e)/2 for x,z,d in ll for y,w,e in rr)
                    assert clashing
                    status="pilot-to-pilot"
                else:
                    assert 2*E["target_projection"] < G["seam"]-T["mate_gap"]
                    status="target-to-target"
            else:
                aa,bore=(ll,rr) if E[left]["side"]=="spring" else (rr,ll)
                compatible=all(any(math.hypot(x-y,z-w)+d/2<=e/2+E["guide_radial_play"]
                              for y,w,e in bore) for x,z,d in aa)
                status="match" if compatible else "key-mismatch"
            output.append([left,right,k*90,status])
            assert (status=="match") == (k==0),output[-1]
    return output

def limits():
    q={}
    def positive(name,value):
        q[name]=round(value,4)
        if value<=0:
            raise ValueError(f"{name} has no remaining clearance: {value}")
    positive("pcb_wall_nominal",min(P["xy"])-H["wall"])
    positive("pcb_wall_after_xy_budget",q["pcb_wall_nominal"]-T["pcb_position"]-T["pcb_xy"]-T["body_xy"])
    positive("base_solder_ceiling",B0-FLOOR)
    positive("between_pcbs",U0-B1)
    positive("upper_to_cover",L0-U1)
    positive("post_radial_to_board_edge",MOUNTS[0][0]-P["xy"][0]-H["post_d"]/2)
    positive("mount_radial_m25",P["hole_d"]/2-1.25)
    positive("screw_to_shield_driver",min(
          math.hypot(ux-mx,uy-my)-math.hypot(*C["usb"]["plug_keepout"])/2-4
          for mx,my in MOUNTS for ux,uy in (C["usb"]["host"],C["usb"]["power"])))
    positive("driver_sweep_to_io_pocket",MOUNTS[2][1]-(BB["center"][1]+(BB["aperture"][1]+2.55)/2)-4.)
    positive("guide_clearance_xy",(E["target_d"]-E["tip_d"])/2-
             (E["guide_radial_play"]+2*T["contact_true_position"]))
    positive("aperture_bond_land",min((66.2-E["cutout"][0])/2,(11-E["cutout"][1])/2))
    positive("lip_clearance_min",G["seam"]-T["mate_gap"]-E["spring_lip_projection"]
             - E["target_lip_projection"]-2*T["tip_projection"])
    assert abs(E["stop_projection"]+E["target_lip_projection"]-G["seam"])<1e-6
    positive("compression_stop_proud",E["stop_projection"]-E["spring_lip_projection"])
    positive("compression_stop_pair_radial",min(E["pod"][1]/2,
         E["pod"][0]/2-E["magnet_offset"])-E["stop_d"]/2)
    positive("guide_bore_depth_remaining",E["socket_depth"]-(E["guide_projection"]
             +E["target_lip_projection"]-G["seam"]+T["mate_gap"]+2*T["tip_projection"]))
    positive("pilot_lead_before_ground",E["guide_projection"]+E["target_lip_projection"]-
             E["spring_free_projection"]-E["mate"]["ground_extra"]-E["target_projection"]-
             4*T["tip_projection"])
    order={}
    for mode,extra in [("ground",E["mate"]["ground_extra"]),("signal",0),("detect",E["mate"]["detect_extra"])]:
        delta=E["spring_free_projection"]+extra+E["target_projection"]-G["seam"]
        tol=T["mate_gap"]+2*T["tip_projection"]
        order[mode]=[round(i,3) for i in (delta-tol,delta,delta+tol)]
        positive(mode+"_compression_min",delta-tol)
        positive(mode+"_travel_remaining",E["max_compression"]-delta-tol)
    usb=C["usb"]
    positive("usb_recess",HGT-U1-usb["body"][2])
    positive("usb_overmold_gap_nominal",usb["mated_overmold_gap"]-q["usb_recess"])
    zerr=T["standoff_z"]+T["panel_z"]+usb["height_tolerance"]
    positive("usb_recess_low_limit",q["usb_recess"]-zerr)
    positive("usb_overmold_min_budget",q["usb_overmold_gap_nominal"]-zerr)
    positive("usb_body_clearance_xy",min((a-b)/2 for a,b in zip(usb["aperture"],usb["body"])))
    positive("usb_after_position_budget",q["usb_body_clearance_xy"]-T["pcb_position"]-
             T["body_xy"]-T["contact_true_position"])
    positive("plug_housing_gap",usb["power"][0]-usb["host"][0]-usb["plug_keepout"][0])
    positive("plug_to_stop",C["stop"]["center"][0]-usb["power"][0]-usb["plug_keepout"][0]/2-
             C["stop"]["cap_d"]/2)
    k=C["stop"]
    positive("stop_to_fixed_body_at_full_travel",L0-k["flange_below_panel"]-U1-k["body"][2]-k["travel"])
    positive("stop_to_retainer_radial",(k["retainer_id"]-k["flange_d"])/2)
    positive("stop_to_plunger_radial",(k["seat_id"]-k["plunger_d"])/2-
             T["pcb_position"]-T["body_xy"]-T["contact_true_position"])
    positive("stop_compliant_deflection",k["travel"]-k["switch_travel"]-k["contact_gap"])
    positive("stop_pad_remaining",k["pad_thick"]-q["stop_compliant_deflection"])
    hdr=I["header"]
    positive("header_recess",HGT-U1-hdr["body"][2])
    positive("header_receptacle_to_cover",min((a-b)/2 for a,b in zip(hdr["aperture"],hdr["body"])))
    positive("jumper_block_clearance",min((a-b)/2 for a,b in zip(hdr["aperture"],[25.4,2.54]))-T["pcb_position"]-T["body_xy"])
    positive("io_tray_to_pcb",POCKET_FLOOR-U1)
    positive("io_fit_xy",min((a-b)/2 for a,b in zip(BB["aperture"],BB["size"])))
    positive("io_insert_recess",HGT-BOARD_SEAT-BB["size"][2])
    positive("io_led_to_tray",min(abs(y-BB["center"][1]) for y in I["guide_leds"]["rows_y"])-
             (BB["aperture"][1]+2.55)/2-(I["guide_leds"]["lens_d"]+.55)/2)
    positive("cap_to_aperture",(C["stop"]["aperture_d"]-C["stop"]["cap_d"])/2)
    for tag in ("F24","JR28","E28","J10"):
        drill,land,shaft=P["through"][tag]
        positive(tag+"_coaxial_radial",drill/2-shaft/math.sqrt(2))
        positive(tag+"_annulus",(land-drill)/2)
    positive("tail_to_base_floor",B0-FLOOR-P["through"]["tail"])
    positive("feedthrough_radial",(E["feedthrough_d"]-E["barrel_d"])/2)
    positive("feedthrough_web",E["pitch"]-E["feedthrough_d"])
    assert len(list(footprints("CORE","base")))==164
    assert len(list(footprints("CORE","upper")))==28
    assert len(list(footprints("IO","upper")))==34
    assert len(set(bread_holes()))==400
    assert abs(G["pitch"]-G["body"]-G["seam"])<1e-8
    assert abs(U0-B1-P["mated_height_between_faces"])<1e-8
    assert all(len(list(interface_points(s)))==28 for s in SIDES)
    assert len(E["ground_pins"])==6
    for side in SIDES:
        t=0 if side in "NS" else 1
        for k in ("pad1","pad15"):
            assert E[side][k][t]==MID-13
        for i,k in enumerate(("pad1","pad15")):
            from_wall=E[side][k][1-t] if side in "NW" else S-E[side][k][1-t]
            assert abs(from_wall-P["xy"][1-t]-E["board_land_offset"][i])<1e-6
    for k in ("F24","JR28"):
        j=J[k]
        assert j["center"]==[j["pin1"][0]+j["nx"]-1,j["pin1"][1]+1]
    return {"positive_clearances_mm":q,"spring_min_nominal_max_mm":order,
            "contact_sequence_worst_case_margin_mm":{
                "ground_before_signal":round(E["mate"]["ground_extra"]-4*T["tip_projection"],4),
                "signal_before_detect":round(-E["mate"]["detect_extra"]-4*T["tip_projection"],4)},
            "rotation_test_rows":["wall","neighbor_wall","clockwise_deg","result"],
            "rotation_tests":matrix(),
            "grid_test":{"body_mm":round(G["pitch"]+S,3),"contacts_in_2x2":112,
                         "rule":"Build two complete rows first, then bring them together normal to the seam."},
            "qualification_limits":[
             "Nominal shape fits and selected arithmetic extremes only. No live mate or hot-plug.",
             "The 3D printed inserts use nominal dimensions. Supplier springs, adhesion, force, metal shielding, contact longevity, thermal and SI qualification are outstanding.",
             "Connector pairs represent the mating envelope. This is not a production release.",
             "Stop pad thickness must be selected after measuring the actual switch. Verify force vs. travel, return, adhesion and long-term compression set.",
             "The upper hardware and board outline are checked separately from the component placement envelopes."]}

def check_stop(shapes):
    """Nominal kinematics only. A hard-stop shelf diverts force into the lid."""
    k=C["stop"]
    gap=k["contact_gap"]; pad=k["pad_thick"]
    travel=k["travel"]; maximum=k["switch_travel"]
    hits=[];poses=[]
    for delta in sorted(set([0.,maximum+gap,*[travel*i/8 for i in range(1,9)]])):
        positioned,moved,compressed=stop_pose(shapes,delta)
        tested=list(positioned.items())+[("lid",shapes["11_core_cover"])]
        for (a,sa),(b,sb) in combinations(tested,2):
            if not overlap(bb(sa),bb(sb)):continue
            vol=volume_intersection(sa,sb)
            if vol>V_EPS:hits.append(["STOP press",a,b,delta,round(vol,6)])
        poses.append([round(v,4) for v in (delta,moved,compressed,travel-delta)])
    assert abs(poses[-1][1]-maximum)<1e-6
    # H is printed to 2 decimals. The general tolerance is +/-0.20 mm.
    # Board-to-lid setting uses the two actual PCB surfaces as its datum.
    total=k["height_tolerance"]+T["standoff_z"]
    return {"columns_mm":["cap","actuator","pad_compression","remaining_to_hard_stop"],
            "samples":poses,"overlaps_mm3":hits,
            "selected_pad_range_estimate_mm":[round(pad-total,3),round(pad+total,3)],
            "fixed_pad_covers_full_tolerance":total<=travel-maximum-gap,
            "note":"Select a shim to match the measured free gap. No force or elastomer model."}

def check_assembly(variant,parts):
    shapes={p.tag:p.geom for p in parts}
    assert len(shapes)==len(parts)
    groups={p.tag:p.assembly for p in parts}
    stats=Counter()
    solids=[]; failures=[]
    # Each part is a solid or compound. Test actual OCC volumes after rejecting
    # disjoint bounding boxes, including repeated members of the same compound.
    for tag,s in shapes.items():
        if not s.isValid() or s.Volume()<V_EPS:
            failures.append(["invalid",tag])
        for i,q in enumerate(s.Solids()):
            solids.append((tag+"#"+str(i),q,bb(q)))
    for (ta,a,ba),(tb,b,bc) in combinations(solids,2):
        stats["pairs"]+=1
        if not overlap(ba,bc):continue
        stats["boolean_pairs"]+=1
        vol=volume_intersection(a,b)
        if vol>V_EPS: failures.append([ta,tb,round(vol,7)])
    steps=[]
    # Every group translates along the chosen insertion axis. Distances are sampled
    # near interfaces and far enough to include first entry. No diagonal insertion.
    stages=[("tray",),("base",),("pillars",),*[(f"port_{s}",) for s in SIDES],
            ("upper",),("ties",),("seal",),("controls","panel"),("screws",)]
    if variant=="IO":stages.append(("insert",))
    past=[]
    for k in stages:
        curr=[p for p in parts if p.assembly in k]
        axis={"port_N":(0,-1,0),"port_S":(0,1,0),
              "port_E":(1,0,0),"port_W":(-1,0,0)}.get(k[0],(0,0,1))
        distances=(.15,.6,1.5,3.,5.) if k[0].startswith("port_") else (.2,.75,1.6,3.,6.,10.,16.,24.,34.)
        moving=[q for q in solids if groups[q[0].split("#")[0]] in k]
        fixed=[q for q in solids if groups[q[0].split("#")[0]] in past]
        tests=0
        for delta in distances:
            step=tuple(i*delta for i in axis)
            for ta,a,ba in moving:
                shifted=[(u+v,w+v) for (u,w),v in zip(ba,step)]
                for tb,b,bc in fixed:
                    if not overlap(shifted,bc): continue
                    tests+=1
                    vol=volume_intersection(a.translate(step),b)
                    if vol>V_EPS:failures.append(["insertion",ta,tb,delta,round(vol,6)])
        if curr:steps.append({"group":"+".join(k),"delta_mm":list(distances),"checks":tests})
        past+=k
    # Model the driver as an 8 mm diameter sweep at the four standoffs.
    for x,y in MOUNTS:
        screw_zone=cz(x,y,HGT,8.0,28.0)
        for tag,shape,bx in solids:
            if overlap(bb(screw_zone),bx) and volume_intersection(screw_zone,shape)>V_EPS:
                failures.append(["driver",x,y,tag])
    strokes=check_stop(shapes) if variant=="CORE" else None
    if strokes:failures+=strokes["overlaps_mm3"]
    return {"components":len(shapes),"solids":len(solids),"tested_pairs":stats["pairs"],
            **({"stop_stroke":strokes} if strokes else {}),
            "positive_bbox_pairs":stats["boolean_pairs"],"insertion_samples":steps,
            "overlaps_mm3":failures,"threshold_mm3":V_EPS}

def check_mates(parts):
    """Check the two nominal joints and the approach of the rigid neighboring shell."""
    results={}
    for left,right,direction in [("E","W",(1,0,0)),("N","S",(0,-1,0))]:
        aa=[p for p in parts if p.assembly=="port_"+left or p.assembly=="tray"]
        bbparts=[p for p in parts if p.assembly=="port_"+right or p.assembly=="tray"]
        hits=[]; pairs=0
        pins=next(p.geom.Solids() for p in aa if p.tag==left+"_contacts")
        pads=next(p.geom.Solids() for p in bbparts if p.tag==right+"_contacts")
        assert len(pins)==len(pads)==2*E["columns"]
        # Tangent coordinates are global for both sides. Test actual opposing faces
        # for zero separation as well as zero volumetric overlap at the mated pitch.
        step=tuple(v*G["pitch"] for v in direction)
        housing=next(p.geom for p in aa if p.tag==left+"_cassette_spring")
        receiver=next(p.geom for p in bbparts if p.tag==right+"_cassette_target").translate(step)
        stop_gap=housing.distance(receiver)
        if stop_gap>.0001:hits.append(["unseated hard stop",left,right,stop_gap])
        gaps=[]
        for num,(pin,pad) in enumerate(zip(pins,pads),1):
            separation=pin.distance(pad.translate(step))
            gaps.append(separation)
            if separation>.0001:hits.append(["open contact",left,right,num,separation])
        for delta in (.0,.15,.5,.9,1.5,2.0,3.0):
            step=tuple(v*(G["pitch"]+delta) for v in direction)
            for a in aa:
                for b in bbparts:
                    moved=b.geom.translate(step)
                    if not overlap(bb(a.geom),bb(moved)):continue
                    pairs+=1
                    vol=volume_intersection(a.geom,moved)
                    if vol>V_EPS:hits.append([a.tag,b.tag,delta,round(vol,7)])
        results[left+right]={"broadphase_hits":pairs,"overlaps_mm3":hits,
                             "mated_contacts":len(gaps),"max_face_gap_mm":round(max(gaps),6),
                             "stop_gap_mm":round(stop_gap,6),
                             "tip_model":"At nominal compression, free travel checked separately"}
    return results
