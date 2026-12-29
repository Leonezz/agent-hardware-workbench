#!/usr/bin/env python3
"""G2 E32 side cartridge and board socket. Run with CadQuery 2.6.1.

    python -B hardware/tools/e32_model.py --report /tmp/e32.json
    python -B hardware/tools/e32_model.py --check --board path/to/base.kicad_pcb --assembly

The STEP is for KiCad assembly review at the nominal compressed position.
The two shells have a 2 mm seam. Axial dimensions are measured from the
outside wall, positive outwards. Shape construction uses local u along
the row, v *inward* from the wall, z above the table, all in millimetres.
Proposed tolerance allocations and contact travel are procurement targets.
No spring force, contact rating or hot-plug qualification follows from CAD.
"""
import argparse
import csv
from functools import cache
from hashlib import sha256
from itertools import product
import json
from math import hypot, radians, sqrt, tan
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
from models import HARDWARE, local, stable_step  # also registers the mechanical module path
from design import base_g2, base_g2s
import e28
import geometry as g
from geometry import box, cq, cy, joined, remove
from verify import bb, overlap, volume_intersection

LIB = HARDWARE / 'G2.pretty'
MODELS = HARDWARE / 'G2.3dshapes'
E, G, T = g.E, g.G, g.D['tolerance_budget']
Z = E['N']['center'][2]
SEAM = G['seam']
PITCH = 2.
TIP, BARREL, TARGET = .50, 1.03, 1.55
FREE = {'GND':3.40, 'STD':2.90, 'DET':2.15}
RATED_TRAVEL, SLEEVE, BUTTON_SEAT = 2.50, .68, 3.65
TARGET_PROJECTION, STOP = .45, 1.
KEY_U, KEY_Z, KEY_SPAN, KEY_ARM = 18.80, .35, 3.80, .80
RIB_OFFSET, RIB_WIDTH, RIB_HEIGHT = .99, .90, 5.90
KEY_TABS = [(0.,KEY_SPAN,KEY_ARM)]+[(k*RIB_OFFSET,RIB_WIDTH,RIB_HEIGHT) for k in (-1,1)]
KEY_PLAY, KEY_TAPER, KEY_LENGTH, POCKET = .12, .18, 4.35, 3.55
RAIL_U, RAIL_Z, RAIL_H, RAIL_LENGTH, RAIL_DEPTH = 15.90, 3.20, .90, 4.10, 3.28
RAIL_PLAY, RAIL_TAPER = .22, .12
FIELD_U, FIELD_Z = 16.35, 2.08
RIGID, BUTTON_FREE, BUTTON_D = base_g2.SOCKET_FRONT, 1.28, .80
# Allocation after guided entry. The keys do not force a hand-held assembly
# to respect these angles. Off-axis insertion must be tested in fixtures.
ANGLE, ROLL_DEG = .20, .03
AXIAL = tan(radians(ANGLE))
ROLL = tan(radians(ROLL_DEG))
EPS = 1e-5
COLORS = {
    'carrier':(.12,.19,.22), 'socket':(.14,.17,.20), 'gasket':(.18,.20,.21),
    'magnet':(.57,.63,.67), 'barrel':(.76,.53,.22), 'contact':(.97,.72,.25),
    'button':(.58,.48,.29), 'lead':(.78,.44,.22),
}


def check(condition,*why):
    if not condition:
        raise ValueError(why)


def contacts(face):
    for pin,signal in enumerate(base_g2.edge(face),1):
        row,col = divmod(pin-1,16)
        kind = 'GND' if signal=='GND' else 'DET' if signal.startswith('DET') else 'STD'
        yield pin,signal,(col-7.5)*PITCH,E['rows_z'][row],row,kind


def keys(face):
    # Height code is antisymmetric. Translation cannot correct the wrong
    # N/W or E/S rotation. The H profile rejects the G1 round pilot. Its
    # vertical ribs also intercept two opposing spring faces one row apart.
    sign = 1 if face in 'NS' else -1
    return [(k*KEY_U, Z-k*sign*KEY_Z) for k in (-1,1)]


def blade(x,z,front,back,play=0.,lead=0.):
    a,b = RIB_OFFSET-RIB_WIDTH/2-play,RIB_OFFSET+RIB_WIDTH/2+play
    c,d,h = KEY_SPAN/2+play,KEY_ARM/2+play,RIB_HEIGHT/2+play
    wire = [(-c,-d),(-b,-d),(-b,-h),(-a,-h),(-a,-d),(a,-d),(a,-h),(b,-h),(b,-d),(c,-d),
            (c,d),(b,d),(b,h),(a,h),(a,d),(-a,d),(-a,h),(-b,h),(-b,d),(-c,d)]
    body = cq.Workplane('XZ',origin=(x,back,z)).polyline(wire).close().extrude(back-front)
    if lead:
        body = body.faces('<Y').edges().chamfer(lead)
    return body.val()


