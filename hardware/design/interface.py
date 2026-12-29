"""G1 electrical interchange. Positions are shell-global millimetres (X right, Y forward).
Schematic and board share one part table. Only explicitly fixed coordinates are hard constraints.
"""
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

JR28 = ('ROOT20','ROOT20','GND','GND','SYS5','SYS5','AON3V3','GND','STOP_OK','ROOT_N',
        'USB_DP','USB_DM','GND','HOST_VBUS_OK','P4_AP','P4_AN','P4_BP','P4_BN','GND','GND',
        'P4_CP','P4_CN','P4_DP','P4_DN','SYS_SCL','SYS_SDA','PD_OK','GND')
F24 = ('GND','ID_3V3','ID_CTL_SCL','ID_CTL_SDA','GND','F_MAIN_3V3','F_MAIN_5V','F_MAIN_5V',
       'GND','SPI_SCK','SPI_MOSI','SPI_MISO','SPI_CS_N','GND','IRQ_N','RESET_N','PERMIT','HEALTH',
       'SYNC','TRIG','EVENT','GND','FLEX0','FLEX1')
SIDES = ('N','E','S','W')
# Top row is pins 1-14 on the outside of the PCB. Facing sides have identical board-global order.
E28 = ('GND','AP','AN','GND','BP','BN','GND','CP','CN','GND','DP','DN','DET_S','DET_RET',
       'GND','MAIN','MAIN','GND','AUX','TXP','TXN','RXP','RXN','RUN_OK','HEALTH_OK','SYNC','TRIG','EVENT')
def edge(side):
    swap = {'TXP':'RXP','TXN':'RXN','RXP':'TXP','RXN':'TXN','DET_S':'DET_RET','DET_RET':'DET_S'}
    return tuple('GND' if name=='GND' else side+'_'+(swap.get(name,name) if side in ('S','W') else name) for name in E28)

@dataclass
class Part:
    ref: str
    value: str
    fp: str
    x: float
    y: float
    pins: Dict[str, Tuple[str, Optional[str]]]
    pg: str
    rot: float = 0
    side: str = 'F'
    fixed: bool = False
    lcsc: str = ''
    url: str = ''
    note: str = ''
    height: float = 0
    dnp: bool = False
    roles: dict = field(default_factory=dict)

class Circuit:
    def __init__(self, name):
        self.name, self.parts = name, {}
    def add(self,ref,value,fp,x,y,pins,*,pg,rot=0,side='F',fixed=False,lcsc='',url='',note='',height=0,dnp=False,roles=None):
        """pins is a dict of physical pad -> ('signal label', 'NET' or None if deliberately NC).
        Strings in place of tuples are net names for passives. A list starts at pad 1.
        fp uses KiCad 10 library:name. x/y at footprint anchor, not board local. rot CCW.
        roles is optional map of pin number to KiCad electrical type, default passive.
        """
        if ref in self.parts or side not in ('F','B') or ':' not in fp:
            raise ValueError((ref,fp,side))
        raw = pins.items() if isinstance(pins,dict) else enumerate(pins,1)
        pp = {str(k):tuple(v) if isinstance(v,(tuple,list)) else (str(k),v) for k,v in raw}
        assert all(len(p)==2 and p[0] and (p[1] is None or isinstance(p[1],str) and p[1].strip()) for p in pp.values()), ref
        p = Part(ref,value,fp,x,y,pp,pg,rot,side,fixed,lcsc,url,note,height,dnp,{str(k):v for k,v in (roles or {}).items()})
        self.parts[ref]=p
        return p

