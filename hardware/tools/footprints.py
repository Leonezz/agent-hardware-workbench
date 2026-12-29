"""Generate the local G1 footprint library. Drawing datum is always a top view.
Keep the asymmetric spring/target drill order in design.interface.edge, never by flipping pads.
"""
from pathlib import Path
from shutil import copyfile
import os, re
from design.common import GEO

def rect(x1,y1,x2,y2,layer,w=.05):
    return (f'(fp_rect (start {x1:g} {y1:g})(end {x2:g} {y2:g}) '
            f'(stroke (width {w:g})(type default))(fill none)(layer "{layer}"))')

def pth(i,x,y,drill,d,shape=None):
    shape=shape or ('rect' if i==1 else 'circle')
    return f'(pad "{i}" thru_hole {shape} (at {x:g} {y:g})(size {d} {d})(drill {drill})(layers "*.Cu" "*.Mask"))'

def custom(folder,name,features,through=True,description='G1 mechanical interface, verify with mating specimen'):
    attr='through_hole' if through else 'smd'
    fields=[]
    for k,v,layer,y in [('Reference','REF**','F.SilkS',-2.5),('Value',name,'F.Fab',2.5)]:
        fields.append(f'(property "{k}" "{v}" (at 0 {y}) (layer "{layer}") (hide yes) (effects (font (size 0.8 0.8)(thickness 0.12))))')
    body='\n  '.join(fields+features)
    (folder/(name+'.kicad_mod')).write_text(f'''(footprint "{name}" (version 20260206) (generator "g1")
  (layer "F.Cu")(descr "{description}")
  (attr {attr})
  {body}
)
''')

def build_lib(folder):
    folder.mkdir(parents=True,exist_ok=True)
    # R906 sits next to an IC pin-1 mark. Keep the mark, pad shape, Fab and
    # courtyard from the KiCad library, dropping only the two resistor bars.
    root=Path(os.environ.get('KL','/Applications/KiCad/KiCad.app/Contents/SharedSupport'))
    resistor=(root/'footprints/Resistor_SMD.pretty/R_0402_1005Metric.kicad_mod').read_text()
    original=resistor
    for segment in re.findall(r'\n\t\(fp_line\n.*?\n\t\)',original,re.S):
        if '(layer "F.SilkS")' in segment:resistor=resistor.replace(segment,'')
    if resistor==original:raise ValueError("Review R0402 silkscreen changes in KiCad library")
    (folder/'R_0402_NoSilk.kicad_mod').write_text(resistor.replace('"R_0402_1005Metric"','"R_0402_NoSilk"'))
    thru=GEO['pcbs']['through']
    r=GEO['pcbs']['keepout_r']-.05
    custom(folder,'M25',[
      '(pad "" np_thru_hole circle (at 0 0)(size 2.9 2.9)(drill 2.9)(layers "*.Cu" "*.Mask"))']+[
      f'(fp_circle (center 0 0)(end {r} 0)(stroke (width 0.05)(type default))(fill none)(layer "{side}.CrtYd"))'
      for side in 'FB'])
    for name,data in GEO['slots'].items():
        if not isinstance(data,dict):continue
        w,h=data['keepout']
        dx,dy=[a-b for a,b in zip(data['pin1'],data['center'])]
        rows=[rect(-w/2,-h/2,w/2,h/2,s+'.CrtYd') for s in 'FB']
        rows.append(rect(-data['nx'],-2,data['nx'],2,'F.Fab',.1))
        # A back-mounted footprint is flipped by PCB Editor. Pre-mirror in
        # the library so that pad 1 stays at the same XY on both boards.
        for suffix,sign in [('',1),('_B',-1)]:
            style=rows+[f'(fp_circle (center {dx:g} {sign*(dy-1.6):g})(end {dx+.21:g} {sign*(dy-1.6):g})(stroke (width 0.12)(type default))(fill solid)(layer "F.SilkS"))']
            for i in range(data['nx']*2):
                style.append(pth(i+1,dx+data['pitch']*(i//2),sign*(dy+data['pitch']*(i%2)),*thru[name][:2]))
            custom(folder,name+suffix,style)
    edge=GEO['edge']
    for side in 'NESW':
        (x0,y0),(x1,y1)=edge[side]['pad1'],edge[side]['pad15']
        dx,dy=x1-x0,y1-y0
        pads=[pth(i+1,dx*(i//14)+(i%14)*abs(dy),dy*(i//14)+(i%14)*abs(dx),*thru['E28'][:2]) for i in range(28)]
        b={'N':(-7,-1.8,33,6),'S':(-7,-6,33,1.8),'E':(-6,-7,1.8,33),'W':(-1.8,-7,6,33)}[side]
        custom(folder,'E28_'+side,pads+[rect(*b,'F.CrtYd'),rect(*b,'F.Fab',.1)])
    hd=GEO['io']['header']
    custom(folder,'Socket_1x10',[rect(-13,-1.6,13,1.6,'F.CrtYd'),rect(-12.7,-1.27,12.7,1.27,'F.Fab',.1)]+[
        pth(i+1,(i-4.5)*hd['pitch'],0,*thru['J10'][:2]) for i in range(10)])
    # H2424-R drawing: pins 1..12 nearest pin-1 dot (front), 24..13 at rear.
    pads=[]
    for i in range(12):
        for n,y in [(i+1,7.235),(24-i,-7.235)]:
            pads.append(f'(pad "{n}" smd rect (at {(i-5.5)*1.27:.3f} {y})(size 0.76 2.29)(layers "F.Cu" "F.Mask" "F.Paste"))')
    custom(folder,'H2424-R',[rect(-9.05,-6.075,9.05,6.075,'F.Fab',.1),rect(-9.4,-8.7,9.4,8.7,'F.CrtYd'),
        '(fp_circle (center -8.2 6.9)(end -7.94 6.9)(stroke(width 0.12)(type default))(fill solid)(layer "F.SilkS"))']+pads,
        False,'E-NET H2424-R 1:1 1000BASE-T magnetics, 24 pin 1.27 mm')
    for d in sorted(folder.parent.glob('custom_*')):
        for path in sorted(d.glob('*.kicad_mod')):
            copyfile(path,folder/path.name)
    # Each G1 land pattern other than the bare mounting hole has one editable
    # local STEP envelope. Both upper-board connectors already encode the back
    # mounting transform. KiCad applies the board-side flip at placement.
    for path in sorted(folder.glob('*.kicad_mod')):
        if path.stem == 'M25':
            continue
        src = path.read_text().rstrip()
        if not src.endswith(')'):
            raise ValueError(f'Incomplete footprint: {path}')
        body = src[:-1].rstrip()
        # The library originals have a single trailing model, possibly multiline.
        match = re.search(r'\s+\(model\s+"[^"]+"\s*\(offset\s.*?\)\s*$', body, re.S)
        if match:
            body = body[:match.start()]
        if '(model ' in body:
            raise ValueError(f'Review model associations: {path}')
        uri = '${KIPRJMOD}/../../G1.3dshapes/' + path.stem + '.step'
        path.write_text(body + f'\n  (model "{uri}" (offset (xyz 0 0 0)) '
                        '(scale (xyz 1 1 1)) (rotate (xyz 0 0 0)))\n)\n')