def rail(z,front,back,width,height,lead=0.):
    obj = box(0,(back+front)/2,z-height/2,width,back-front,height)
    if lead:
        obj = cq.Workplane(obj=obj).faces('<Y').edges().chamfer(lead).val()
    return obj


@cache
def carrier(face):
    """A removable insert slides in horizontally after the PCB is seated."""
    spring = face in 'NE'
    lip = E['spring_lip_projection' if spring else 'target_lip_projection']
    pw,ph = E['pod']
    shell = box(0,(3.-lip)/2,Z-ph/2,pw,3.+lip,ph,2.,True)
    flange = box(0,(-lip-.13)/2,Z-5.6,66.4,lip-.13,11.2,2.8,True)
    add,cut = [flange],[]
    magnets = []
    for k in (-1,1):
        x = k*E['magnet_offset']
        # Both halves carry a stop. Two target faces also separate the lands.
        add.append(cy(x,-STOP,-lip+.08,Z,E['stop_d']))
        magnets.append(cy(x,.22,.22+E['magnet_thickness'],Z,E['magnet_d']))
        cut.append(cy(x,.17,3.3,Z,E['magnet_d']+.15))
        h = Z+k*RAIL_Z
        if spring:
            add.append(rail(h,-RAIL_LENGTH,-lip+.08,2*RAIL_U,RAIL_H,RAIL_TAPER))
        else:
            add.append(box(0,3.12,h-1.02,32.9,.50,2.04,.20,True))
            cut.append(rail(h,-lip-.05,RAIL_DEPTH-lip,2*(RAIL_U+RAIL_PLAY),RAIL_H+2*RAIL_PLAY))
    for x,h in keys(face):
        if spring:
            add.append(blade(x,h,-KEY_LENGTH,-lip+.08,lead=KEY_TAPER))
        else:
            height=RIB_HEIGHT+1.08
            add.append(box(x,3.24,h-height/2,4.82,.64,height,.42,True))
            cut.append(blade(x,h,-lip-.05,POCKET-lip,play=KEY_PLAY))
    shell = remove(shell.fuse(*add).clean(),cut)
    shell = shell.cut(box(0,-lip+.04,Z-FIELD_Z,2*FIELD_U,.48,2*FIELD_Z,.64,True))
    shell = remove(shell,[cy(x,-lip+.12,3.2,h,E['feedthrough_d'])
                          for _,_,x,h,_,_ in contacts(face)]).clean()
    check(shell.isValid() and len(shell.Solids())==1,face,'carrier solid')
    gasket = box(0,-.065,Z-5.5,66.20,.13,11.,2.7,True).cut(
        box(0,0,Z-4.66,64.15,.6,9.32,2.26,True))
    return {'carrier':shell, 'gasket':gasket, 'magnet':joined(magnets)}


@cache
def rear():
    # Same nominal jog geometry as the E28 coupon, now 16 columns.
    # The longer cartridge is supported on the pod. A compliant, isolated
    # contact makes up the board-to-pod stack before the 90-degree lead.
    leads,bores,buttons = [],[],[]
    dia = BUTTON_D*sqrt(BUTTON_FREE/(e28.PAD_FACE-BUTTON_SEAT))
    for _,_,x,h,row,_ in contacts('N'):
        leads.append(e28.conductor(row).translate((x,0,0)))
        bores.append(cy(x,RIGID-.10,e28.PAD_END,h,e28.PAD_HOLE))
        buttons.append(cy(x,BUTTON_SEAT,e28.PAD_FACE,h,dia))
    back = base_g2.SOCKET_BACK
    socket = box(0,(RIGID+back)/2,g.B1,base_g2.SOCKET_WIDTH,back-RIGID,base_g2.SOCKET_HEIGHT,.55)
    socket = remove(remove(socket,bores),leads).clean()
    check(socket.isValid() and len(socket.Solids())==1,'board socket solid')
    return {'socket':socket, 'button':joined(buttons), 'lead':joined(leads)}


@cache
def metal(spring,free=False):
    barrels,tips = [],[]
    for _,_,x,h,_,kind in contacts('N'):
        front = -SLEEVE if spring else -E['target_lip_projection']+.28
        barrels.append(cy(x,front,BUTTON_SEAT,h,BARREL))
        extension = (FREE[kind] if free else SEAM-TARGET_PROJECTION) if spring else TARGET_PROJECTION
        tips.append(cy(x,-extension,front,h,TIP if spring else TARGET))
    return {'barrel':joined(barrels),'contact':joined(tips)}


def pieces(face):
    return {**carrier(face),**metal(face in 'NE'),**rear()}


