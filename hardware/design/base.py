"""G1 controller, five-port switch and full-duplex side links.
All pads follow package numbers. See power.py for separate cold-start circuitry.
No boot straps, MDI centretap values, reset timing or USB path are released for production.
"""
from .common import (GEO, C06, R06, SOT, DBV, SO8, PW14, PW20, LED, SCHEM,
                     block, protected_switch, u_pins, v244, test)
from .interface import SIDES
from . import guard
G='GND'
A='AON3V3'
W='SW3V3'
V='SW1V1'
CRYSTAL='Crystal:Crystal_SMD_3225-4Pin_3.2x2.5mm'
LCSC='https://datasheet.lcsc.com/datasheet/pdf/'
MCU_URL=LCSC+'3feba115063060d9c6ef679ef3dd19d6.pdf?productCode=C2943979'
SW_URL=LCSC+'a064a88d2e38820182bcf0034d54b71d.pdf?productCode=C2760849'
MAG_URL=LCSC+'5dc09d0914f0c190c7f0f93f8efaf8a8.pdf?productCode=C4154993'
S6='Package_TO_SOT_SMD:SOT-23-6'
C08='Capacitor_SMD:C_0805_2012Metric'
C12='Capacitor_SMD:C_1206_3216Metric'
# Verified against WCH CH32V307VCT6 LQFP100, not the smaller R-package.
MCU_NAMES="""PE2 PE3 PE4 PE5 PE6 VBAT PC13 PC14 PC15 VSS VDD OSC_IN OSC_OUT NRST PC0 PC1 PC2 PC3 VSSA VREF- VREF+ VDDA PA0 PA1 PA2
PA3 VSS VDD PA4 PA5 PA6 PA7 PC4 PC5 PB0 PB1 PB2 PE7 PE8 PE9 PE10 PE11 PE12 PE13 PE14 PE15 PB10 PB11 VSS VIO
PB12 PB13 PB14 PB15 PD8 PD9 PD10 PD11 PD12 PD13 PD14 PD15 PC6 PC7 PC8 PC9 PA8 PA9 PA10 PA11 PA12 SWDIO NC VSS VDD
SWCLK PA15 PC10 PC11 PC12 PD0 PD1 PD2 PD3 PD4 PD5 PD6 PD7 PB3 PB4 PB5 PB6 PB7 BOOT0 PB8 PB9 PE0 PE1 VSS VIO""".split()
MII_RX=['RXD0','RXD1','RXD2','RXD3','RX_DV','RX_CLK','TX_CLK']
MII_TX=['TXD0','TXD1','TXD2','TXD3','TX_EN']
MCU_MAP={
    'VSS':G,'VSSA':G,'VREF-':G,'VDD':A,'VIO':A,'VBAT':A,'VDDA':'VDDA','VREF+':'VDDA',
    'OSC_IN':'HSE_IN','OSC_OUT':'HSE_OUT','NRST':'RESET_OK','BOOT0':'BOOT0','PB2':'BOOT1',
    'PA0':'MII_CRS','PA1':'MII_RX_CLK','PA3':'MII_COL','PA7':'MII_RX_DV','PA9':'REC_TX','PA10':'REC_RX',
    'PA11':'FS_DM','PA12':'FS_DP','SWDIO':'SWDIO','SWCLK':'SWCLK','PA15':'NOR_CS_N',
    'PB0':'MII_RXD2','PB1':'MII_RXD3','PB3':'FLASH_SCK','PB4':'FLASH_MISO','PB5':'FLASH_MOSI',
    'PB6':'CARD_SCL','PB7':'CARD_SDA','PB8':'MII_TXD3','PB9':'GUARD_CS_N','PB10':'MII_RX_ER',
    'PB11':'MII_TX_EN','PB12':'MII_TXD0','PB13':'MII_TXD1','PB14':'IRQ_N',
    'PC2':'MII_TXD2','PC3':'MII_TX_CLK','PC4':'MII_RXD0','PC5':'MII_RXD1','PC6':'WDI',
    'PC7':'LED_STATUS','PC8':'ARM_REQ','PC9':'LOCAL_STOP_OK','PC10':'MCU_SCK','PC11':'MCU_MISO','PC12':'MCU_MOSI',
    'PD2':'MCU_CS_N','PD8':'SYS_SCL','PD9':'SYS_SDA','PD10':'ROOT_SENSE_N','PD11':'PWR_FAULT_N',
    'PD12':'SW_RST_REQ_N','PD13':'HOST_VBUS_OK','PD14':'SMI_CK','PD15':'SMI_DA',
    'PD4':'LOCAL_FLEX0','PD5':'LOCAL_FLEX1',
}
for index,s in enumerate(SIDES):
    MCU_MAP['PE'+str(index*2+8)]=s+'_UART_TX'
    MCU_MAP['PE'+str(index*2+9)]=s+'_UART_RX'

