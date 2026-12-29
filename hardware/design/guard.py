"""Always-on interlock. The same pin assignment feeds KiCad and nextpnr.
The configuration SPI flash is physically distinct from the MCU OTA NOR.
"""
from .common import C06, R04, PW20, PW14, DBV, SOT, SCHEM, block, protected_switch, u_pins, v244, test
from .interface import SIDES
A='AON3V3'
G='GND'
IO='FP3V3'
CORE='FP1V2'
S6='Package_TO_SOT_SMD:SOT-23-6'

ICE_NAMES="""IOL_2A IOL_2B IOL_3A IOL_3B GND VCCIO_3 IOL_4A IOL_4B IOL_5A IOL_5B IOL_8A IOL_8B
GND GND IOL_10A IOL_10B IOL_12A IOL_12B IOL_13A IOL_13B_GBIN7 IOL_14A_GBIN6 IOL_14B IOL_17A IOL_17B
IOL_18A IOL_18B VCC IOL_23A IOL_23B VCCIO_3 IOL_24A IOL_24B IOL_25A IOL_25B NC NC
IOB_56 IOB_57 IOB_61 VCC IOB_63 IOB_64 IOB_71 IOB_72 IOB_73 VCCIO_2 IOB_79 IOB_80
IOB_81_GBIN5 NC NC IOB_82_GBIN4 GNDPLL0 VCCPLL0 IOB_91 IOB_94 VCCIO_2 NC GND IOB_95
IOB_96 IOB_102 IOB_103_CBSEL0 IOB_104_CBSEL1 CDONE CRESET_N IOB_105_SDO IOB_106_SDI GND IOB_107_SCK IOB_108_SS VCC_SPI
IOR_109 IOR_110 IOR_111 IOR_112 NC IOR_114 IOR_115 IOR_116 IOR_117 IOR_118 IOR_119 IOR_120
IOR_128 GND IOR_136 IOR_137 VCCIO_1 IOR_138 IOR_139 VCC IOR_140_GBIN3 IOR_141_GBIN2 IOR_144 IOR_146
IOR_147 IOR_148 IOR_152 VCCIO_1 IOR_160 IOR_161 GND IOR_164 IOR_165 IOR_166 IOR_167 VPP_2V5
VPP_FAST IOT_168 VCC IOT_169 IOT_170 IOT_171 IOT_172 IOT_173 IOT_174 IOT_177 IOT_178 IOT_179
IOT_181 IOT_190 VCCIO_0 IOT_191 IOT_192 VCCPLL1 GNDPLL1 IOT_197_GBIN1 IOT_198_GBIN0 IOT_206 VCCIO_0 GND
NC IOT_212 IOT_213 IOT_214 IOT_215 IOT_216 IOT_217 GND IOT_219 IOT_220 IOT_221 IOT_222""".split()

# Side order in every four-bit vector: bit 0=N, 1=E, 2=S, 3=W.
PINBANK={
 'W':[1,2,3,4,7,8,9,10,11,12,15,16,17,18,19,20],
 'S':[37,38,39,41,42,43,44,45,47,48,49,52,55,56,60,61],
 'E':[73,74,75,76,78,79,80,81,82,83,84,85,87,88,90,91],
 'N':[110,112,113,114,115,116,117,118,119,120,121,122,124,125,128,130],
}
SIDE_SIGNALS=[
 ('detect_n','DET_N','I'), ('selected','AUX_SEL','I'), ('aux_fault_n','AUX_FAULT_N','I'),
 ('aux_dry','AUX_DRY','I'), ('main_dry','MAIN_DRY','I'), ('intake','IN_EN','O'),
 ('export_main','OUT_EN','O'), ('export_aux','AUX_EN','O'), ('transmit','TX_EN','O'),
 ('receive_n','RX_EN_N','O'), ('connect_side','ISO','O'),
 ('run_pin','IO_RUN_OK','Z'), ('health_pin','IO_HEALTH_OK','Z'), ('sync_pin','IO_SYNC','Z'),
 ('trig_pin','IO_TRIG','Z'), ('event_pin','IO_EVENT','Z')]