def pad_table(face,board):
    name='E32_'+face
    if board is None:
        text=(LIB/(name+'.kicad_mod')).read_text()
    else:
        matches=board.split('\n\t(footprint "G2:'+name+'"')
        check(len(matches)==2,name,'board footprint count')
        text=matches[1].split('\n\t)\n',1)[0]
        anchor=e28.numeric_group(text,r'\(at ([^)]+)\)')
        check(anchor==list(base_g2.PAD1[face]) and '(layer "F.Cu")' in text,name,'PCB placement',anchor)
        check('(property "Reference" "J'+str(g.SIDES.index(face)+1)+'"' in text,name,'PCB ref')
    normal=' '.join(text.split()).replace(' )',')')
    check('G2.3dshapes/'+name+'.step"' in normal and
          '(offset (xyz 0 0 0)) (scale (xyz 1 1 1)) (rotate (xyz 0 0 0))' in normal,name,'STEP registration')
    table={}
    for block in re.split(r'\(pad\s+"',text)[1:]:
        n=int(block.split('"',1)[0])
        check(n not in table and ('thru_hole rect' if n==1 else 'thru_hole circle') in block,name,n,'land')
        at=e28.numeric_group(block,r'\(at ([^)]+)\)')
        check(len(at)==2 and e28.numeric_group(block,r'\(drill ([^)]+)\)')==[e28.DRILL] and
              e28.numeric_group(block,r'\(size ([^)]+)\)')==[e28.LAND,e28.LAND],name,n,'hole')
        if board is not None:
            net=re.search(r'\(net (?:\d+ )?"([^"]+)"\)',block).group(1)
            signal=base_g2.edge(face)[n-1]
            check(net==('GND' if signal=='GND' else face+'_'+signal),name,n,'PCB net',net)
        table[n]=(at[0],-at[1])
    check(sorted(table)==list(range(1,33)),name,'land count')
    return table