def controller(c):
    put,r,cap=block(c,1,'Controller')
    x,y=33.5,40.7
    assert len(MCU_NAMES)==100
    put('U','CH32V307VCT6','Package_QFP:LQFP-100_14x14mm_P0.5mm',x,y,
        u_pins(MCU_NAMES,[MCU_MAP.get(pin) for pin in MCU_NAMES]),height=1.6,
        lcsc='C2943979',url=MCU_URL,note='No 5 V IO. Remap UART5 to UART8 onto PE8..15. Flash SPI1 remap with SWD kept active.')
    # One local high-frequency capacitor for each supply pin.
    for dx,dy in [(-9,-4),(-9,0),(-7,9),(6,9),(9,-6),(-7,-9)]:
        cap(x+dx,y+dy,A,side='B')
    cap(x-6,y+7,A,'4u7 10V',fp=C06,side='B')
    put('FB','600R 100MHz 500mA','Inductor_SMD:L_0603_1608Metric',x-9,y+4,[A,'VDDA'])
    cap(x-9,y+6,'VDDA');cap(x-9,y+8,'VDDA','1u 10V',fp=C06)
    put('Y','8MHz CL12p',CRYSTAL,x-11,y-1,u_pins('XI CASE XO CASE',['HSE_IN',G,'HSE_OUT',G]),height=1,
        note='18p per leg assumes 3p stray. Tune with installed crystal.')
    cap(x-13,y-1,'HSE_IN','18p C0G');cap(x-9,y-2,'HSE_OUT','18p C0G')
    for i,key in enumerate(['BOOT0','BOOT1','WDI','ARM_REQ','SW_RST_REQ_N','HOST_VBUS_OK','MII_CRS','MII_COL','MII_RX_ER']):
        r('10k' if i<5 else '100k',27+i*1.6,40,key,G,side='B',rot=90)
    for i,key in enumerate(['SYS_SCL','SYS_SDA','CARD_SCL','CARD_SDA','IRQ_N','REC_RX','NOR_CS_N','GUARD_CS_N','MCU_CS_N']):
        r('2k2' if i<4 else '10k',27+i*1.6,44,key,A,side='B',rot=90)
    r('22R',40,39,'FS_DP','USB_DP')
    r('22R',40,40.5,'FS_DM','USB_DM')
    r('1k',39,36,'LED_STATUS','LED_A')
    put('D','GREEN',LED,40,34,u_pins('K A',[G,'LED_A']))
    put('U','TPS3828-33DBVR',DBV,22,36,u_pins('RESET_N GND MR_N WDI VDD',['RESET_OK',G,'MR_N','WDI',A]),
        url=SCHEM+'tps3828.pdf',lcsc='C20032',note='Open-drain watchdog allows MCU or probe to assert NRST. Pulse WDI only from live control.')
    cap(22,34,A);r('10k',21,38,'MR_N',A)
    r('10k',21,39.5,'RESET_OK',A)
    for i,n in enumerate(['SWDIO','SWCLK','MR_N',A,G,'REC_TX','REC_RX','BOOT0','RESET_OK','MII_RX_ER']):
        test(c,'TP'+str(i+1),16+i*2.1,64,n,'Factory access')
    put,r,cap=block(c,31,'Recovery storage','B')
    put('U','W25Q64JVSSIQ','Package_SO:SOIC-8_5.3x5.3mm_P1.27mm',31,30,
        u_pins('CS_N DO WP_N GND DI CLK HOLD_N VCC',['NOR_CS_N','FLASH_MISO',A,G,'FLASH_MOSI','FLASH_SCK',A,A]),
        height=2.1,note='8 MiB SPI1, 1-1-1 mode only. Application backup and staging occupy separate sectors.')
    cap(34,27,A)
    put('U','24AA32A-I/SN',SO8,40,29,u_pins('A0 A1 A2 VSS SDA SCL WP VCC',[G,G,A,G,'SYS_SDA','SYS_SCL',A,A]),
        url='https://www.microchip.com/en-us/product/24aa32a',note='BID1 at 0x54, two-byte pointer. Write protect after factory programming.')
    cap(43,26,A)

