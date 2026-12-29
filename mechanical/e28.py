#!/usr/bin/env python3
"""G1 E28 custom interconnect study. Run mechanical/rebuild.sh e28.

Local axes are u along contacts, v inward from a module wall, z above the
table. N and S are the representative mated pair. The exported STEP uses
global X, -Y, Z (N module at the origin). All dimensions in mm. Manufacturing
targets below are proposed constraints, not measurements or catalogue data.
"""
import argparse
import csv
from functools import cache
from itertools import combinations
import json
from math import hypot, pi, sqrt, acos
from pathlib import Path
import re
import sys

from geometry import (cq, D, G, H, E, P, S, B0, B1, U0, MID, SIDES, HERE,
                      box, cy, cz, joined, remove, edge_parts, interface_points, edge_at)
from verify import matrix, volume_intersection

sys.path.insert(0, str(HERE.parent / "hardware"))
from design.interface import edge as electrical_names

T = D["tolerance_budget"]
DRILL, LAND, PIN = P["through"]["E28"]
SEAM, PITCH = G["seam"], E["pitch"]
Z = E["rows_z"]
ROW = [P["xy"][1] + dv for dv in E["board_land_offset"]]
TAIL = B0 - P["through"]["tail"]
WIPER_D, SLIDE_D = .82, .74
SLEEVE_FRONT, SEAT, BACK = -.80, -.64, 2.76
SHAFT_GUIDE_D, PISTON_LEN = .56, .36
COIL_WIRE, COIL_MEAN, ACTIVE, END_TURNS = .075, .62, 14, 2
G_SHEAR, PRELOAD = 74000., .55
K_SPRING = G_SHEAR * COIL_WIRE**4 / (8*COIL_MEAN**3*ACTIVE)
COIL_OPEN = BACK - SEAT - PISTON_LEN
COIL_FREE = COIL_OPEN + PRELOAD
REAR, NOSE, RIGID, PAD_FACE, PAD_END = 3., 3.1, 3.80, 4.60, 4.80
BUTTON_FREE_FRONT, BUTTON_D0, BUTTON_HOLE, PAD_D = 2.62, .90, 1.30, 1.30
BUTTON_L0, BUTTON_L = PAD_FACE - BUTTON_FREE_FRONT, PAD_FACE - REAR
BUTTON_D = BUTTON_D0 * sqrt(BUTTON_L0 / BUTTON_L)
PAD_HOLE = 1.32
SHIFT, BEND_R = .45, .20
RAMP_A, RAMP_B, RETURN_A, RETURN_B = 4.90, 5.48, 9.10, 8.10
BOARD_PLATE, ANNULAR_CU = .025, .035
PART_COLORS = {
    'sleeve': (.81,.55,.18), 'piston': (1,.77,.31), 'target': (.99,.72,.27),
    'spring': (.57,.64,.69), 'bond': (.45,.61,.68), 'conductor': (.78,.39,.18),
    'button': (.74,.59,.27), 'solder': (.69,.75,.80), 'pth': (.85,.51,.21),
    'cassette': (.16,.22,.25), 'retainer': (.32,.34,.34), 'magnets': (.56,.60,.65),
    'socket': (.21,.34,.36), 'nose': (.24,.53,.51), 'board': (.07,.27,.24),
}
EPS = 1e-6


def group(n):
    if n in E['ground_pins']:
        return 'GND'
    if n in E['detect_pins']:
        return 'DET'
    return 'STD'


def stroke(kind):
    offset = {'GND': E['mate']['ground_extra'], 'STD': 0., 'DET': E['mate']['detect_extra']}[kind]
    return E['spring_free_projection'] + offset + E['target_projection'] - SEAM


def v_cylinder(y0, y1, d):
    return cy(0, y0, y1, 0, d)


def united(first, *others):
    s = first.fuse(*others).clean()
    if len(s.Solids()) != 1 or not s.isValid():
        raise ValueError("Expected a continuous solid")
    return s.Solids()[0]