def budgets():
    """Conservative intervals. Seam affects travel, common seam cancels in contact order."""
    margin={}
    def positive(name,value):
        check(value>0.,name,value)
        margin[name]=value
    t=T['tip_projection']
    dt=T['mate_gap']+2*t+16*AXIAL
    order_error=4*t+32*AXIAL
    groups={}
    for kind,projection in FREE.items():
        stroke=projection+TARGET_PROJECTION-SEAM
        # The barrel has a rating and an independent geometric stem limit.
        # At maximum compression the tip must stand clear of its sleeve.
        available=min(RATED_TRAVEL,projection-SLEEVE-2*t-.02)
        groups[kind]=dict(count=sum(k==kind for *_,k in contacts('N')),free=projection,
                          compression=[stroke-dt,stroke,stroke+dt],usable_travel=available)
        positive(kind+'_engagement',stroke-dt)
        positive(kind+'_compression_spare',available-stroke-dt)
    positive('ground_before_middle',FREE['GND']-FREE['STD']-order_error)
    positive('middle_before_detect',FREE['STD']-FREE['DET']-order_error)
    # Pack a candidate mechanism inside the barrel. Maximum stack includes
    # 13 active, two closed and one allowance turn at the largest wire gauge.
    # The STEP shows exterior metal only. Friction, buckling and attainable
    # contact force at this wire size remain supplier qualification items.
    bore,wire,mean=.82,.060,.62
    spring_space=BUTTON_SEAT+SLEEVE-2*t-.15-.18-.34  # front stop, rear seat, piston
    positive('coil_height_at_full_travel',spring_space-RATED_TRAVEL-16*(wire+.002))
    positive('coil_radial',(bore-.005-mean-.01-wire-.002)/2-.02)
    positive('barrel_wall',(BARREL-.01-bore-.005)/2)
    # Check both full-depth entry before first touch and the closed-end web.
    lip=E['target_lip_projection']
    for tag,projection,lead,depth,back in (
            ('key',KEY_LENGTH,KEY_TAPER,POCKET,3.56),('rail',RAIL_LENGTH,RAIL_TAPER,RAIL_DEPTH,3.37)):
        positive(tag+'_land_before_ground',projection+lip-lead-FREE['GND']-TARGET_PROJECTION-4*t-39*AXIAL)
        positive(tag+'_bottom_clearance',depth-.04-(projection+lip-SEAM+T['mate_gap']+2*t+23*AXIAL))
        positive(tag+'_back_web',back+lip-depth-.04-2*t)
    # The keys and adjacent rails are defined in the same mould datum.
    # Independent profile error per side ±0.015 and centre tolerance ±0.025.
    key_error=2*(.015+.025)
    positive('key_running_clearance',KEY_PLAY-key_error-POCKET*AXIAL-(KEY_U+KEY_SPAN/2)*ROLL)
    positive('key_internal_web',2*(RIB_OFFSET-KEY_PLAY)-RIB_WIDTH-key_error)
    positive('key_outer_web',E['pod'][1]/2-KEY_Z-RIB_HEIGHT/2-KEY_PLAY-key_error)
    positive('rail_running_clearance',RAIL_PLAY-key_error-RAIL_DEPTH*AXIAL-RAIL_U*ROLL)
    # The midpoint of the two guide axes limits translation. Propagate roll
    # to the outer pin, and tilt from the target lip to the metal datum.
    sweep=16*ROLL+sqrt(2)*(abs(lip-TARGET_PROJECTION)+2*t)*AXIAL
    radial=sqrt(2)*(KEY_PLAY+key_error)+2*T['contact_true_position']+sweep
    positive('full_tip_capture',(TARGET-.02-TIP-.01)/2-radial)
    positive('wrong_target_clearance',PITCH-(TARGET+.02+TIP+.01)/2-radial)
    positive('central_square_no_wrong_contact',PITCH-.7-(TARGET+.02+TIP+.01)/2-2*T['contact_true_position']-sweep)
    positive('target_to_target_web',PITCH-TARGET-.02-2*T['contact_true_position'])
    positive('field_to_key_web',KEY_U-KEY_SPAN/2-KEY_PLAY-FIELD_U-key_error)
    positive('field_to_rail_web',RAIL_Z-RAIL_H/2-RAIL_PLAY-FIELD_Z-key_error)
    positive('key_to_rail_web',KEY_U-KEY_SPAN/2-KEY_PLAY-RAIL_U-RAIL_PLAY-key_error)
    positive('pilot_to_magnet_web',E['magnet_offset']-(E['magnet_d']+.15)/2-KEY_U-2.41-key_error)
    positive('contact_bond_radial',(E['feedthrough_d']-.02-BARREL-.01)/2-.02)
    # The flange stays outside the wall. The removable insert alone crosses
    # the aperture. Both profiles have matched round-corner centre lines.
    positive('window_radial',min((a-b)/2 for a,b in zip(E['cutout'],E['pod']))-.05-.04-.05)
    positive('retainer_land',min((66.20-64.15)/2,(11.-9.32)/2)-.10)
    positive('socket_to_upper',g.U0-g.B1-8.9-T['board_thickness']-2*T['standoff_z']-.10)
    positive('tail_to_floor',e28.TAIL-g.FLOOR-T['standoff_z']-T['board_thickness'])
    positive('tail_in_finished_hole',(e28.DRILL-.02)/2-(e28.PIN+.01)/sqrt(2)-.04)
    positive('lead_crossing',e28.conductor(0).distance(e28.conductor(1))-.11)
    positive('adjacent_leads',PITCH-2*e28.SHIFT-e28.PIN-.11)
    dv=T['pcb_position']+.03+.05
    installed=e28.PAD_FACE-BUTTON_SEAT
    squeeze=BUTTON_FREE-installed
    positive('button_squeeze',squeeze-dv-.03)
    positive('rigid_face',RIGID-BUTTON_SEAT-dv)
    positive('lower_socket_before_pod',e28.PAD_FACE-BUTTON_FREE-g.H['wall']-T['body_xy']-T['pcb_position']-.06)
    diameter=(BUTTON_D+.02)*sqrt((BUTTON_FREE+.03)/(installed-dv))
    positive('button_to_bore',(e28.PAD_HOLE-.02-diameter)/2-.04)
    offset=hypot(T['pcb_position']+T['pcb_xy'],T['standoff_z']+T['board_thickness'])+T['contact_true_position']+.08
    positive('button_to_next_barrel',PITCH-offset-(diameter+BARREL+.01)/2)
    overlap=e28.lens((BUTTON_D-.02)/2,(BARREL-.01)/2,offset)
    check(overlap>0,'no contact patch on rear button')
    return dict(groups=groups,positive_margins_mm=margin,maximum_in_plane_error_mm=radial,
                candidate_spring=dict(minimum_installed_space=spring_space,wire=wire,mean_diameter=mean,
                                      active_turns=13,closed_turns=2,solid_height_allowance_turns=1,bore=bore),
                button=dict(free_height=BUTTON_FREE,installed_height=installed,
                            worst_squeeze_fraction=(squeeze+dv+.03)/(BUTTON_FREE-.03),
                            nominal_diameter=BUTTON_D,maximum_diameter_proxy=diameter,
                            minimum_geometric_contact_area_mm2=overlap),
                assumed_limits=dict(seam=SEAM,seam_error=T['mate_gap'],projection_error=t,
                    yaw_and_pitch_deg=ANGLE,roll_deg=ROLL_DEG,
                    profile_error_per_part=.015,key_centre_error_per_part=.025,
                    true_position_per_contact=T['contact_true_position'],internal_travel_min=RATED_TRAVEL,
                    key_shape='H',key_centres_u=[-KEY_U,KEY_U],key_height_code=KEY_Z,
                    key_rib_width=RIB_WIDTH,key_rib_height=RIB_HEIGHT,key_rib_pitch=2*RIB_OFFSET,
                    key_bar_span=KEY_SPAN,key_bar_height=KEY_ARM,key_side_clearance=KEY_PLAY,
                    key_projection=KEY_LENGTH,pocket_depth=POCKET,rail_projection=RAIL_LENGTH,
                    rail_depth=RAIL_DEPTH,target_projection=TARGET_PROJECTION,stop_each=STOP,
                    seam_set_by_stops=2*STOP,body=G['body'],pitch=G['pitch']))


def kicad_shape(shape,face):
    return local(g.edge_at(shape,face),base_g2.PAD1[face],g.B1)