def switching(c):
    put,r,cap=block(c,50,'Gigabit switch')
    x,y=54,48.6
    ground=[1,12,18,24,32,34,40,43,44,57,61,62,68,85,89,96,99,105,111,115,119,125]
    high=[11,17,21,33,41,42,59,65,66,67,82,90,102,116,128]
    low=[6,14,20,27,37,58,69,95,108,114,122]
    pins={j:('GND',G) for j in ground}
    supplies={11:'AVDDH',17:'AVDDH',21:'AVDDH',33:'AVDDH',41:'SVDDH',42:'DVDDIO_2',59:'DVDDIO_2',
       65:'HV_SWR',66:'HV_SWR',67:'DVDDIO',82:'AVDDH',90:'AVDDH',102:'AVDDH',116:'AVDDH',128:'AVDDH',
       6:'AVDDL',14:'AVDDL',20:'DVDDL',27:'AVDDL',37:'SVDDL',58:'DVDDL',69:'DVDDL',95:'AVDDL',108:'AVDDL',114:'PLLVDDL',122:'AVDDL'}
    for j in high+low:pins[j]=(supplies[j],W if j in high else V)
    for j,n in [(12,'AGND'),(34,'SGND'),(40,'SGND'),(61,'GND_SWR'),(62,'GND_SWR'),(115,'PLLGND')]:
        pins[j]=(n,G)
    for port,indices in enumerate(([91,93,97,100],[103,106,109,112],[117,120,123,126],[2,4,7,9],[22,25,28,30])):
        for lane,j in enumerate(indices):
            for i,pol in enumerate('PN'):
                label='P'+str(port)+'MDI'+'ABCD'[lane]+pol
                pins[j+i]=(label,label)
    for i,sig in enumerate(('RXD3','RXD2','RXD1','RXD0','RX_DV','RX_CLK','TX_CLK','TX_EN','TXD0','TXD1','TXD2','TXD3')):
        pins[45+i]=('M2P_'+sig,'GM_'+sig)
    for j,n in {15:'RTT1',16:'RTT2',35:'HSON',36:'HSOP',38:'HSIP',39:'HSIN',71:'GPIO40',72:'GPIO41',
                 77:'GPIO46',78:'GPIO49',80:'GPIO51'}.items():pins[j]=(n,None)
    for j,n in {13:'MDIREF',19:'SW_INT',60:'EN_SWR',63:'LX',64:'LX',70:'EEPROM_MOD',73:'EN_PWRLIGHT',
               74:'EN_SPIF',75:'DIS_8051',76:'DISAUTOLOAD',79:'EN_PHY',81:'SMI_SEL',83:'SW_XO',84:'SW_XI',
               86:'SW_RESET_N',87:'SW_SCK',88:'SW_SDA'}.items():pins[j]=(n,n)
    assert set(pins)==set(range(1,129)),set(range(1,129))-set(pins)
    put('U','RTL8367S-CG','Package_QFP:LQFP-128_14x14mm_P0.4mm',x,y,pins,
        lcsc='C2760849',url=SW_URL,height=1.6,
        note='EXT2 MII PHY. EN_PHY=0 on reset. SMI_SEL=1, no autoload, no 8051. Block and read back every port before enabling.')
    put('Y','25MHz CL16p',CRYSTAL,x+11,y-2,u_pins('XI CASE XO CASE',['SW_XI',G,'SW_XO',G]),height=1)
    cap(x+9,y-1,'SW_XI','27p C0G');cap(x+12,y-4,'SW_XO','27p C0G')
    r('2k49 1%',x-10,y-1,'MDIREF',G)
    r('4k7',x-9,y+4,'SW_INT',W)
    test(c,'TP31',x-9,y+6,'SW_INT','Gigabit switch')
    r('1k',x+6,y+10,'EN_SWR',W)
    for i,(n,h) in enumerate([('EEPROM_MOD',0),('EN_PWRLIGHT',0),('EN_SPIF',0),('DIS_8051',1),('DISAUTOLOAD',1),
        ('EN_PHY',0),('SMI_SEL',1),('SW_SCK',0),('SW_SDA',1),('SW_RESET_N',1)]):
        r('4k7',x+7-(i//5)*2.1,y+5-(i%5)*1.5,n,W if h else G,side='B')
    put,r,cap=block(c,80,'Switch supplies','B')
    for i in sorted(high+low):
        edge,ix=divmod(i-1,32);u=(ix-15.5)*.4
        dx,dy=[(-8,u),(u,8),(8,-u),(-u,-8)][edge]
        cap(x+dx,y+dy,W if i in high else V,rot=90 if edge in (1,3) else 0)
    for i,rail in enumerate([V,W,W]):cap(x-3+i*3,y,rail,'4u7 10V',fp=C06)
    put('L','2u2 3A','Inductor_SMD:L_Changjiang_FNR4020S',x+6.5,y+12,['LX',V],side='F',height=2.1)
    cap(x+2,y+11,V,'10u 10V X7R',fp=C08,side='F')
    cap(x+10,y+9,W,'10u 10V X7R',fp=C08,side='F')
    put,r,cap=block(c,115,'MII isolation','B')
    channels=[('SW_RELEASE','GM_'+n,'MII_'+n) for n in MII_RX+MII_TX]+[('SW_RELEASE','SW_SCK','SMI_CK'),('SW_RELEASE','SW_SDA','SMI_DA')]
    for i in range(4):
        put('U','TMUX1511PWR',PW14,37+8*i,56,protected_switch(channels[i*4:i*4+4],W),
            url=SCHEM+'tmux1511.pdf',note='Power-off isolation between AON and switched 3V3. Check clock eye and MCU initialization order.')
        cap(40+8*i,53,W)
    for i,n in enumerate(MII_TX):
        r('47k',44+i*1.5,60,'GM_'+n,G,rot=90)
    # SW_RESET_N follows a hardware AND; no unpowered high-side MCU drive.
    put('U','SN74LVC1G11DBVR',S6,62,42,
        u_pins('A GND B Y VCC C',['SW_RST_REQ_N',G,'RESET_OK','SW_RELEASE',W,'LOCAL_STOP_OK']),
        url=SCHEM+'sn74lvc1g11.pdf')
    r('47R',61,40,'SW_RELEASE','SW_RESET_N')
    cap(60,42,W)

def magnetics(c):
    for i,(x,y,rot) in enumerate([(52.2,30.75,180),(84,46.7,90),(84.1,66.2,0),(21.5,60.1,-90),(44.3,66.25,0)]):
        s=SIDES[i] if i<4 else 'P4'
        t='P'+str(i)+'MDI'
        pg='Isolation '+s
        put,r,cap=block(c,600+i*10,pg,'B')
        pin={}
        def coord(u,v):
            return {0:(x+u,y+v),180:(x-u,y-v),90:(x+v,y-u),-90:(x-v,y+u)}[rot]
        # H2424 pairs are independent. Reverse the winding order on the N/E
        # packages so board-global pad order always progresses A,B,C,D.
        for k,pair in enumerate('DCBA' if i<2 else 'ABCD'):
            for j,mark in enumerate(('CT','P','N')):
                pin[1+3*k+j]=('LINE_'+pair+mark,s+'_'+pair+mark)
                pin[24-3*k-j]=('PHY_'+pair+mark,t+pair+mark)
            u=-6.985+3.81*k
            cap(*coord(u,-7.2),t+pair+'CT','10n 16V X7R',rot=90+rot,
                note='PHY centre tap decoupling candidate. Verify voltage/current-mode PHY recommendation before enabling.')
            r('75R 1%',*coord(u,7.2),s+'_'+pair+'CT',s+'_CM',fp=R06,rot=90+rot)
        cap(*coord(0,4),s+'_CM','1n 2kV',fp='Capacitor_SMD:C_1812_4532Metric',rot=rot,
            note='Internal common-mode termination only. All modules share signal ground.')
        c.add('T'+str(i+1),'H2424-R','G1:H2424-R',x,y,pin,pg=pg,rot=rot,lcsc='C4154993',url=MAG_URL,height=6.2)


def sides(c):
    for i,side in enumerate(SIDES):
        put,r,cap=block(c,150+30*i,'Perimeter '+side,'B')
        def xy(x,y):
            for _ in range(i):x,y=106-y,x
            return (x,y)
        rot=-90*i
        n=side+'_'
        r('0R',*xy(67,10),n+'DET_RET',G,rot=rot)
        names='NC R RE_N DE D GND GND NC Y Z B A VCC VCC'
        put('U','THVD1452DR','Package_SO:SOIC-14_3.9x8.7mm_P1.27mm',*xy(53,14.3),
             u_pins(names,[None,n+'UART_RX',n+'RX_EN_N',n+'TX_EN',n+'UART_TX',G,G,None,
                           n+'TXP',n+'TXN',n+'RXN',n+'RXP',A,A]),rot=rot-90,
             height=1.75,lcsc='C1850237',url=SCHEM+'thvd1452.pdf',
             note='Full duplex, no shared bus. RX terminated at this end. First contact is always unpowered.')
        cap(*xy(57,11),A,rot=rot);cap(*xy(56.5,16),A,'1u 10V',fp=C06,rot=rot)
        r('120R 1%',*xy(51,10.6),n+'RXP',n+'RXN',fp=R06,rot=rot)
        for j,(key,default) in enumerate([('UART_TX',A),('UART_RX',A),('TX_EN',G),('RX_EN_N',A),('ISO',G)]):
            r('10k',*xy(46+j*2,20),n+key,default,rot=rot+90)
        # Sideband functions are direction-owned, never electrically tied between ports.
        channels=[]
        for j,sig in enumerate(['RUN_OK','HEALTH_OK','SYNC','TRIG','EVENT']):
            local=n+'IO_'+sig
            channels.append((n+'ISO',n+sig,local))
            r('22k',*xy(60+j*1.6,15),local,G,rot=rot+90)
        for j in range(2):
            put('U','TMUX1511PWR',PW14,*xy(63+j*8,19),protected_switch(channels[4*j:4*j+4],guard.IO),
                rot=rot,url=SCHEM+'tmux1511.pdf',note='SEL follows session, presence, tree and parent choice. No raw GPIO on the connector.')
            cap(*xy(65+j*8,22),guard.IO,rot=rot)
        # A1 / A0 order from INA226 Table 6-2. Main and AUX are signed from the module outwards.
        put,r,cap=block(c,700+10*i,'Current '+side,'B')
        straps=[G,A,'SYS_SDA','SYS_SCL']
        for j,(up,down) in enumerate([('MP','MAIN'),('APWR','AUX')]):
            v=2+i*2+j
            a1,a0=straps[v>>2],straps[v&3]
            x,y=32,16-j*6
            plus,minus,vm=[n+down+tag for tag in ('_KP','_KN','_VB')]
            put('U','INA226AIDGSR','Package_SO:MSOP-10_3x3mm_P0.5mm',*xy(x,y),
                u_pins('A1 A0 ALERT SDA SCL VS GND VBUS IN- IN+',[a1,a0,None,'SYS_SDA','SYS_SCL',A,G,vm,minus,plus]),
                rot=rot,lcsc='C49851',url=SCHEM+'ina226.pdf',
                note=f'0x{64+v:02X} {side} {down}. 20m shunt, 100uA LSB, CAL 0x0A00. Kelvin pair. Qualify negative kick at pins.')
            cap(*xy(x+3.7,y+1.1),A,rot=rot+90)
            # TI INA226 Fig. 6-3. VBUS has its own tap so input current cannot
            # create a phantom differential voltage in the shunt filter.
            r('10R 0.1%',*xy(x+5.4,y-1.5),n+up,plus,rot=rot)
            r('10R 0.1%',*xy(x+5.4,y),n+down,minus,rot=rot)
            r('100R 1%',*xy(x+5.4,y+1.5),n+down,vm,rot=rot)
            cap(*xy(x+3.6,y-1.5),plus,'100n 50V X7R',ret=minus,fp=C06,rot=rot+90)
            cap(*xy(x+7.4,y+1.4),vm,'10n 50V X7R',fp=C06,rot=rot+90)

def function_slot(c):
    put,r,cap=block(c,500,'F24 supplies')
    # ID supply is independent from the two controlled working rails.
    for j,(bus,out,en,limit) in enumerate([(A,'ID_3V3',A,'210k 1%'),(W,'F_MAIN_3V3','F3_ON','68k1 1%'),('SYS5','F_MAIN_5V','F5_ON','49k9 1%')]):
        x=43+j*6;y=24
        fault=['ID_FAULT_N','F3_FAULT_N','F5_FAULT_N'][j]
        put('U','TPS2553DBVR-1',S6,x,y,
           u_pins('IN GND EN FAULT_N ILIM OUT',[bus,G,en,fault,out+'_ILIM',out]),url=SCHEM+'tps2553.pdf',lcsc='C111738',
           note='Latch off. Output limits require resistor-tolerance, inrush and thermal tests. Never source a DUT from an ID pin.')
        r(limit,x+2.3,y,out+'_ILIM',G,rot=90)
        r('10k',x,y+2.4,fault,A)
        if j:r('10k',x,y+3.9,en,G)
        cap(x-2.2,y,bus,'1u 10V',fp=C06,rot=90)
        cap(x,y-2.6,out,'4u7 10V',fp=C06)
        if j:r('2k2',x+1.4,y+5.5,out,G)
    put,r,cap=block(c,525,'F24 data')
    # ID bus only. Work-domain pins sit behind switches on both base and card.
    # Gate SPI before releasing the slot RESET line. Clock and latch are damped at the source.
    for i,signal in enumerate(['SCK','MOSI','CS_N']):
        r('33R',41+i*2,28,'MCU_'+signal,'S_'+signal,rot=90)
    r('47k',50,28,'MCU_SCK',G);r('47k',52,28,'MCU_MOSI',G)
    r('47k',54,28,'MCU_MISO',G);r('47k',56,28,'HEALTH',G)
    r('47k',56,29.5,'EVENT',G)
    r('47k',58,29.5,'PERMIT',G);r('47k',60,29.5,'RESET_N',G)
    # Identity can be accessed even with the work rail off. An ID overcurrent blocks the bus.
    for i,k in enumerate(['SCL','SDA']):
        r('10k',37,22+i*1.5,'ID_CTL_'+k,'ID_3V3')
    channels=[('ID_FAULT_N','CARD_SCL','ID_CTL_SCL'),('ID_FAULT_N','CARD_SDA','ID_CTL_SDA'),
            ('SLOT_READY','LOCAL_FLEX0','FLEX0'),('SLOT_READY','LOCAL_FLEX1','FLEX1'),
            ('SLOT_READY','S_SCK','SPI_SCK'),('SLOT_READY','S_MOSI','SPI_MOSI'),
            ('SLOT_READY','MCU_MISO','SPI_MISO'),('SLOT_READY','S_CS_N','SPI_CS_N'),
            ('SLOT_READY','TIME_SYNC','SYNC'),('SLOT_READY','TIME_TRIG','TRIG'),
            ('SLOT_READY','LOCAL_EVENT','EVENT')]
    for i in range(3):
        put('U','TMUX1511PWR',PW14,46+i*8,34,protected_switch(channels[4*i:4*i+4]),url=SCHEM+'tmux1511.pdf')
        cap(49+i*8,31,A)
    r('47k',62,30,'LOCAL_EVENT',G)
    put,r,cap=block(c,550,'Hard inhibit')
    for j,(raw,sense) in enumerate([('ROOT_N','ROOT_SENSE_N'),('PD_OK','PD_SENSE')]):
        put('U','SN74LVC1G17DBVR',DBV,39+j*5,76,u_pins('NC A GND Y VCC',[None,raw,G,sense,A]),
            url=SCHEM+'sn74lvc1g17.pdf',note='Power-off tolerant Schmitt input.')
        cap(41+j*5,76,A,rot=90)
    r('47k',39,74,'STOP_OK',G)
    put('U','SN74LVC1G32DBVR',DBV,41,70,u_pins('A B GND Y VCC',['STOP_OK','ROOT_SENSE_N',G,'LOCAL_STOP_OK',A]),
        url=SCHEM+'sn74lvc1g32.pdf')
    cap(43.3,70,A,rot=90)
    for j,(a,b,d,n) in enumerate([('RESET_OK','LOCAL_STOP_OK','PWR_FAULT_N','BASE_OK'),
                                  ('F3_ON','HEALTH','BASE_OK','SLOT_READY'),
                                  ('SLOT_READY','RESET_REQ','MAIN_GOOD','RESET_N'),
                                  ('RESET_N','ARM_REQ','GUARD_PERMIT','PERMIT')]):
        x=45+j*4.8
        put('U','SN74LVC1G11DBVR',S6,x,39,u_pins('A GND B Y VCC C',[a,G,b,n,A,d]),url=SCHEM+'sn74lvc1g11.pdf')
        cap(x+2,39,A,rot=90)
    for j,n in enumerate(['GUARD_PERMIT','RESET_REQ']):
        r('10k',45+j*3,42,n,G)

def populate(c):
    controller(c)
    switching(c)
    magnetics(c)
    sides(c)
    function_slot(c)
    guard.populate(c)

