"""Generate the G2 common board with KiCad 10 Python.

Default: regenerate with copper from the checked-in board, abort on any
geometric/pin mismatch. --routed imports a separately routed G2 candidate
through the same checks. --fresh requires a new destination. G1 is read-only.
"""
import argparse
import csv
import json
import shutil
import tempfile
from pathlib import Path

import build
import footprints
import schematic
from design import base_g2, power_g2
from design.interface import SIDES

HW=build.HW
LIB=HW/'G2.pretty'
DEST=HW/'output'/'g2'
CORNERS={'N':(-5,-2.15,35,6),'S':(-5,-6,35,2.15),'E':(-6,-5,2.15,35),'W':(-2.15,-5,6,35)}

def make_library():
    LIB.mkdir(exist_ok=True)
    for s in SIDES:
        x0,y0=base_g2.PAD1[s]
        pads=[]
        for p in range(1,33):
            x,y=base_g2.pad_xy(s,p)
            pads.append(footprints.pth(p,x-x0,y-y0,.8,1.35))
        pads.extend([footprints.rect(*CORNERS[s],'F.CrtYd'),
                     footprints.rect(*base_g2.socket_bounds(s),'F.Fab',.1)])
        pads.append('(model "${KIPRJMOD}/../../G2.3dshapes/E32_'+s+'.step" (offset (xyz 0 0 0)) (scale (xyz 1 1 1)) (rotate (xyz 0 0 0)))')
        footprints.custom(LIB,'E32_'+s,pads,description='G2 E32 '+s+' keyed pod. PTH 2 x 16. Review envelope only. Never mate with E28.')

def limits():
    # Preserve the thermal via arrays only underneath the two unchanged
    # converters. The G1 quad high-side switch is absent in G2.
    data=json.loads((HW/'design'/'base_routes.json').read_text())
    return {ref:data['thermal'][ref] for ref in ('U302.17','U303.9')}

def planes(board,k,plane):
    # In1 and In8 are full GND references. In4 carries the incoming supply,
    # In5 a separate peripheral 20 V export ring and the interior SYS5 tree.
    plane(board,'BUS20',k.In4_Cu,clearance=250000)
    plane(board,'EF_RTN',k.In4_Cu,(47.6,75.2,55.4,82.1),5,300000)
    plane(board,'GND',k.In4_Cu,(47.8,34.4,62.2,45.2),5)
    plane(board,'EXPORT20',k.In5_Cu,clearance=250000)
    # Widen the north feed beyond the E32 antipad cluster. The 6.2 mm
    # north-running tongue below U307 feeds VIN from SYS5, between the
    # two banks of always-on bypass vias. Verify actual fills, not outlines.
    plane(board,'SYS5',k.In5_Cu,priority=1,clearance=240000,polygon=[
        (26,12),(67,12),(67,9.75),(82,9.75),(82,12),(86,12),(86,39),
        (82.3,39),(82.3,54),(78,54),(78,91),(23,91),(23,76),
        (19,76),(19,30),(26,30)])
    for rail,layer,poly in [
        ('AON3V3',k.In4_Cu,[(15,25),(25,25),(25,13),(81,13),(81,26),(60,26),(60,32),(39,32),(39,56),(15,56)]),
        ('SW3V3',k.In4_Cu,[(39.6,33),(61,33),(61,26.6),(82.4,26.6),(82.4,42.7),(68.6,42.7),(68.6,64.1),(39.6,64.1)]),
        ('SW1V1',k.In5_Cu,[(41.8,36.5),(64.6,36.5),(64.6,62.9),(41.8,62.9)]),
        ('AON3V3',k.In5_Cu,[(56.8,19.4),(86.5,19.4),(86.5,33.3),(90,33.3),(90,51.6),
                           (81.95,51.6),(81.95,29.2),(75.75,29.2),(75.75,51.6),(65.2,51.6),(65.2,35.9),(56.8,35.9)]),
    ]:
        plane(board,rail,layer,priority=3,clearance=160000,polygon=poly)