def verify_lands(face,board):
    pads=pad_table(face,None)
    if board is not None:
        check(pads==pad_table(face,board),face,'PCB/library land mismatch')
    mate=g.SIDES[(g.SIDES.index(face)+2)%4]
    point_shift={'N':(0,-1),'E':(1,0),'S':(0,1),'W':(-1,0)}[face]
    delta=cq.Vector(*(d*G['pitch'] for d in point_shift),0)
    swaps={'DET_S':'DET_RET','DET2_S':'DET2_RET','TXP':'RXP','TXN':'RXN'}
    swaps.update({v:k for k,v in swaps.items()})
    tails={}
    for n,signal,u,z,row,kind in contacts(face):
        check(base_g2.edge(mate)[n-1]==swaps.get(signal,signal),face,n,'wrong mate signal')
        def centre(side):
            v=TARGET_PROJECTION-SEAM if side in 'NE' else -TARGET_PROJECTION
            return g.edge_at(cq.Vertex.makeVertex(u,v,z),side).Center()
        check((centre(face)-centre(mate)-delta).Length<EPS,face,n,'wrong mate coordinate')
        point=kicad_shape(cq.Vertex.makeVertex(u,e28.ROW[row],e28.TAIL),face).Center()
        x,y=pads[n]
        check(hypot(point.x-x,point.y-y)<EPS and abs(point.z+2.5)<EPS,face,n,'tail registration')
        p,q=base_g2.PAD1[face]
        check((p+x,q-y)==base_g2.pad_xy(face,n),face,n,'schematic lead')
        tails[n]=(x,y)
    return tails


def step(face,folder,write,board):
    """Test the model after STEP import, including each physical solder tail."""
    tails=verify_lands(face,board)
    name='E32_'+face
    path=folder/(name+'.step')
    assembly=cq.Assembly(name='G2_'+name)
    expected=0
    expected_volume=0.
    for material,shape in pieces(face).items():
        check(shape.isValid(),face,material,'source shape')
        part=kicad_shape(shape,face)
        if material=='carrier':
            shell=part
        expected+=len(part.Solids())
        expected_volume+=part.Volume()
        assembly.add(part,name=name+'_'+material,color=cq.Color(*COLORS[material]))
    if write:
        folder.mkdir(parents=True,exist_ok=True)
        assembly.export(str(path),exportType='STEP',write_pcurves=False)
        path.write_text(stable_step(path.read_text()))
    imported=cq.importers.importStep(str(path)).val()
    solids=imported.Solids()
    check(imported.isValid() and len(solids)==expected,face,'invalid STEP',len(solids),expected)
    check(abs(imported.Volume()-expected_volume)<1e-3,face,'STEP volume')
    # Moving the two keys symmetrically preserves volume and centroid. The
    # products of inertia also distinguish a stale or mirrored height code.
    mould,=[s for s in solids if max(s.BoundingBox().xlen,s.BoundingBox().ylen)>66.3]
    def inertia(part):
        return [v for row in cq.Shape.matrixOfInertia(part) for v in row]
    check((mould.Center()-shell.Center()).Length<EPS and
          max(abs(a-b) for a,b in zip(inertia(mould),inertia(shell)))<.001,face,'STEP carrier geometry')
    ends={}
    for solid in solids:
        if abs(solid.BoundingBox().zmin+2.5)>EPS:
            continue
        foot,=[f for f in solid.Faces() if abs(f.BoundingBox().zmax+2.5)<EPS]
        p=foot.Center()
        check(abs(foot.Area()-e28.PIN**2)<EPS,face,'tail section')
        pin,=[n for n,(x,y) in tails.items() if hypot(p.x-x,p.y-y)<EPS]
        check(pin not in ends,face,pin,'duplicate tail')
        ends[pin]=[p.x,p.y,p.z]
    check(sorted(ends)==list(range(1,33)),face,'missing solder tails')
    b=imported.BoundingBox()
    print(name,'STEP readback:',expected,'solids,',len(ends),'tails',flush=True)
    return dict(file=path.name,bytes=path.stat().st_size,valid=True,solids=expected,
                local_bounds=[b.xmin,b.xmax,b.ymin,b.ymax,b.zmin,b.zmax],
                checked_tails=len(ends),tail_1=ends[1],tail_32=ends[32])