@cache
def front(kind):
    """The piston conducts via two sliding band sectors, not through the coil."""
    if kind == 'target':
        field = -E['target_lip_projection'] + .28
        return {'target': united(v_cylinder(-E['target_projection'],field,E['target_d']),
                                 v_cylinder(field,REAR,E['barrel_d']))}
    bore = v_cylinder(SEAT,BACK,WIPER_D)
    mouth = v_cylinder(SLEEVE_FRONT-.02, SEAT+.02, SHAFT_GUIDE_D)
    sleeve = v_cylinder(SLEEVE_FRONT,REAR,E['barrel_d']).cut(bore.fuse(mouth)).clean()
    f = SEAT + stroke(kind)
    foot = f + PISTON_LEN
    # Envelope at contact pressure. The two opposed lobes touch the barrel
    # over finite cylindrical patches; split and plating process require tooling.
    band = v_cylinder(f+.09,f+.27,WIPER_D).intersect(box(0,f+.18,-.10,1.,.22,.20))
    piston = united(v_cylinder(E['target_projection']-SEAM,f+.02,E['tip_d']),
                     v_cylinder(f,foot,SLIDE_D), band)
    return dict(sleeve=sleeve, piston=piston, spring=coil(foot, BACK))


def coil(start, end):
    """Nominal mated helix. End seats are represented as two closed turns."""
    d, r = COIL_WIRE, COIL_MEAN/2
    length = end - start - 3*d
    assert length / ACTIVE > d
    spine = cq.Wire.makeHelix(length/ACTIVE, length, r)
    helix = (cq.Workplane("XZ").center(r,0).circle(d/2)
             .sweep(spine,isFrenet=True).val().rotate((0,0,0),(1,0,0),-90)
             .translate((0,start+1.5*d,0)))
    seats = [cq.Solid.makeTorus(r, d/2, (0,v,0),(0,1,0)) for v in (start+d/2,end-d/2)]
    return joined([helix,*seats])


@cache
def bond(kind):
    """Annular insulating potting in the existing 1.17 bore holds the rear load."""
    start = -E[kind+'_lip_projection'] + .36
    return v_cylinder(start,2.92,E['feedthrough_d']).cut(
        v_cylinder(start-.02,2.94,E['barrel_d']))


@cache
def conductor(row):
    """Mirror-opposed jogs cross in projection only. The foot returns to u=0."""
    z, y = Z[row], ROW[row]
    offset = (1-2*row)*SHIFT
    a, b = PIN/2, BEND_R + PIN/2
    cy0, cz0 = y-b, z-b
    assert cy0 > RAMP_B and cz0 > RETURN_A
    land = cy(0,PAD_FACE,PAD_END,z,PAD_D)
    ramp = [(0,PAD_END), (0,RAMP_A), (offset,RAMP_B), (offset,cy0)]
    top = (cq.Workplane("XY",origin=(0,0,z-a))
           .polyline([(u-a,v) for u,v in ramp]+[(u+a,v) for u,v in reversed(ramp)])
           .close().extrude(PIN).val())
    r, rr = BEND_R, BEND_R+PIN
    bend = (cq.Workplane("YZ",origin=(offset-a,cy0,cz0))
            .moveTo(0,r).lineTo(0,rr).threePointArc((rr/sqrt(2),rr/sqrt(2)),(rr,0))
            .lineTo(r,0).threePointArc((r/sqrt(2),r/sqrt(2)),(0,r)).close().extrude(PIN).val())
    leg = [(offset,cz0), (offset,RETURN_A), (0,RETURN_B), (0,TAIL)]
    foot = (cq.Workplane("XZ",origin=(0,y+a,0))
            .polyline([(u-a,w) for u,w in leg]+[(u+a,w) for u,w in reversed(leg)])
            .close().extrude(PIN).val())
    return united(land,top,bend,foot)


@cache
def via(rectangular):
    """Representative plated barrel, plated lands and idealized solder fill."""
    def land(z):
        return box(0,0,z,LAND,LAND,ANNULAR_CU) if rectangular else cz(0,0,z,LAND,ANNULAR_CU)
    core = united(cz(0,0,B0,DRILL+2*BOARD_PLATE,B1-B0),land(B0),land(B1-ANNULAR_CU))
    pth = core.cut(cz(0,0,B0-.1,DRILL,B1-B0+.2))
    solder = united(cz(0,0,B0,DRILL,B1-B0),
                     cq.Solid.makeCone(.35,.58,.32,(0,0,B0-.32)))
    solder = solder.cut(box(0,0,B0-.4,PIN,PIN,B1-B0+.6))
    return core,pth,solder


