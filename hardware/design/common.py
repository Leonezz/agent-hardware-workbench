"""Electrical building blocks and electromechanical mating interfaces for G1."""
import json
from pathlib import Path
from .interface import F24, JR28, edge, SIDES

ROOT = Path(__file__).resolve().parents[2]
GEO = json.loads((ROOT / "mechanical/interface.json").read_text())
R04 = 'Resistor_SMD:R_0402_1005Metric'
R06 = 'Resistor_SMD:R_0603_1608Metric'
C04 = 'Capacitor_SMD:C_0402_1005Metric'
C06 = 'Capacitor_SMD:C_0603_1608Metric'
LED = 'LED_SMD:LED_0603_1608Metric'
SOT = 'Package_TO_SOT_SMD:SOT-23'
DBV = SOT + '-5'
SO8 = 'Package_SO:SOIC-8_3.9x4.9mm_P1.27mm'
PW14 = 'Package_SO:TSSOP-14_4.4x5mm_P0.65mm'
PW16 = 'Package_SO:TSSOP-16_4.4x5mm_P0.65mm'
PW20 = 'Package_SO:TSSOP-20_4.4x6.5mm_P0.65mm'
PW24 = 'Package_SO:TSSOP-24_4.4x7.8mm_P0.65mm'
SCHEM = 'https://www.ti.com/lit/ds/symlink/'
GROUND='GND'

# These library lands have a STEP reference but no file in the macOS KiCad
# 10.0.6 distribution. Preserve their FPIDs and copper, and supply only the
# missing package envelopes. This also makes renders portable across installs.
LOCAL_MODELS={
    'Package_DFN_QFN:Texas_UQFN-10_1.5x2mm_P0.5mm':'UQFN10_RSE',
    'Resistor_SMD:R_Shunt_Vishay_WSK2512_6332Metric_T1.19mm':'WSK2512_4T',
    'Oscillator:Oscillator_SMD_Abracon_ASE-4Pin_3.2x2.5mm':'ASE_3225',
    'Package_SO:SOIC-8-1EP_3.9x4.9mm_P1.27mm_EP2.95x4.9mm_Mask2.71x3.4mm':'DDA_8_EP',
}

def block(c, start, page, default='F'):
    count = {}
    def put(prefix,value,fp,x,y,pins,**kw):
        n = count.get(prefix, start)
        count[prefix]=n+1
        kw.setdefault('side',default)
        return c.add(prefix+str(n),value,fp,x,y,pins,pg=page,**kw)
    def r(val,x,y,a,b,**kw):
        return put('R',val,kw.pop('fp',R04),x,y,[a,b],**kw)
    def cap(x,y,rail,val="100n 10V",**kw):
        return put('C',val,kw.pop('fp',C04),x,y,[rail,kw.pop('ret','GND')],**kw)
    return put,r,cap

def u_pins(names, nets):
    names = names.split() if isinstance(names,str) else names
    assert len(names)==len(nets), (names, nets)
    return {i+1:(name,n) for i,(name,n) in enumerate(zip(names,nets))}

def v244(sig, out, oe='GND', vcc='F_MAIN_3V3'):
    # TI SN74LVC244APW. Do not reverse 2A/2Y when switching between banks.
    p = {1:('1OE_N',oe),10:('GND','GND'),19:('2OE_N',oe),20:('VCC',vcc)}
    for i in range(4):
        p[2+2*i]=('1A'+str(i+1),sig[i])
        p[18-2*i]=('1Y'+str(i+1),out[i])
        p[11+2*i]=('2A'+str(i+1),sig[i+4])
        p[9-2*i]=('2Y'+str(i+1),out[i+4])
    return p

def protected_switch(channels, vdd='AON3V3'):
    """TMUX1511PW, PW14 pin order, positive logic. An unused input has a hard-off SEL."""
    p={7:('GND','GND'),14:('VDD',vdd)}
    for ch,(sel,s,d) in enumerate([(1,2,3),(4,5,6),(10,9,8),(13,12,11)]):
        mode,source,dest = channels[ch] if ch < len(channels) else ('GND',None,None)
        p[sel]=('SEL'+str(ch+1),mode)
        p[s]=('S'+str(ch+1),source)
        p[d]=('D'+str(ch+1),dest)
    return p

def connector(c):
    for i,(x,y) in enumerate(GEO['pcbs']['mounts'],1):
        c.add('H'+str(i),'M2.5','G1:M25',x,y,{},pg='Assembly',height=0,fixed=True)
    for key,names in [('F24',F24),('JR28',JR28)]:
        if c.name=='core' and key=='F24' or c.name=='io' and key=='JR28': continue
        data=GEO['slots'][key]
        # Each board sees the same XY column order. Drill-through land pattern, not a mirrored SMT footprint.
        face='F' if c.name=='base' else 'B'
        c.add('J7' if key=='F24' else 'J8',key,'G1:'+key+('_B' if face=='B' else ''),*data['center'],
              u_pins(names, names),pg='Mezzanine',height=7 if c.name=='base' else 5,
              fixed=True, side=face,note='Fit F24 for IO or JR28 for Core. Through-hole. Stack clear height 12 mm. Confirm mating pair and key before release.')
    if c.name=='base':
        for j,side in enumerate(SIDES):
            x,y=GEO['edge'][side]['pad1']
            nets=edge(side)
            c.add('J'+str(j+1),f'E28-{side}','G1:E28_'+side,x,y,
                  u_pins([s[2:] if s!='GND' else 'GND' for s in nets],nets),
                  pg='Perimeter '+side,fixed=True,height=8.9,note='G1 mating pod. Power OFF before assembly.')

def test(c,ref,x,y,net,pg,side='B',size='1.0'):
    c.add(ref,net,'TestPoint:TestPoint_Pad_D'+size+'mm',x,y,[net],pg=pg,side=side,height=0.01)