def contact_table(folder):
    def rows():
        for pin in range(1,33):
            name=base_g2.E32[pin-1]
            order='first' if name=='GND' else 'last' if name.startswith('DET') else 'middle'
            yield (pin,1+(pin-1)//16,1+(pin-1)%16,order,*[base_g2.edge(side)[pin-1] for side in SIDES])
    build.writecsv(folder/'e32.csv','pin row column contact_order N E S W',rows())

def project(c,folder,pages):
    build.project(c,folder,10,pages)
    p=folder/'base.kicad_pro'
    data=json.loads(p.read_text())
    patterns=data['net_settings']['netclass_patterns']
    nets={net for a in c.parts.values() for _,net in a.pins.values() if net}
    patterns[:]=[r for r in patterns if r['pattern'] in nets or '*' in r['pattern']]
    patterns.extend([dict(netclass='Trunk',pattern='EXPORT20'),dict(netclass='Supply',pattern='BOOT3V3')])
    p.write_text(json.dumps(data,indent=2,ensure_ascii=False)+'\n')
    table=folder/'fp-lib-table'
    table.write_text(table.read_text().rstrip()[:-1]+'  (lib (name "G2")(type "KiCad")(uri "${KIPRJMOD}/../../G2.pretty")(options "")(descr "G2 keyed pods and devices"))\n)\n')

def configure(c):
    c.generation="G2"
    # Identify the revision on the front and the programming fixture on the back.
    # Back silk is mirrored. X marks the deliberately empty twelfth site
    # of the 2.54 mm, 2 x 6 programming fixture, not a new connection.
    c.silk_labels=[
        (53,11.55,'G2   /   E32   REV 01',1.02),
        (53,21.35,'J7   IO',.92), (54,84.8,'J8   CORE',.92),
        (34,6.6,'N',1.0), (99.4,34.1,'E',1.0), (34,99.4,'S',1.0), (6.6,34.1,'W',1.0),
        (53,21.1,'G2   EF2L15',.94,True), (70.8,55.6,'JTAG   3V3',.8,True),
        (77.35,56.87,'X',.9,True),
    ]
    # KiCad 10's packaged 3D library still uses the generic name for the
    # identical 2 x 2 mm, 0.5 pitch, 0.9 x 1.6 exposed-pad body.
    c.model_overrides={power_g2.DSG8:
        '${KICAD10_3DMODEL_DIR}/Package_SON.3dshapes/WSON-8-1EP_2x2mm_P0.5mm_EP0.9x1.6mm.step'}
    manifest=HW/'design'/'base_g2_layout.csv'
    c.locks={p.ref for p in c.parts.values() if p.fixed}
    with manifest.open() as f:
        rows=list(csv.DictReader(f))
    if len(rows)!=len(c.parts) or {r['ref'] for r in rows}!=set(c.parts):
        raise ValueError('Check G2 floorplan against full BOM')
    for r in rows:
        part=c.parts[r['ref']]
        x,y,rot,s=float(r['x_mm']),float(r['y_mm']),int(r['rotation']),r['side']
        if s not in ('F','B') or rot%90:raise ValueError(r)
        if part.fixed and (part.x,part.y,part.rot,part.side)!=(x,y,rot,s):
            raise ValueError(('interface moved',part.ref))
        part.x,part.y,part.rot,part.side,part.fixed=x,y,rot,s,True
    c.tail_envelopes={}
    c.body_dimensions={}
    for i,side in enumerate(SIDES,1):
        x0,y0,x1,y1=base_g2.socket_bounds(side)
        c.body_dimensions['J'+str(i)]=(x1-x0,y1-y0)
        xs,ys=zip(*(base_g2.pad_xy(side,pin) for pin in range(1,33)))
        c.tail_envelopes['J'+str(i)]=(min(xs)-1.25,min(ys)-1.25,max(xs)+1.25,max(ys)+1.25)
    c.thermal=limits()
    c.power_planes=planes

def generate(c,folder,reuse=True):
    from g2_sheets import sections,overview
    configure(c)
    c.sections=sections(c)
    c.overview=overview(c)
    make_library()
    folder.mkdir(parents=True,exist_ok=True)
    contact_table(folder)
    nets=build.netinfo(c,folder)
    single=[n for n,ps in nets.items() if len(ps)<2]
    if single:raise ValueError(('single terminal net',single))
    sheets,pages=schematic.generate(c,folder,build.idof)
    project(c,folder,pages)
    build.layout(c,folder,nets,10,sheets,argparse.Namespace(reuse_copper=reuse,session=None,dsn=None))

def refresh(destination, routed=None):
    """Stage a replacement, keeping the working board intact if any check fails."""
    from check_kicad import run
    from check_g2 import audit
    pcb='base.kicad_pcb'
    with tempfile.TemporaryDirectory(prefix='.g2-',dir=destination.parent) as tmp:
        folder=Path(tmp)
        shutil.copyfile(routed if routed is not None else destination/pcb,folder/pcb)
        generate(base_g2.circuit(),folder)
        # Fill against the project rules on disk, after saving the new pads.
        run(folder,'pcb','drc','--refill-zones','--save-board','-o','refill.rpt',pcb)
        run(folder,'sch','export','pdf','-o','base-schematic.pdf','base.kicad_sch')
        audit(folder,folder/'validation.json')
        for artifact in sorted(folder.iterdir()):
            if (artifact.suffix in {'.kicad_pcb','.kicad_sch','.kicad_sym','.kicad_pro','.csv','.pdf'}
                or artifact.name in {'fp-lib-table','sym-lib-table','validation.json'}):
                artifact.replace(destination/artifact.name)

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    source=ap.add_mutually_exclusive_group()
    source.add_argument('--fresh',type=Path,metavar='NEW_DIRECTORY',help='New, unrouted board. Will not overwrite any old project.')
    source.add_argument('--routed',type=Path,metavar='CANDIDATE.kicad_pcb',help='Use a newly routed G2 board as the copper source. Validate before replacing the project.')
    args=ap.parse_args()
    if args.fresh:
        if args.fresh.exists():ap.error('use a new directory')
        generate(base_g2.circuit(),args.fresh.resolve(),False)
    else:
        board=args.routed or DEST/'base.kicad_pcb'
        if not board.is_file() or board.suffix!='.kicad_pcb':ap.error('missing routed G2 board')
        refresh(DEST,board)

if __name__=='__main__':main()