def shift(s,x=0,y=0,z=0):
    return s.translate((x,y,z))


@cache
def insulators():
    """Replace the two former adapter envelopes, preserving the actual outer profiles."""
    adapter = box(0,6.60,B1,32,7,8.9,.60)
    bridge = box(0,3.05,9.2,28,.10,4.6,.35,True)
    tangent = [(n,x,z,(n-1)//14) for n,x,z in interface_points('N')]
    nose_tool = box(0,(RIGID+2)/2,6,40,RIGID-2,11)
    bores = [cy(x,2.85,PAD_FACE,z,BUTTON_HOLE) for n,x,z,row in tangent]
    nose = remove(united(bridge,adapter.intersect(nose_tool)),bores)
    # Mold ridges around the leadframe. The flat contact faces remain exposed.
    rigid = adapter.cut(nose_tool)
    entrances = [cy(x,3.7,PAD_END,z,PAD_HOLE) for n,x,z,row in tangent]
    rigid = remove(rigid,entrances)
    rigid = remove(rigid,[shift(conductor(row),x) for n,x,z,row in tangent])
    coupon = box(0,8.,B0,34,8.,B1-B0)
    pcb = remove(coupon,[shift(via(n==1)[0],x,ROW[row]) for n,x,z,row in tangent])
    return {'nose':nose,'socket':rigid,'board':pcb}


@cache
def rear_button():
    return v_cylinder(REAR,PAD_FACE,BUTTON_D)


@cache
def stack(row,kind,square=False):
    """Pin-local solids in their electrically connected order, outside to board."""
    z, y = Z[row], ROW[row]
    front_parts = front(kind)
    seq = ['target'] if kind=='target' else ['piston','sleeve']
    pth, solder = via(square)[1:]
    return [(key,shift(front_parts[key],z=z)) for key in seq] + [
        ('button',shift(rear_button(),z=z)), ('conductor',conductor(row)),
        ('solder',shift(solder,y=y)), ('pth',shift(pth,y=y))]


@cache
def path_test(row,kind,square):
    components = stack(row,kind,square)
    gaps = []
    for (p,a),(q,b) in zip(components,components[1:]):
        gap = a.distance(b)
        assert len(a.Solids()) == len(b.Solids()) == 1 and a.isValid() and b.isValid()
        if gap > EPS or volume_intersection(a,b)>EPS:
            raise ValueError(('open or interfering contact',kind,row,p,q,gap))
        gaps.append(gap)
    return max(gaps)


@cache
def clearance(row,other_row,delta,face):
    # Shapes differ only by translation, by row and by cassette sex. A
    # bounding solid for the entire plunger encloses its moving stem, head,
    # spring and annular wipers throughout travel. Include PTH and solder.
    def envelope(r):
        center = Z[r]
        head = (front('target')['target'] if face=='target' else
                v_cylinder(-E['spring_free_projection']-E['mate']['ground_extra'],REAR,E['barrel_d']))
        full = [shift(head,z=center),shift(rear_button(),z=center),conductor(r)]
        # A square pad encloses either KiCad pad shape.
        full.append(box(0,ROW[r],B0-.32,LAND,LAND,B1-B0+.32))
        return joined(full)
    return envelope(row).distance(shift(envelope(other_row),delta))


def numeric_group(s, pattern):
    return list(map(float,re.search(pattern,s).group(1).split()))


def actual_pads():
    """Read the placed KiCad board, not a second copy of the schematic pin table."""
    board = (HERE.parent/'hardware/output/base/base.kicad_pcb').read_text()
    pads = {}
    for item in board.split('\n\t(footprint "G1:E28_')[1:]:
        face = item[0]
        body = item.split('\n\t)\n',1)[0]
        anchor = numeric_group(body,r'\(at ([^)]+)\)')
        assert anchor==E[face]['pad1'] and '(layer "F.Cu")' in body
        ref = re.search(r'\(property "Reference" "([^"]+)"',body).group(1)
        assert ref=='J'+str(SIDES.index(face)+1)
        for p in body.split('\n\t\t(pad "')[1:]:
            p = p.split('\n\t\t)\n',1)[0]
            n = int(p.split('"',1)[0])
            u,v = numeric_group(p,r'\(at ([^)]+)\)')
            net = re.search(r'\(net (?:\d+ )?"([^"]+)"\)',p).group(1)
            assert net==electrical_names(face)[n-1]
            assert ('thru_hole rect' if n==1 else 'thru_hole circle') in p
            assert numeric_group(p,r'\(size ([^)]+)\)')==[LAND,LAND]
            assert numeric_group(p,r'\(drill ([^)]+)\)')==[DRILL]
            pads[face,n]=(ref,anchor[0]+u,anchor[1]+v,net)
    assert len(pads)==4*28
    return pads


def verify_paths():
    pads=actual_pads()
    data=[]
    opposite={'N':'S','E':'W','S':'N','W':'E'}
    swaps={'TXP':'RXP','TXN':'RXN','RXP':'TXP','RXN':'TXN','DET_S':'DET_RET','DET_RET':'DET_S'}
    # The flat mating patch is common to every contact. Check the tip in
    # each compressed state against the target in its reflected position.
    target=front('target')['target'].mirror('XZ').translate((0,-SEAM,0))
    for kind in ('GND','STD','DET'):
        piston=front(kind)['piston']
        assert piston.distance(target)<EPS and volume_intersection(piston,target)<EPS
    for face in SIDES:
        other=opposite[face]
        sex=E[face]['side']
        points=list(interface_points(face))
        nearest={n:float('inf') for n,_,_ in points}
        for (a,u,_),(b,v,_) in combinations(points,2):
            # Every conductor is within ±0.775 of its column. Larger
            # separations are bounded analytically without new BRep calls.
            d=(abs(v-u)-E['target_d'] if abs(v-u)>PITCH else
               clearance((a-1)//14,(b-1)//14,v-u,sex))
            if d<=EPS:raise ValueError(('pin short',face,a,b,d))
            for n in (a,b):nearest[n]=min(nearest[n],d)
        for n,u,z in points:
            ref,x,y,net=pads[face,n]
            role=net.removeprefix(face+'_')
            mate_net=pads[other,n][3]
            assert mate_net.removeprefix(other+'_')==swaps.get(role,role)
            assert (role=='GND')==(group(n)=='GND')
            assert role.startswith('DET_')==(group(n)=='DET')
            row=(n-1)//14
            lead=shift(conductor(row),u)
            tail_slice=lead.intersect(box(u,ROW[row],TAIL+.02,1,1,.20))
            foot=edge_at(tail_slice,face).Center()
            assert hypot(foot.x-x,foot.y-y)<EPS
            # Check global mate XY and Z after translation by one module.
            def center(side):
                d=SEAM-E['target_projection'] if E[side]['side']=='spring' else E['target_projection']
                return edge_at(v_cylinder(-d-.01,-d+.01,.1).translate((u,0,z)),side).Center()
            left,right=center(face),center(other)
            dx,dy={'N':(0,-1),'E':(1,0),'S':(0,1),'W':(-1,0)}[face]
            assert (left-right-cq.Vector(dx*G['pitch'],dy*G['pitch'],0)).Length<EPS
            gap=path_test(row,group(n) if sex=='spring' else 'target',n==1)
            data.append(dict(face=face,ref=ref,pin=n,net=net,mate=other,mate_pin=n,mate_net=mate_net,
                             contact_class=group(n),cassette=sex,column_u_mm=u,contact_z_mm=z,
                             pad_x_mm=x,pad_y_mm=y,tail_end_z_mm=TAIL,jog_u_mm=(1-2*row)*SHIFT,
                             compression_mm=round(stroke(group(n)),3),max_link_gap_mm=round(gap,6),
                             nearest_other_pin_lower_bound_mm=round(nearest[n],4)))
    return data


def lens(r,s,d):
    if d>=r+s:return 0.
    if d<=abs(r-s):return pi*min(r,s)**2
    return (r*r*acos((d*d+r*r-s*s)/(2*d*r))+s*s*acos((d*d+s*s-r*r)/(2*d*s))
            -.5*sqrt((-d+r+s)*(d+r-s)*(d-r+s)*(d+r+s)))


def budgets():
    # Additional manufacturing targets are local allocations for this
    # candidate, not tolerances inherited from the shell.
    assumptions=dict(pad_axial=.03, button_height=.03, pod_end=.05, nose_axial=.03,
                     lead_position=.05,lead_width=.01,pin_hole_registration=.04,
                     finished_hole_d=.02,tip_d=.01,target_d=.02,barrel_d=.01,
                     rear_position_radial=.04,button_flex_radial=.04,button_d=.02,
                     button_bore_d=.02,feedthrough_d=.02,coil_k_fraction=.15,
                     contact_concentricity=.02,guide_d=.01,button_pad_d=.01,
                     wiper_free_d=.84,wiper_free_d_tolerance=.005,bore_d_tolerance=.005,
                     spring_preload=.05,plunger_friction_N=.012,coil_wire_d=.002,
                     button_k_min_N_mm=.14,button_k_max_N_mm=.22,
                     gasket_max_N=1.,hold_factor=1.5,bond_factor=2.)
    a=assumptions
    margins={}
    def require(name,x):
        if x<=0:raise ValueError((name,x))
        margins[name]=x
    dt=T['mate_gap']+2*T['tip_projection']
    groups={}
    for kind in ('GND','STD','DET'):
        count=sum(group(i)==kind for i in range(1,29))
        comp=stroke(kind)
        require(kind+'_engaged',comp-dt)
        require(kind+'_travel_spare',E['max_compression']-comp-dt)
        low=(PRELOAD-a['spring_preload']+comp-dt)*K_SPRING*(1-a['coil_k_fraction'])-a['plunger_friction_N']
        high=(PRELOAD+a['spring_preload']+comp+dt)*K_SPRING*(1+a['coil_k_fraction'])+a['plunger_friction_N']
        assert low>0
        groups[kind]=dict(count=count,stroke_mm=[comp-dt,comp,comp+dt],
                          force_N=[low,K_SPRING*(PRELOAD+comp),high],
                          open_projection_mm=SEAM-E['target_projection']+comp,
                          installed_coil_length_mm=COIL_OPEN-comp)
    f=[sum(g['count']*g['force_N'][i] for g in groups.values()) for i in range(3)]
    sp=E['max_compression']
    require('solid_height_margin_at_full_travel',
            COIL_OPEN-sp-(ACTIVE+END_TURNS)*(COIL_WIRE+a['coil_wire_d']))
    require('tip_proud_at_full_detect_travel',
            groups['DET']['open_projection_mm']-T['tip_projection']-sp+SLEEVE_FRONT)
    require('spring_radial_nominal',(WIPER_D-COIL_MEAN-COIL_WIRE)/2)
    require('face_capture_radial',(E['target_d']-a['target_d']-E['tip_d']-a['tip_d'])/2
            - E['guide_radial_play'] - 2*T['contact_true_position'])
    require('target_gap',PITCH-E['target_d']-a['target_d']-2*T['contact_true_position'])
    require('potting_radial',(E['feedthrough_d']-a['feedthrough_d']-E['barrel_d']-a['barrel_d'])/2
            -a['contact_concentricity'])
    require('shaft_guide_radial',(SHAFT_GUIDE_D-a['guide_d']-E['tip_d']-a['tip_d'])/2)
    wipe=(a['wiper_free_d']-WIPER_D)/2
    dw=(a['wiper_free_d_tolerance']+a['bore_d_tolerance'])/2
    require('sliding_band_min_squeeze',wipe-dw)
    require('crossing_web',conductor(0).distance(conductor(1))-2*a['lead_position']-a['lead_width'])
    require('adjacent_crossing_web',PITCH-2*SHIFT-PIN-2*a['lead_position']-a['lead_width'])
    require('tail_fit_radial',(DRILL-a['finished_hole_d'])/2
            -(PIN+a['lead_width'])/sqrt(2)-a['pin_hole_registration'])
    require('tail_to_floor',TAIL-H['foot']-H['bottom_thickness']-T['standoff_z']-T['board_thickness'])
    require('upper_board_nominal',U0-(B1+8.9))
    # Stack tolerances along insertion normal and in the contact plane separately.
    dv=T['pcb_position']+a['pad_axial']+a['pod_end']
    error=dv+a['button_height']
    compression=REAR-BUTTON_FREE_FRONT
    window=[compression-error,compression,compression+error]
    require('rear_min_squeeze',window[0])
    require('hard_back_to_pod',RIGID-REAR-dv)
    require('board_lowering_to_inner_wall',BUTTON_FREE_FRONT-H['wall']-T['body_xy']
            -T['pcb_position']-a['pad_axial']-a['button_height'])
    shift_xz=(hypot(T['pcb_position']+T['pcb_xy'],T['standoff_z']+T['board_thickness'])
              +T['contact_true_position']+a['rear_position_radial']+a['button_flex_radial'])
    max_d=(BUTTON_D0+a['button_d'])*sqrt((BUTTON_L0+a['button_height'])/(BUTTON_L-dv))
    require('rear_bore_radial',(BUTTON_HOLE-a['button_bore_d']-max_d)/2-a['button_flex_radial'])
    require('rear_pad_radial',(PAD_D-a['button_pad_d']-max_d)/2-a['button_flex_radial'])
    require('rear_wrong_pin_gap',PITCH-shift_xz-(max_d+E['barrel_d']+a['barrel_d'])/2)
    overlap=lens((BUTTON_D0-a['button_d'])/2,(E['barrel_d']-a['barrel_d'])/2,shift_xz)
    assert overlap>0
    reaction=28*window[2]*a['button_k_max_N_mm']+a['gasket_max_N']
    projected_area=32*8.9-28*pi*((BUTTON_HOLE-a['button_bore_d'])/2)**2
    index=COIL_MEAN/COIL_WIRE
    wahl=(4*index-1)/(4*index-4)+.615/index
    shear=wahl*8*COIL_MEAN*K_SPRING*(sp+PRELOAD)/(pi*COIL_WIRE**3)
    return dict(
        local_assumptions_mm_unless_named=assumptions,positive_margins_mm=margins,
        front=dict(groups=groups,total_force_N=f,spring_k_N_mm=K_SPRING,
                   free_coil_length_mm=COIL_FREE,wire_mm=COIL_WIRE,mean_d_mm=COIL_MEAN,
                   active_turns=ACTIVE,end_turns=END_TURNS,preload_mm=PRELOAD,
                   proposed_wiper_radial_squeeze_mm=[wipe-dw,wipe,wipe+dw],
                   assumed_shear_modulus_MPa=G_SHEAR,nominal_full_travel_Wahl_shear_MPa=shear,
                   hard_stop_seam_mm=E['stop_projection']+E['target_lip_projection'],
                   magnet_face_gap_nominal_mm=SEAM+2*.22,
                   qualification_gap_mm=SEAM+T['mate_gap']+2*(.22+T['tip_projection']),
                   minimum_two_pair_magnet_force_N=f[2]*a['hold_factor'],
                   sequence_margin_mm={'GND_first':E['mate']['ground_extra']-4*T['tip_projection'],
                                       'DET_last':-E['mate']['detect_extra']-4*T['tip_projection']}),
        rear=dict(button_free_length_mm=BUTTON_L0,button_installed_length_mm=BUTTON_L,
                  axial_stack_mm=dv,stroke_mm=window,diameter_volume_proxy_mm=max_d,
                  squeeze_fraction=[window[0]/(BUTTON_L0+a['button_height']),window[1]/BUTTON_L0,
                                    window[2]/(BUTTON_L0-a['button_height'])],
                  hard_face_clearance_without_soft_nose_mm=NOSE-REAR-dv,
                  gasket_max_interference_mm=dv+a['nose_axial'],
                  gasket_max_strain=(dv+a['nose_axial'])/(RIGID-REAR+a['nose_axial']),
                  gasket_projected_area_upper_bound_mm2=projected_area,
                  gasket_pressure_screen_kPa=1000*a['gasket_max_N']/projected_area,
                  worst_offset_mm=shift_xz,
                  barrel_button_min_geometric_overlap_mm2=overlap,
                  load_per_contact_N=[window[0]*a['button_k_min_N_mm'],window[2]*a['button_k_max_N_mm']],
                  max_reaction_at_board_and_cassette_N=reaction,
                  minimum_unmated_retention_N=reaction*a['bond_factor'],
                  extraction_requirement='Test each cassette to 2 x (rear max reaction + measured peak magnetic pull at minimum gap); also test off-axis peel.'))


@cache
def installed(face):
    """Keep identical shell, pilots, stops, magnet pockets and cassette outlines."""
    return {p.tag[2:]:p.geom for p in edge_parts(face) if p.scope!='envelope'}


def fit_checks():
    # Mirror symmetry and repeated die geometry permit tests on one central
    # column per sex and on the edge column at the rounded end of the array.
    inserts=insulators()
    body=joined(inserts.values())
    assert all(a.isValid() and len(a.Solids())==1 for a in inserts.values())
    assert volume_intersection(inserts['nose'],inserts['socket'])<EPS
    assert volume_intersection(inserts['board'],inserts['socket'])<EPS
    for kind in ('STD','GND','DET'):
        plug=front(kind)
        assert all(s.isValid() for s in plug.values())
        # The helix is a deflection illustration. Load transfers through
        # closed end turns; electrical continuity does not rely on it.
        assert (WIPER_D-COIL_MEAN-COIL_WIRE)/2>.06
        assert plug['spring'].distance(plug['sleeve'])<EPS
        assert volume_intersection(plug['spring'],plug['sleeve'])<EPS
        assert plug['spring'].distance(plug['piston'])<EPS
        assert volume_intersection(plug['spring'],plug['piston'])<EPS
    tested=0
    # Transform the complete keyed pair into its nominal mated position. The
    # hard stops must meet, and neither cassette may penetrate its neighbour.
    tx=installed('N')['cassette_spring']
    rx=shift(installed('S')['cassette_target'],y=-G['pitch'])
    assert tx.distance(rx)<EPS and volume_intersection(tx,rx)<EPS
    for side in 'NS':
        kind=E[side]['side']
        cassette=installed(side)['cassette_'+kind]
        # Back-transform the actual housing to local u,v,z.
        shell=(cassette.translate((-MID,0,0)) if side=='N'
               else cassette.translate((-MID,-S,0)).mirror('XZ'))
        for n,u,z in interface_points(side):
            if u not in (-13,-11,-1,13):continue
            row=(n-1)//14
            k=group(n) if side=='N' else 'target'
            metal=joined(shift(obj,u) for _,obj in stack(row,k,n==1))
            pot=shift(bond(kind),u,0,z)
            for a,b in [(body,metal),(shell,metal),(pot,metal),(shell,pot)]:
                vol=volume_intersection(a,b)
                if vol>EPS:raise ValueError(('positive common volume',side,n,vol))
                tested+=1
            if side=='N':
                assert volume_intersection(shift(metal,MID),rx)<EPS
            else:
                other=shift(metal.mirror('XZ'),MID,-SEAM)
                assert volume_intersection(other,tx)<EPS
            tested+=1
    return tested


def assembly(path):
    """Keep repeated instances in a STEP assembly rather than tessellating each pin."""
    model=cq.Assembly(name='G1_E28_N_S')
    colors={key:cq.Color(*rgb) for key,rgb in PART_COLORS.items()}
    expected=0
    seen={}
    def place(name,material,obj,pos=(0,0,0),flip=False):
        nonlocal expected
        if flip:
            if obj not in seen:seen[obj]=obj.mirror('XZ')
            obj=seen[obj]
        model.add(obj,loc=cq.Location(cq.Vector(*pos)),name=name,color=colors[material])
        expected+=len(obj.Solids())
    for side in 'NS':
        spring=side=='N'
        side_y=0 if spring else SEAM
        label=side+'_'
        for part,geom in installed(side).items():
            place(label+part,part.split('_')[0],geom,(0,0 if spring else G['pitch'],0),True)
        for part,geom in insulators().items():
            place(label+part,part,geom,(MID,side_y,0),spring)
        for n,u,z in interface_points(side):
            row=(n-1)//14
            net=electrical_names(side)[n-1]
            item=f'{side}_{n:02d}_{net}_'
            kind=group(n) if spring else 'target'
            local={**front(kind),'bond':bond(E[side]['side']),'button':rear_button()}
            for part,geom in local.items():
                place(item+part,part,geom,(MID+u,side_y,z),spring)
            place(item+'conductor','conductor',conductor(row),(MID+u,side_y,0),spring)
            for part,geom in zip(('pth','solder'),via(n==1)[1:]):
                place(item+part,part,geom,(MID+u,side_y+(-1 if spring else 1)*ROW[row],0),spring)
    model.export(str(path),exportType='STEP',write_pcurves=False)
    readback=cq.importers.importStep(str(path)).val()
    solids=readback.Solids()
    if len(solids)!=expected or not readback.isValid():
        raise ValueError(('STEP readback',len(solids),expected,sum(not s.isValid() for s in solids)))
    return dict(file=path.name,solid_count=len(solids),bytes=path.stat().st_size,valid_readback=True)


def rounded(item):
    if isinstance(item,dict):return {k:rounded(v) for k,v in item.items()}
    if isinstance(item,(tuple,list)):return [rounded(x) for x in item]
    if isinstance(item,float):return round(item,6)
    return item


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out',type=Path,default=HERE/'output/e28')
    out=parser.parse_args().out
    out.mkdir(parents=True,exist_ok=True)
    rows=verify_paths()
    print('Matched all E28 pads and checked continuous contact chains',flush=True)
    orientations=matrix()
    assert {(a,b,k) for a,b,k,result in orientations if result=='match'}=={
        ('N','S',0),('S','N',0),('E','W',0),('W','E',0)}
    outward={'N':'north','E':'north','S':'south','W':'south'}
    assert all(outward[a]!=outward[b] for a,b,k,result in orientations if result=='match')
    report=dict(
        revision=D['revision']+' / E28-01',units='mm, N, MPa',
        status='CUSTOM CONCEPT / OFF-POWER ONLY / NOT RELEASED',
        axes='CSV: top view global XY, +Y to operator. STEP: X,-Y,Z; N original, S neighbor translated by one pitch toward rear.',
        section='u global tangential increment; v inward from each shell; z above table',
        source='mechanical/interface.json + hardware/output/base/base.kicad_pcb',
        checked_board_pads=len(rows),checked_unordered_pin_pairs_per_face=28*27//2,
        valid_mates=['N-S','E-W'],orientation_columns=['side','neighbor_side','clockwise_deg','result'],
        orientation=orientations,proposed_outward_magnetic_pole_for_both_discs=outward,
        minimum_nominal_clearance_lower_bound_mm=min(r['nearest_other_pin_lower_bound_mm'] for r in rows),
        link_measurement='Exact BRep distances for each distinct repeated path including ideal solder/PTH. Coils enclosed in the insulating-clearance proxy and excluded from current path.',
        boundaries=['Face stroke uses the conservative seam stack, not a claimed hard-stop displacement.',
                    'Nominal sliding bands, closed spring ends and ideal solder. Measure actual resistance, fit, forces and compression set.',
                    'No guaranteed make/break sequence. Never mate or separate powered hardware.',
                    'No validated current, temperature, magnetic attraction, creepage, cable load, lifetime or 1000BASE-T channel rating.'],
        budgets=budgets())
    report['representative_insulator_checks']=fit_checks()
    print('Nominal solid checks passed. Exporting assembly.',flush=True)
    report['step']=assembly(out/'G1-E28.step')
    with (out/'contacts.csv').open('w',encoding='utf-8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=rows[0].keys(),lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)
    report=rounded(report)
    (out/'verification.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    print(report['step'],flush=True)


if __name__=='__main__':
    main()

