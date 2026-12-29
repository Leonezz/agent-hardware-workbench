"""IO-8 carrier. Passive BB400 is mechanically supported; jumpers make electrical connections.
The 0x50 identity always remains accessible. All other functions require local F_MAIN_3V3.
"""
from .common import GEO, SO8, PW14, PW16, PW20, PW24, LED, SOT, DBV, C06, R06, SCHEM, block, protected_switch, u_pins, v244, test

V='F_MAIN_3V3'
def populate(c):
    # Identification is a separate supply domain. NC address bits on 24LC02B tied to VSS.
    A,R,C=block(c,1,'Card identification','B')
    A('U','24LC02B-I/SN',SO8,33.8,19,u_pins('A0 A1 A2 VSS SDA SCL WP VCC',
        ['GND']*4+['ID_CTL_SDA','ID_CTL_SCL','ID_WP','ID_3V3']),url='https://www.microchip.com/en-us/product/24lc02b',note='Read-only 0x50 FID1. Strap TP8 low on the standalone factory fixture only.')
    C(36.3,22.4,'ID_3V3')
    R('10k',35,24,'ID_WP','ID_3V3')
    test(c,'TP8',32.5,24,'ID_WP','Card identification')
    A('U','TMUX1511PWR',PW14,72,20,protected_switch([
         ('CARD_OK','ID_CTL_SCL','IO_SCL'),('CARD_OK','ID_CTL_SDA','IO_SDA'),
         ('CARD_OK','IRQ_N','IO_INT_N')],vdd='ID_3V3'),url=SCHEM+'tmux1511.pdf')
    C(74.5,23.1,'ID_3V3')
    R('47k',72,16,'IO_SCL',V)
    R('47k',72,14.6,'IO_SDA',V)
    R('47k',71,14,'CARD_OK','GND')
    R('10k',73,17,'IO_INT_N',V)
    # Supervisor is powered by F_MAIN only. Its low output inhibits both open drain and the I2C path.
    A('U','TPS3809K33DBVR','Package_TO_SOT_SMD:SOT-23',78.2,23.2,
      u_pins('GND RESET_N VDD',['GND','CARD_OK',V]),url=SCHEM+'tps3809.pdf',note='120/200/280 ms delay. Wait for HEALTH, timeout >= 350 ms.')
    C(80.6,23.2,V,rot=90)
    R('1k',72,23,'CARD_OK','HEALTH')
    R('47k',66,14,'RESET_N','GND')
    R('47k',63,14,'PERMIT','GND')
    R('47k',60,14,'SPI_CS_N',V,note='Idle high on the switched rail. Hold LIVE_RST_N low until the bus is connected.')
    for i,n in enumerate(['F_MAIN_5V','SPI_MISO','SYNC','TRIG','EVENT','FLEX0','FLEX1']):
        test(c,'TP'+str(i+1),20+3*i,28,n,'Card identification')
    # 8 LED shift registers, initialized while blanked. First bit shifted ends at QH of the last chip.
    A,R,C=block(c,20,'Guide logic','B')
    A('U','SN74LVC1G08DBVR',DBV,48,26,u_pins('A B GND Y VCC',['RESET_N','CARD_OK','GND','LIVE_RST_N',V]),
      url=SCHEM+'sn74lvc1g08.pdf',note='Reset the I2C port and hold the LED shift register cleared until power and reset agree.')
    C(50.1,25.3,V,rot=90)
    A('U','SN74LVC1G74DCUR','Package_SO:VSSOP-8_2.3x2mm_P0.5mm',53,24.5,
      u_pins('CLK D Q_N GND Q CLR_N PRE_N VCC',['SPI_CS_N',V,'BLANK_N','GND',None,'LIVE_RST_N',V,V]),
      url=SCHEM+'sn74lvc1g74.pdf',note='Keep Q_N high until first rising latch edge after reset. First 64-bit frame must be zero.')
    C(55,26.5,V)
    R('10k',54,25,'BLANK_N',V)
    R('47k',55,28,'SPI_MOSI','GND')
    R('47k',58,28,'SPI_SCK','GND')
    C(60,25,V,'10u 10V',fp=C06)
    for reg in range(8):
        page='Guide back' if reg<4 else 'Guide front'
        put,rs,cap=block(c,100+reg*10,page,'B')
        x,y=((21+reg*21,35) if reg<4 else (21+(reg-4)*21,78))
        pin={8:('GND','GND'),16:('VCC',V),9:('QH_S','SER_'+str(reg+1) if reg!=7 else None),
             10:('SRCLR_N','LIVE_RST_N'),11:('SRCLK','SPI_SCK'),12:('RCLK','SPI_CS_N'),
             13:('OE_N','BLANK_N'),14:('SER','SPI_MOSI' if reg==0 else 'SER_'+str(reg))}
        for i,p in enumerate([15,1,2,3,4,5,6,7]):
            idx=reg*8+i
            bit='LED'+str(idx)
            pin[p]=('Q'+chr(65+i),bit if idx<60 else None)
            if idx>=60:continue
            row,col=divmod(idx,30)
            guides=GEO['io']['guide_leds']
            px,py=guides['first_x']+guides['pitch']*col,guides['rows_y'][row]
            rs('1k',px,py,bit,bit+'_A',rot=90)
            put('D','AMBER',LED,px,py,u_pins('K A',['GND',bit+'_A']),side='F',rot=90,fixed=True,height=.8,
                note='Column '+str(col+1)+' / '+('front' if row else 'back'))
        put('U','SN74LV595APWR',PW16,x,y,pin,rot=90,url=SCHEM+'sn74lv595a.pdf',note='Ioff. Latch on CS_N rising, 64 bits MSB first.')
        cap(x+4,y-3,V)
    # Open-drain test points; no VIO supply leaves the device. Safe-state gate uses direct PERMIT and PGOOD.
    put,rs,cap=block(c,40,'Sense and permit','B')
    pins={1:('INT_N','IO_INT_N'),2:('A1','GND'),3:('RESET_N','LIVE_RST_N'),12:('GND','GND'),
          21:('A0','GND'),22:('SCL','IO_SCL'),23:('SDA','IO_SDA'),24:('VCC',V)}
    for i in range(8):
        pins[i+4]=('P0_'+str(i),'READ'+str(i))
        pins[i+13]=('P1_'+str(i),'CMD'+str(i))
    put('U','TCA9539PWR',PW24,51,51,pins,url=SCHEM+'tca9539.pdf',note='0x74. P0 reads only. Initialize P1 latch low before setting P1 output.')
    cap(55,46,V)
    # SOT-23-6 3-input NAND G1. Never drive unless the module and hardware both allow.
    put('U','SN74LVC1G10DBVR','Package_TO_SOT_SMD:SOT-23-6',55,36,
        u_pins('A GND B Y VCC C',['CARD_OK','GND','RESET_N','DRV_OE_N',V,'PERMIT']),
        url=SCHEM+'sn74lvc1g10.pdf')
    rs('10k',57,38,'DRV_OE_N',V)
    cap(53,37,V)
    put('U','SN74LVC244APWR',PW20,61,50,v244(['CMD'+str(j) for j in range(8)],['GATE'+str(j) for j in range(8)],'DRV_OE_N'),
        url=SCHEM+'sn74lvc244a.pdf',note='Both banks disabled on STOP')
    cap(64,54,V)
    for i in range(4):
        lo,hi=str(2*i),str(2*i+1)
        put('U','SN74LVC2G17DBVR','Package_TO_SOT_SMD:SOT-23-6',20+i*20,30,
            u_pins('1A GND 2A 2Y VCC 1Y',['SENSE'+lo,'GND','SENSE'+hi,'READ'+hi,V,'READ'+lo]),
            url=SCHEM+'sn74lvc2g17.pdf',note='Schmitt receiver with Ioff. No galvanic isolation.')
        cap(22.4+i*20,30,V,rot=90)
    rail=['GND']+['D'+str(i) for i in range(8)]+['GND']
    c.add('J10','PROBE-8','G1:Socket_1x10',53,10.5,u_pins(rail,rail),pg='Probe header',fixed=True,height=11,
          note='2.54 mm vertical socket. D0-D7 3.3 V inputs or current-limited low. No DUT power.')
    for i in range(8):
        pg='Channels '+('0 to 3' if i<4 else '4 to 7')
        put,rs,cap=block(c,210+i*10,pg,'B')
        n=str(i);x=17+10*i
        rs('1k',x,13,'D'+n,'SENSE'+n)
        rs('330k',x,15,'SENSE'+n,'GND')
        rs('470R',x,17,'D'+n,'SINK'+n,fp=R06)
        rs('10k',x,22,'GATE'+n,'GND')
        rs('47k',x,24,'CMD'+n,'GND')
        put('Q','NX138AK',SOT,x,19.6,u_pins('G S D',['GATE'+n,'GND','SINK'+n]),url='https://assets.nexperia.com/documents/data-sheet/NX138AK.pdf',note='Gate low or floating releases. Max 3.3 V nominal DUT only.')
        put('D','PESD5V0U1UL','Diode_SMD:D_SOD-882',41.57+(i+1)*2.54,8.3,
            u_pins('K A',['D'+n,'GND']),rot=90,lcsc='C85401',url='https://assets.nexperia.com/documents/data-sheet/PESD5V0U1UL.pdf')