def assign_roles(c):
    """Direction checks for fitted digital paths. Analog/power pass-throughs stay passive
    unless the source is unambiguous on this sheet set. Never synthesize PWR_FLAG.
    """
    if c.name=='core':return  # core.py declares roles alongside the individual pin maps.
    from .guard import pinmap
    fpga={str(p):'tri_state' if port=='miso' else
          {'D':'input','I':'input','O':'output','S':'input','Z':'bidirectional'}[direction]
          for p,port,_,direction in pinmap()}
    fpga.update({'65':'open_collector','66':'input','67':'output','68':'input',
                 '70':'output','71':'output'})
    # Sources which are unidirectional on this board. F24 on IO is the sink end of the cable.
    rail_sources={'F_MAIN_3V3','ID_3V3','F_MAIN_5V'}
    if c.name=='base':rail_sources.update(['FP3V3','FP1V2','FP_VPP','BOOT3V3','LOCAL20'])
    for part in c.parts.values():
        v=part.value
        def role(pin,s,net):
            # A single electrical driver for each group of internally paralleled lands.
            # All physical leads still appear on the schematic and in the pin audit.
            if part.ref=='J7' and c.name=='io' and net in rail_sources:
                return 'power_out' if pin!='8' else 'passive'
            if part.ref[0] not in 'UY':return
            if s in ('VDD','VCC','V+','VS','VPP_2V5','VCC_SPI') or s.startswith('VCCIO'):
                if net in rail_sources:return 'power_in'
                return
            if s in ('GND','VSS','AGND','PGND','VSSA','NC','CASE','VREF+','VREF-','VBAT','VDDA','VIO'):return
            if v=='CH32V307VCT6':
                if net is None:return
                if net.startswith('MII_'):
                    return 'output' if net.startswith(('MII_TXD','MII_TX_EN')) else 'input'
                if net.endswith('_UART_RX') or net in ('REC_RX','IRQ_N','MCU_MISO','FLASH_MISO','ROOT_SENSE_N',
                       'HOST_VBUS_OK','LOCAL_STOP_OK','PWR_FAULT_N','BOOT0','BOOT1','SWCLK','HSE_IN'):return 'input'
                if net.endswith('_UART_TX') or net in ('WDI','ARM_REQ','REC_TX','MCU_SCK','MCU_MOSI','MCU_CS_N',
                       'FLASH_SCK','FLASH_MOSI','NOR_CS_N','GUARD_CS_N','HSE_OUT','LED_STATUS','SW_RST_REQ_N','SMI_CK'):return 'output'
                return 'bidirectional'
            if v=='RTL8367S-CG':
                if s.startswith('M2P_'):return 'input' if s.startswith(('M2P_TXD','M2P_TX_EN')) else 'output'
                if s.startswith('P') and 'MDI' in s:return 'bidirectional'
                if s in ('SW_RESET_N','SW_SCK','SW_XI','EN_SWR'):return 'input'
                if s=='SW_XO' or (s=='LX' and pin=='63'):return 'output'
                if s=='SW_INT':return 'open_collector'
                if s=='SW_SDA':return 'bidirectional'
                return
            if part.ref=='U850' and v=='iCE40HX4K-TQ144':return fpga.get(pin)
            if v.startswith('ASE-'):return 'output' if s=='OUT' else 'input'
            if part.ref.startswith('Y'):return
            if v.startswith('W25Q'):return 'tri_state' if s=='DO' else 'input'
            if v.startswith(('24AA','24LC')):return 'bidirectional' if s=='SDA' else 'input'
            if v=='TMUX1511PWR':return 'input' if s.startswith('SEL') else 'bidirectional'
            if v=='THVD1452DR':return 'tri_state' if s in ('Y','Z','R') else 'input'
            if v=='INA226AIDGSR':return {'ALERT':'open_collector','SDA':'bidirectional'}.get(s,'input')
            if v=='SN74LVC244APWR':return 'tri_state' if 'Y' in s else 'input'
            if v=='SN74LV595APWR':return 'output' if s=='QH_S' else 'tri_state' if s.startswith('Q') else 'input'
            if v.startswith(('SN74','74HC')):return 'output' if 'Y' in s or 'Q' in s else 'input'
            if v=='TCA9539PWR':
                if s in ('SDA',) or s.startswith('P'):return 'bidirectional'
                return 'open_collector' if s=='INT_N' else 'input'
            if v.startswith('TPS3809'):return 'output' if s=='RESET_N' else 'input'
            if v.startswith(('TPS3828','TPS3808')):
                if s=='RESET_N':return 'open_collector'
                if s!='CT':return 'input'
            if v in ('LM339LVPWR','TPS3700DDCR'):return 'open_collector' if s.startswith('OUT') else 'input'
            if s in ('FAULT_N','FLT_N','PG'):return 'open_collector'
            if s in ('ON','EN','SHDN','EN_UVLO','OVLO','OVP','UVLO','MODE','AUXOFF','FB','DIAG_EN',
                     'SEL','SEH','THER','IN1','IN2','IN3','IN4'):return 'input'
            if s in ('OUT','VOUT') and net in rail_sources:
                return 'passive' if part.ref=='U302' and pin=='16' else 'power_out'
            if s=='SW' or (v=='LM74700QDBVRQ1' and s=='GATE'):return 'output'
        for pin,(s,net) in part.pins.items():
            kind=role(pin,s,net)
            if kind is not None:part.roles.setdefault(pin,kind)