COMMON=[
 (129,'clk','GUARD_CLK','D'),
 (21,'sck','FLASH_SCK','S'),(22,'sel_n','GUARD_CS_N','S'),
 (23,'mosi','FLASH_MOSI','S'),(24,'miso','FLASH_MISO','S'),
 (25,'reset_ok','RESET_OK','I'),(26,'stop_ok','LOCAL_STOP_OK','I'),
 (28,'arm','ARM_REQ','I'),(29,'main_good','MAIN_GOOD','I'),
 (31,'fault_n','PWR_FAULT_N','I'),(32,'root_n','ROOT_SENSE_N','I'),
 (33,'pd_ok','PD_SENSE','I'),(34,'card_health','HEALTH','I'),
 (62,'id_ok','ID_FAULT_N','I'),(93,'f3_ok','F3_FAULT_N','I'),
 (94,'f5_ok','F5_FAULT_N','I'),(95,'event_local','LOCAL_EVENT','I'),
 (96,'enable3','F3_ON','O'),(97,'enable5','F5_ON','O'),(98,'release_card','RESET_REQ','O'),
 (99,'permit_out','GUARD_PERMIT','O'),(101,'sync_local','TIME_SYNC','O'),(102,'trig_local','TIME_TRIG','O')]
def pinmap():
    entries=COMMON.copy()
    for i,s in enumerate(SIDES):
        assert len(PINBANK[s])==len(SIDE_SIGNALS)
        for pin,(port,net,k) in zip(PINBANK[s],SIDE_SIGNALS):
            entries.append((pin,port+'['+str(i)+']',s+'_'+net,k))
    assert len(set(n for n,*_ in entries))==len(entries)
    assert all(ICE_NAMES[n-1].startswith('IO') for n,*_ in entries)
    return sorted(entries)
def pcf():
    return ''.join(f'set_io {signal} {num}\n' for num,signal,net,role in pinmap())

def supply(c):
    put,r,cap=block(c,800,'Guard sequence','B')
    # Start core first, wait for a sensed threshold on each previous rail,
    # then enable SPI_VCC/IO and finally VPP. A reset open-drain releases ON.
    put('U','TPS7A2012PDBVR',DBV,75,21,u_pins('IN GND EN NC OUT',[A,G,A,None,CORE]),
        url=SCHEM+'tps7a20.pdf',note='1.2 V 300 mA LDO. Measure actual junction rise and startup current.')
    cap(73,22,A,'2u2 10V',fp=C06);cap(77,20,CORE,'4u7 10V',fp=C06)
    for k,(monitor,name,upper) in enumerate([(CORE,IO,'15k 1%'),(IO,'FP_VPP','56k 1%')]):
        x=72+10*k;y=28
        run='SEQ'+str(k);sense='SENSE_SEQ'+str(k)
        put('U','TPS3808G01DBVR',S6,x,y,u_pins('RESET_N GND MR_N CT SENSE VDD',[run,G,A,None,sense,A]),
            url=SCHEM+'tps3808.pdf',note='Open drain, CT open. Check 1V2 -> SPI/IO -> VPP order over ramp corners.')
        r(upper,x-2.2,y,monitor,sense,rot=90);r('10k 1%',x-3.5,y,sense,G,rot=90)
        r('10k',x,y+2.8,run,A);cap(x+2.3,y,A,rot=90)
        put('U','TPS22918DBVR',S6,x,y+6,u_pins('VIN GND ON CT QOD VOUT',[A,G,run,name+'_CT',name,name]),
            url=SCHEM+'tps22918.pdf',note='Quick discharge enabled. Verify rail collapse and startup sequencing.')
        cap(x-2.4,y+6,A,'1u 10V',fp=C06,rot=90)
        cap(x+2.4,y+6,name+'_CT','2n2 10V',rot=90)
        cap(x,y+8.2,name,'4u7 10V',fp=C06)
    # Config memory, oscillator and production test footprints. Not MCU flash.
    put,r,cap=block(c,820,'Guard boot','B')
    put('U','W25Q16JVSSIQ','Package_SO:SOIC-8_5.3x5.3mm_P1.27mm',86,30,
        u_pins('CS_N DO WP_N GND DI CLK HOLD_N VCC',['CFG_CS_N','CFG_DO',IO,G,'CFG_DI','CFG_CLK',IO,IO]),
        height=2.1,note='External SPI configuration. Hold CRESET_N low with factory fixture while programming.')
    cap(89,27,IO)
    for i,n in enumerate(['CFG_CS_N','CFG_CLK','CRESET_N','CDONE']):
        r('1k' if i==3 else '10k',83+i*1.5,35,n,IO,rot=90)
    # Hold the device in reset while VPP is unavailable. Use an independent open-drain supervisor.
    put('U','TPS3808G01DBVR',S6,77,36,u_pins('RESET_N GND MR_N CT SENSE VDD',['CRESET_N',G,IO,None,'VPP_SNS',IO]),
        url=SCHEM+'tps3808.pdf')
    r('56k 1%',74,36,'FP_VPP','VPP_SNS');r('10k 1%',74,37.5,'VPP_SNS',G);cap(79,36,IO)
    put('Y','ASE-12.000MHZ','Oscillator:Oscillator_SMD_Abracon_ASE-4Pin_3.2x2.5mm',71,47.7,
        u_pins('OE GND OUT VDD',[IO,G,'GUARD_CLK',IO]),height=1.2,note='3.3 V LVCMOS. 12 MHz on global input 0.')
    cap(73.3,47.7,IO)
    for i,n in enumerate(['CFG_CS_N','CFG_CLK','CFG_DI','CFG_DO','CRESET_N','CDONE',IO,CORE,G]):
        test(c,'TP'+str(820+i),65+i*2,41,n,'Guard boot')