def installed_checks():
    """Use the original tray aperture and board datums, without G1 connector solids."""
    checked=[]
    def clear(label,a,b,meet=False):
        volume=volume_intersection(a,b)
        check(volume<EPS,label,'intersection',volume)
        if meet:
            check(a.distance(b)<EPS,label,'gap')
        checked.append(label)

    for side in g.SIDES:
        insert=carrier(side)
        panel=g.edge_at(joined(insert.values()),side)
        clear(side+'_tray',panel,g.tray())
        clear(side+'_magnet',insert['carrier'],insert['magnet'])
        clear(side+'_gasket',insert['carrier'],insert['gasket'],True)
        clear(side+'_barrels',insert['carrier'],metal(side in 'NE')['barrel'])
        clear(side+'_contacts',insert['carrier'],metal(side in 'NE')['contact'])
    # Both axes have the same socket and stamped conductors. Check at full
    # column count, including the two corner positions on each row.
    socket=rear()
    clear('socket_leads',socket['socket'],socket['lead'],True)
    clear('socket_buttons',socket['socket'],socket['button'])
    for spring,target in ('NS','EW'):
        left=carrier(spring)['carrier']
        right=carrier(target)['carrier'].mirror('XZ').translate((0,-SEAM,0))
        clear(spring+target+'_guides_and_stops',left,right,True)
        clear(spring+target+'_socket',carrier(target)['carrier'],socket['socket'])
        clear(spring+target+'_tips_to_target_body',metal(True)['contact'],right)
    # The terminal shaft and button planes coincide independently for every
    # column. The press contact at the back is not a soldered joint.
    for row,z in enumerate(E['rows_z']):
        lead=e28.conductor(row)
        button=cy(0,BUTTON_SEAT,e28.PAD_FACE,z,BUTTON_D)
        barrel=cy(0,-SLEEVE,BUTTON_SEAT,z,BARREL)
        tip=cy(0,TARGET_PROJECTION-SEAM,-SLEEVE,z,TIP)
        target=cy(0,-SEAM+.22,-SEAM+TARGET_PROJECTION,z,TARGET)
        for index,(a,b) in enumerate(((lead,button),(button,barrel),(barrel,tip),(tip,target))):
            clear(f'row{row}_interface{index}',a,b,True)
    return checked


def assembly_checks(board, *, shared=False):
    """Compare the G2 body envelopes with real E32 solids and both upper variants.

    Only the slot assembled for the specific variant is included. No E28
    socket, mounting pin or pod is imported into this test.
    """
    from layout import Component, rows, source
    placement=board.with_name('placement.csv')
    fields=('x_mm','y_mm','z_mm','width_mm','depth_mm','height_mm','rot_deg',
            'anchor_x_mm','anchor_y_mm')
    with placement.open(newline='') as stream:
        components=[Component('base',r['ref'],r['value'],r['footprint'],r['side'],
                              *(float(r[k]) for k in fields))
                    for r in csv.DictReader(stream) if int(r['fitted'])]
    pods={part.identifier[-1]:part for part in components if part.identifier.startswith('E32_')}
    expected = (base_g2s if shared else base_g2).circuit().parts
    check(len(components)==len(expected) and set(pods)==set(g.SIDES) and
          {p.ref:(p.value,p.fp) for p in components}=={r:(p.value,p.fp) for r,p in expected.items()},
          'placement population')
    other=[(p,p.limits) for p in components if not p.cad and not p.identifier.startswith('E32_')]
    trials=0
    for i,(p,limits) in enumerate(other):
        for q,second in other[:i]:
            check(not overlap(limits,second),'G2 component overlap',p.tag,q.tag)
        trials+=i
    shell=[]
    for side,part in pods.items():
        for name,shape in pieces(side).items():
            solid=g.edge_at(shape,side)
            bounds=bb(solid)
            if name=='socket':
                check(all(abs(a-b)<.001 for u,v in zip(bounds,part.limits) for a,b in zip(u,v)),
                      'STEP socket and placement envelope',side,bounds,part.limits)
            shell.append((side+'_'+name,solid,bounds))
    def filehash(p):
        return sha256(p.read_bytes()).hexdigest()
    result=dict(scope='Nominal component envelopes, E32 solids, pillar and driver access, '
                      'slot bodies and upper PCB. No tolerances, thermal pad, solder or dynamic insertion.',
                pcb_sha256=filehash(board),placement_sha256=filehash(placement),
                fitted_package_boxes=len(other),base_pairs=trials,variants={})
    margins={}
    def distance(name,value,part):
        check(value>=-EPS,'clearance',name,part.tag,value)
        if name not in margins or value<margins[name][0]:
            margins[name]=(value,part.tag)
    for p,((x,X),(y,Y),(z,Z)) in other:
        distance('wall',min(x,y,g.S-X,g.S-Y)-g.H['wall'],p)
        r=g.G['outer_corner_r']
        distance('corner',r-g.H['wall']-hypot(max(0,r-x,X-g.S+r),max(0,r-y,Y-g.S+r)),p)
        if p.side=='B':
            distance('floor',z-g.FLOOR,p)
        else:
            distance('upper_laminate',g.U0-Z,p)
        for a,b in g.MOUNTS:
            radial=hypot(max(0,x-a,a-X),max(0,y-b,b-Y))
            distance('mounting_post',radial-max(g.H['post_d'],g.H['spacer_d'])/2,p)
            if p.side=='F':
                distance('driver_access',radial-4.,p)
    result['minimum_mm_and_reference']=margins
    for variant in ('CORE','IO'):
        upper=[(p,p.limits) for p in rows(variant.lower(),variant) if not p.cad]
        check(bool(upper),'missing upper components',variant)
        for p,limits in other:
            for q,second in upper:
                check(not overlap(limits,second),'board-to-board overlap',p.tag,q.tag)
        objects=shell+[(p.tag,p.geom,bb(p.geom)) for p in g.slot(variant)]
        narrow=0
        for part,bounds in other+upper:
            body=None
            for name,solid,limits in objects:
                if not overlap(bounds,limits):
                    continue
                if body is None:
                    body=box(*part.coords(),*part.size,part.h)
                narrow+=1
                check(volume_intersection(body,solid)<EPS,'G2 mechanical collision',variant,part.tag,name)
        result['variants'][variant]=dict(placement_sha256=filehash(source(variant)),
             slot='JR28' if variant=='CORE' else 'F24',upper_pairs=len(other)*len(upper),
             package_to_solid_pairs=len(objects)*(len(other)+len(upper)),boolean_tests=narrow)
    return result


