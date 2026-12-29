"""G2 common board. Only the keyed E32 interface may be used on this assembly.

Keep G1's JR28, F24, Ethernet launches and board origin. All G2 contact
coordinates are viewed from above the PCB, never from a cable mating face.
"""
from . import base
from .common import GEO, C04, R04, PW14, SOT, SCHEM, connector, protected_switch, u_pins
from .interface import Circuit, SIDES, assign_roles

# The two DET loops are at opposite ends. Pins 3..13 preserve the E28
# differential-pair launches. ID has an adjacent ground in the other row.
E32 = ('DET_S','IDQ','AP','AN','GND','BP','BN','GND','CP','CN','GND','DP','DN','GND','ROLE','DET2_S',
       'DET_RET','GND','MAIN','MAIN','GND','AUX','TXP','TXN','RXP','RXN','RUN_OK','HEALTH_OK','SYNC','TRIG','EVENT','DET2_RET')
SWAP = {'DET_S':'DET_RET','DET_RET':'DET_S','DET2_S':'DET2_RET','DET2_RET':'DET2_S',
        'TXP':'RXP','TXN':'RXN','RXP':'TXP','RXN':'TXN'}
PAD1 = {'N':(38,6),'E':(100,38),'S':(38,100),'W':(6,38)}
INWARD = {'N':(0,1),'E':(-1,0),'S':(0,-1),'W':(1,0)}
# Board-mounted socket only. Datum is the outer wall of the 106 mm shell.
# The detachable keyed insert, pads and rear solder tails have separate solids.
SOCKET_WIDTH, SOCKET_FRONT, SOCKET_BACK, SOCKET_HEIGHT = 35., 4.12, 10.10, 8.9
ID_URL='https://ww1.microchip.com/downloads/aemDocuments/documents/MPD/ProductDocuments/DataSheets/AT21CS01-AT21CS11-Data-Sheet-DS20005857D.pdf'
ESD_URL='https://www.nexperia.com/product/PESD5V0U1UL'
ESD_PINS=('IDQ','DET_S','DET2_S','ROLE','RUN_OK','HEALTH_OK','SYNC','TRIG','EVENT')

def edge(side):
    return tuple(SWAP.get(s,s) if side in 'SW' else s for s in E32)

def xy(side,tangent,depth):
    x,y=PAD1[side]
    dx,dy=INWARD[side]
    return x+dx*depth+abs(dy)*tangent,y+dy*depth+abs(dx)*tangent