def populate(c):
    supply(c)
    pins=pinmap()
    active={n:(f'G_{net}' if k in 'IOS' else net) for n,port,net,k in pins}
    static={63:G,64:G,65:'CDONE',66:'CRESET_N',67:'CFG_DI',68:'CFG_DO',70:'CFG_CLK',71:'CFG_CS_N',
            72:IO,108:'FP_VPP',109:None,54:'PLL0',126:'PLL1'}
    put,r,cap=block(c,850,'Guard decoupling','B')
    for i,rail in enumerate(['PLL0','PLL1']):
        x,y=(72,20.8) if not i else (70,46.5)
        r('100R',x,y,CORE,rail)
    count=0
    assert len(ICE_NAMES)==144
    pinlist={}
    for n,name in enumerate(ICE_NAMES,1):
        signal=active.get(n,static.get(n))
        if name.startswith('GND'):signal=G
        if name=='VCC':signal=CORE
        if name.startswith('VCCIO'):signal=IO
        pinlist[n]=(name,signal)
        if signal in [CORE,IO,'PLL0','PLL1','FP_VPP']:
            e,j=divmod(n-1,36);d=(j-17.5)*.5
            dx,dy=[(-12.8,-d),(d,-12.8),(12.8,d),(-d,12.8)][e]
            x,y=72+dx,33.6+dy
            cap(x,y,signal,rot=(e%2)*90)
            cap(x+1.3*(e%2),y+1.3*(1-e%2),signal,'4u7 10V',fp=C06,rot=(e%2)*90)
            count+=1
    c.add('U850','iCE40HX4K-TQ144','Package_QFP:TQFP-144_20x20mm_P0.5mm',72,33.6,pinlist,
        pg='Hardware guard',height=1.6,side='B',lcsc='C1521989',
        url='https://www.latticesemi.com/view_document?document_id=47779',
        note='External SPI master boot. 12 MHz. Not in Ethernet payload path. See generated PCF.')
    # All incoming AON controls are Ioff translated to the sequenced VCCIO.
    # All outgoing enables are physically tri-stated until CDONE is high.
    put,r,cap=block(c,900,'Guard isolation','F')
    put('Q','NX138AK',SOT,57,26,u_pins('G S D',['CDONE',G,'GUARD_OE_N']))
    r('10k',57,28,'GUARD_OE_N',A);r('100k',60,28,'CDONE',G)
    for k in ('I','O'):
        signals=[net for n,port,net,direction in pins if direction==k]
        for i in range(0,len(signals),8):
            group=signals[i:i+8]
            out=[('G_'+n if k=='I' else n) for n in group]
            inp=[(n if k=='I' else 'G_'+n) for n in group]
            input8=inp+[G]*(8-len(group));output8=out+[None]*(8-len(group))
            rail=IO if k=='I' else A
            y=45+9*(i//8);x=76 if k=='I' else 87
            put('U','SN74LVC244APWR',PW20,x,y,v244(input8,output8,G if k=='I' else 'GUARD_OE_N',rail),
                url=SCHEM+'sn74lvc244a.pdf',note='Output gate inactive during configuration. External pull resistors set disabled state.')
            cap(x+3,y-4,rail)
    # Configured SPI1 switch permits 3-state MISO; off during FPGA power sequencing.
    put('U','TMUX1511PWR',PW14,50,32,protected_switch([('CDONE',net,'G_'+net) for n,port,net,k in pins if k=='S'],IO),
        url=SCHEM+'tmux1511.pdf')
    cap(53,29,IO)
    r('10k',51,35,'G_GUARD_CS_N',IO)
    r('47k',54,35,'G_FLASH_SCK',G)
    r('47k',57,35,'G_FLASH_MOSI',G)
    for j,n in enumerate(['TIME_SYNC','TIME_TRIG']):
        r('47k',55+j*2,27,n,G,rot=90,fp='G1:R_0402_NoSilk' if j else R04)

if __name__=='__main__':
    print(pcf(),end='')