# Mis-mate screen. At an axial plane behind the chamfer, find at least one
# point inside the leading plastic that cannot enter the opposing openings.
# Test cell centres at 0.20 mm pitch. Inflate the holes / shrink the opposing
# pilot by the half cell AND manufacturing allowance. This checks straight
# approaches in a specified offset range, not a swept-volume test of abuse.
CELL = .10
# Per-axis bound at the leading plastic, in addition to mould tolerances.
FACE_ERROR = .08 + 30*ROLL + 5*AXIAL


@cache
def probes(family,face,sign):
    """Guaranteed interior witness points in the leading insulator."""
    points=[]
    if family=='E32':
        for u,z in keys(face):
            for du,a,b in KEY_TABS:
                # Sample the entire perimeter, not just the vertices. At
                # a one-column error the old round pilot can hit mid-arm.
                for i,j in product(range(-5,6),repeat=2):
                    if abs(i)==5 or abs(j)==5 or i==j==0:
                        points.append((sign*u+du+i*(a/2-.05)/5,z-Z+j*(b/2-.05)/5,KEY_LENGTH-KEY_TAPER))
        for k in (-1,1):
            for x in (-15.,-10.,0.,10.,15.):
                points.append((x,k*RAIL_Z,RAIL_LENGTH-RAIL_TAPER))
    else:
        # At 0.20 mm behind the G1 nose the residual radial taper is 0.06 mm.
        for u,z,d in g.guide_positions(face):
            for i,j in product(range(-10,11),repeat=2):
                if i*i+j*j<=100:
                    points.append((sign*u+i*(d/2-.11)/10,z-Z+j*(d/2-.11)/10,
                                   E['guide_projection']-.20))
    return points


def hits(family,face,sign,x,h,q):
    """Return the obstructing projection, or None if this witness is inconclusive."""
    x*=sign
    if face in 'NE':
        # Two projecting guards must meet *before* opposing exposed tips.
        if family=='E28':
            for u,z,d in g.guide_positions(face):
                if hypot(abs(x-u)+q,abs(h+Z-z)+q)<d/2:
                    return E['guide_projection']-.26
        else:
            for u,z in keys(face):
                b=abs(h+Z-z)+q
                if any(abs(x-u-t)+q<w/2 and b<height/2 for t,w,height in KEY_TABS):
                    return KEY_LENGTH-KEY_TAPER
            if abs(x)+q<RAIL_U and abs(abs(h)-RAIL_Z)+q<RAIL_H/2:
                return RAIL_LENGTH-RAIL_TAPER
        return None
    # The solid flats exclude recesses, blind sockets and the rounded ends.
    if abs(x)+q>29. or abs(h)+q>4.2:
        return None
    if family=='E32':
        if abs(x)<FIELD_U+q and abs(h)<FIELD_Z+q:
            return None
        if abs(x)<RAIL_U+RAIL_PLAY+q and abs(abs(h)-RAIL_Z)<RAIL_H/2+RAIL_PLAY+q:
            return None
        for u,z in keys(face):
            b=abs(h+Z-z)
            if any(abs(x-u-t)<w/2+KEY_PLAY+q and b<height/2+KEY_PLAY+q for t,w,height in KEY_TABS):
                return None
    else:
        if abs(x)<15.4+q and abs(h)<2.03+q:
            return None
        for u,z,d in g.guide_positions(face):
            if hypot(x-u,h+Z-z)<d/2+E['guide_radial_play']+sqrt(2)*q:
                return None
    return E['target_lip_projection']