def pad_xy(side,pin):
    return xy(side,2*((pin-1)%16),2*((pin-1)//16))

def socket_bounds(side):
    """F.Fab extents in the footprint frame, relative to E32 pin 1."""
    x0,y0=PAD1[side]
    wall_to_pin=min(x0,y0,GEO['grid']['body']-x0,GEO['grid']['body']-y0)
    xs,ys=zip(*(xy(side,t,d-wall_to_pin) for t in (15-SOCKET_WIDTH/2,15+SOCKET_WIDTH/2)
                for d in (SOCKET_FRONT,SOCKET_BACK)))
    return min(xs)-x0,min(ys)-y0,max(xs)-x0,max(ys)-y0

def interfaces(c):
    connector(c)
    for i,s in enumerate(SIDES,1):
        part=c.parts['J'+str(i)]
        part.x,part.y=PAD1[s]
        part.value='E32-'+s
        part.fp='G2:E32_'+s
        part.height=SOCKET_HEIGHT
        part.note=('G2 keyed '+('spring' if s in 'NE' else 'target')+
                   ' pod. Custom prototype. No E28 mating. Validate contact order, travel, heat and bounce before live insertion.')
        part.pins={str(p):(sig,'GND' if sig=='GND' else s+'_'+sig) for p,sig in enumerate(edge(s),1)}
    base.controller(c)
    base.switching(c)
    base.magnetics(c)
    base.sides(c)
    base.function_slot(c)
    # Local shutdown and the expansion fuse are separate domains. The
    # expansion grant includes BASE_OK, so the reverse dependency would
    # create a combinational loop and block local diagnostics on a trip.
    local=c.parts['U553']
    assert local.pins['6']==('C','PWR_FAULT_N')
    local.pins['6']=('C','MAIN_GOOD')
    local.note='Local permission requires RESET_OK, LOCAL_STOP_OK and MAIN_GOOD. A tripped expansion branch can still be diagnosed locally.'
    # The EF2L15 B variant and the sideband switches share AON3V3.
    for part in c.parts.values():
        part.pins={p:(fn,'AON3V3' if n=='FP3V3' else n) for p,(fn,n) in part.pins.items()}
    for i,s in enumerate(SIDES):
        part=c.parts['U'+str(150+30*i)]
        part.note='Full duplex. RX terminated here. Leave DE low and receiver disabled until the link has been qualified.'
        part=c.parts['U'+str(700+10*i)]
        assert part.pins['3']==('ALERT',None)
        part.pins['3']=('ALERT',s+'_TX_FLT_N')
        part.note+=' Open drain wired to TX latch. Use active-low, positive shunt over-limit. Read back before grant.'
        # PE2..PE5 are independent, open-drain SI/O masters.
        p=str(i+1)
        assert c.parts['U1'].pins[p]==('PE'+str(i+2),None)
        c.parts['U1'].pins[p]=('PE'+str(i+2),s+'_ID_HOST')
    identity(c)

def identity(c):
    pg='Pilot identity'
    source=[];sink=[]
    for i,s in enumerate(SIDES):
        n=s+'_'
        source.append((n+'A_TX',n+'ID_HOST',n+'ID_BUS'))
        sink.append((n+'LAT',n+'ID_BUS',n+'ID_EE'))
        # One factory-programmed part per face. Never join two live
        # masters or rely on a common EEPROM for role discrimination.
        put=lambda k,val,fp,x,y,pins,**kw:c.add(k+str(1010+i),val,fp,x,y,pins,pg=pg,side='B',**kw)
        put('U','AT21CS01-STUM10-T',SOT,*xy(s,3,8),
            u_pins('SI/O NC GND',[n+'ID_EE',None,'GND']),url=ID_URL,height=1.12,
            roles={1:'bidirectional'},note='Parasitic SI/O only. Program the same board ID and a distinct local face code. Serial and CRC identify the part, not its authenticity.')
        put('R','1k 1%',R04,23.4+1.5*i,30,[n+'ID_HOST','AON3V3'],rot=90,
            note='Open drain. Check assembled bus capacitance, parasitic power recharge and low-level margin at both ends.')
        rot=90 if s in 'NS' else 0
        c.add('R'+str(1020+i),'0R',R04,*xy(s,30,4.7),[n+'DET2_RET','GND'],pg=pg,rot=rot,side='B')
        c.add('R'+str(1030+i),'22R',R04,*xy(s,2,4.9),[n+'IDQ',n+'ID_BUS'],pg=pg,rot=rot,side='B')
        for j,key in enumerate(ESD_PINS):
            col=edge(s).index(key)%16
            x,y=xy(s,2*col,4.5 if key!='ROLE' else 6.2)
            c.add('D'+str(1010+i*10+j),'PESD5V0U1UL','Diode_SMD:D_SOD-882',x,y,
                  u_pins('K A',[n+key,'GND']),pg='ESD '+s,rot=rot,side='B',height=.55,url=ESD_URL,
                  note='Transient clamp only. Keep a short ground return. Not rated for continuous MAIN contact.')
    for idx,(rail,channels,y) in enumerate([('AON3V3',source,20),('BOOT3V3',sink,29)]):
        key=str(1001+idx)
        c.add('U'+key,'TMUX1511PWR',PW14,20,y,protected_switch(channels,rail),pg=pg,side='B',
              url=SCHEM+'tmux1511.pdf',note='Four separate channels. SEL follows the physical pilot grant or the one-hot cold intake latch. No rail exported here.')
        c.add('C'+key,'100n 10V',C04,24.8,y-1.75,[rail,'GND'],pg=pg,side='B')

def circuit():
    from . import guard_g2, power_g2
    c=Circuit('base')
    interfaces(c)
    power_g2.populate(c)
    guard_g2.populate(c)
    assign_roles(c)
    return c