def blocking_margin(a,b,du,dz,half=CELL):
    """Worst lead over the two longest metal projections for this offset cell."""
    def longest(family,side,_):
        if side in 'NE':
            return max(FREE.values()) if family=='E32' else E['spring_free_projection']+E['mate']['ground_extra']
        return TARGET_PROJECTION if family=='E32' else E['target_projection']

    q=half+FACE_ERROR
    if a[1] in 'SW':
        if b[1] in 'NE':
            return blocking_margin(b,a,-du,-dz,half)
        # An E32 stop centre lands on the other flat or on its taller stop.
        x=E['magnet_offset']
        check(x-abs(du)-q>KEY_U+KEY_SPAN/2+KEY_PLAY and
              x+abs(du)+q<29. and abs(dz)+q<4.2,'stop footprint')
        start=STOP+E['target_lip_projection']
    else:
        start=0.
        for x,z,depth in probes(*a):
            block=hits(*b,x-du,z-dz,q)
            if block is not None:
                start=depth+block
                break
    # Tangent to an outer guide or stop from any tip plus the z component.
    return start-longest(*a)-longest(*b)-4*T['tip_projection']-46*AXIAL


def orientation_checks():
    matrix=[]
    for fa,fb in (('E32','E32'),('E32','E28'),('E28','E32')):
        for index,left in enumerate(g.SIDES):
            for k in range(4):
                right=g.SIDES[(index+2-k)%4]
                dx,dy=(1,0) if right in 'NS' else (0,1)
                for _ in range(k):
                    dx,dy=-dy,dx
                sign=dx if left in 'NS' else dy
                a,b=(fa,left,1),(fb,right,sign)
                match=fa==fb and k==0
                cells=[(x*.2,z*.2) for x,z in product(range(-12,13),repeat=2)
                       if not match or max(abs(x),abs(z))>=4]
                if match:
                    check(sign==1 and keys(left)==keys(right),'valid mate registration',a,b)
                margins=[]
                for u,v in cells:
                    lead=blocking_margin(a,b,u,v)
                    if lead>0:
                        margins.append((lead,u,v))
                    else:
                        # Refine a cell only if a single common witness cannot
                        # cover it. Keep the full manufacturing error per child.
                        for i,j in product((-.05,.05),repeat=2):
                            margins.append((blocking_margin(a,b,u+i,v+j,.05),u+i,v+j))
                minimum,du,dz=min(margins)
                check(minimum>0,'insufficient wrong-mate lead',a,b,du,dz,minimum)
                matrix.append(dict(left=fa+'_'+left,right=fb+'_'+right,rotation=k*90,
                                   centred='mate' if match else 'blocked',
                                   off_axis_cells=len(margins),minimum_block_lead=minimum))
    check(sum(r['centred']=='mate' for r in matrix)==4,'wrong number of valid orientations')
    return matrix


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--out',type=Path,default=MODELS)
    ap.add_argument('--check',action='store_true',help='verify existing STEP files without replacing them')
    ap.add_argument('--board',type=Path,help='also verify the 128 terminals on a placed G2 KiCad board')
    ap.add_argument('--assembly',action='store_true',help='check G2 board placement, E32 solids and both upper assemblies')
    ap.add_argument('--g2s',action='store_true',help='expect the G2S population in the assembly check')
    ap.add_argument('--report',type=Path,help='optional machine-readable results')
    args=ap.parse_args()
    if args.assembly and not args.board:
        ap.error('--assembly needs --board and its neighboring placement.csv')
    board=args.board.read_text() if args.board else None
    check(len(base_g2.E32)==32 and G['pitch']==G['body']+SEAM==108. and SEAM==2.,'design datums')
    check({p for p,_,_,_,_,k in contacts('N') if k=='GND'}=={5,8,11,14,18,21},'ground class')
    check({p for p,_,_,_,_,k in contacts('N') if k=='DET'}=={1,16,17,32},'detector class')
    report=dict(revision='G2S / E32' if args.g2s else 'G2 / E32',units='mm unless otherwise noted',status='PROPOSED ENVELOPES / NO LIVE INSERTION APPROVAL',
                nominal='N/E spring, S/W target. Keep modules upright. Insert the soldered socket before seating the side pod.',
                land_source='hardware/G2.pretty',board_checked=bool(board),
                orientation_domain='Straight approach, +/-2.5 tangential and vertical. Intended pairs exclude the central +/-0.7 square, checked separately for contact with a different terminal.',
                tolerance=budgets(),orientations=orientation_checks(),steps={},
                exclusions=['No test of gross sliding, arbitrary tilt, shock, wear, contaminated or broken guides.',
                            'Qualify guiding angle, pull force and retention, current, temperature, wipe and contact bounce on parts.',
                            'Confirm rear elastomer strain, spring force, buckling, friction and tooling radii with the supplier.',
                            'No claim of validated conductor impedance, dielectric withstand or safe hot plugging.'])
    print('Travel, projection order and 48 orientation cases passed',flush=True)
    report['brep_checks']=installed_checks()
    for face in g.SIDES:
        report['steps'][face]=step(face,args.out,not args.check,board)
    if args.assembly:
        report['assembly']=assembly_checks(args.board, shared=args.g2s)
    if args.report:
        args.report.write_text(json.dumps(e28.rounded(report),indent=2,ensure_ascii=False)+'\n')
    print('Checked 128 solder tails and',len(report['brep_checks']),'nominal solid interfaces',flush=True)


if __name__=='__main__':
    main()
