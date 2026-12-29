"""G1 Core. All XY positions are in the shell frame, component side up.

JR28 and the four mounting holes are placed by common.connector(). The PD
front end, interlock and output supervisor run from the connector side of the
eFuse. SYS5 and AON3V3 are *returns* from the base. No returned supply, MCU
command or I2C transaction is a prerequisite for the first power-up.
"""
from .common import GEO, C06, R06, DBV, PW14, SO8, LED, SCHEM, block, test, u_pins
from .interface import JR28


G = 'GND'
PRE = 'PD_3V3'
AON = 'AON3V3'
RAW = 'PD_VBUS'
H33 = 'HUB_3V3'
H12 = 'HUB_1V2'
N33 = 'NIC_3V3'
N10 = 'NIC_1V0'
N5 = 'NIC_5V'
MECH = GEO['core']
QFN = 'Package_DFN_QFN:'
SOT6 = 'Package_TO_SOT_SMD:SOT-23-6'
C08 = 'Capacitor_SMD:C_0805_2012Metric'
C1210 = 'Capacitor_SMD:C_1210_3225Metric'
R12 = 'Resistor_SMD:R_1206_3216Metric'
R25 = 'Resistor_SMD:R_2512_6332Metric'
XTAL = 'Crystal:Crystal_SMD_3225-4Pin_3.2x2.5mm'
IND = 'Inductor_SMD:L_Changjiang_FNR3015S'
USON = 'Package_SON:USON-10_2.5x1.0mm_P0.5mm'
TYPEC = 'G1:ZDX-CFLS242JS05'
TYPEC_DOC = 'https://szzhaodaxin.com/assets/addons/cms/downloads2/ZDX-CFLS242JS05.pdf'
TYPEC_HOLD = ('HOLD fabrication. Confirm supplier continuity and orientation against the sample. '
              'Drawing labels A10/A11 inconsistently. USB Type-C receptacle A10=RX2-, A11=RX2+.')
LCSC_PDF = 'https://datasheet.lcsc.com/datasheet/pdf/'
ST_PDF = 'https://www.st.com/resource/en/datasheet/'
IND_DOC = LCSC_PDF + 'a0b12ba9dfe6b9e66b6bb852b7c71c03.pdf?productCode=C167747#page=5'
IND_NOTE = ('2.2 uH. HOLD procurement until suffix is confirmed. Manufacturer table p5 specifies '
            '2R2NT at +/-30 percent. The distributor labels its linked item 2R2MT.')


def _roles(*, inputs=(), outputs=(), io=(), od=(), sources=(), loads=()):
    """Give ERC the actual I/O directions and directly driven local rails.

    Returns from JR28, filtered supplies behind L1/L2, sense nodes and the
    parallel high-current pads of U10 remain passive at this sheet boundary.
    """
    roles = {}
    for name, pins in (('input', inputs), ('output', outputs), ('bidirectional', io),
                       ('open_collector', od), ('power_out', sources), ('power_in', loads)):
        for pin in pins:
            assert pin not in roles
            roles[pin] = name
    return roles


def _type_c(host):
    """Top view of the receptacle. Direction names are local to the port."""
    vbus = 'HOST_VBUS' if host else RAW
    cc = 'HOST_CC' if host else 'PD_CC'
    pins = {}
    for row, tx, rx in (('A', '1', '2'), ('B', '2', '1')):
        names = ['GND', 'TX'+tx+'+', 'TX'+tx+'-', 'VBUS', 'CC'+tx, 'D+', 'D-',
                 'SBU'+tx, 'VBUS', 'RX'+rx+'-', 'RX'+rx+'+', 'GND']
        nets = [G, 'HOST_TX'+tx+'P', 'HOST_TX'+tx+'N', vbus, cc+tx,
                'HOST_DP', 'HOST_DM', None, vbus, 'HOST_RX'+rx+'N', 'HOST_RX'+rx+'P', G]
        for n, (name, net) in enumerate(zip(names, nets), 1):
            if not host and n in (2, 3, 6, 7, 10, 11):
                net = None
            pins[row+str(n)] = (name, net)
    for n in range(1, 7):
        pins['S'+str(n)] = ('SHIELD', G)
    return pins


def _window(c, ref, pg, x, y, supply, source, out, lo, hi, resist, cap):
    # TPS3700 DDC. Separate attenuators leave both sense pins referenced to
    # GND if the source goes away. The wired-AND output has no VBUS pull-up.
    uv, ov = source+'_UV', source+'_OV'
    c.add(ref, 'TPS3700DDCR', 'Package_TO_SOT_SMD:TSOT-23-6', x, y,
          u_pins('OUTA GND INA+ INB- VDD OUTB', [out, G, uv, ov, supply, out]),
          pg=pg, height=1.1, url=SCHEM+'tps3700.pdf',
          roles=_roles(inputs=(3, 4), od=(1, 6), loads=(5,) if supply == PRE else ()),
          note='Open drains wired together. 400 mV rising input threshold, 5.5 mV typical hysteresis.')
    for dx, high, net in ((-1.65, lo, uv), (1.65, hi, ov)):
        resist(high+' 0.1%', x+dx, y+2.8, source, net, fp=R06)
        resist('10k 0.1%', x+dx, y+4.45, net, G, fp=R06)
    resist('4.7k', x, y-2.45, out, supply)
    cap(x+3.05, y, supply, rot=90)


def _buffer(c, ref, pg, x, y, supply, src, dst, cap):
    c.add(ref, 'SN74LVC1G17DBVR', DBV, x, y,
          u_pins('NC A GND Y VCC', [None, src, G, dst, supply]),
          pg=pg, height=1.45, url=SCHEM+'sn74lvc1g17.pdf',
          roles=_roles(inputs=(2,), outputs=(4,), loads=(5,) if supply == H33 else ()),
          note='Noninverting Schmitt input. Ioff isolates the source when VCC is absent.')
    cap(x+3.05, y-0.85, supply, rot=90)


def _uplink(c):
    pg = 'UPLINK'
    _, r, cap = block(c, 1, pg)
    c.add('J1', 'ZDX-CFLS242JS05', TYPEC, *MECH['usb']['host'], _type_c(True),
          pg=pg, height=MECH['usb']['body'][2], fixed=True, url=TYPEC_DOC,
          note='HOST. Self-powered UFP, 5 Gb/s, VBUS sense only. '+TYPEC_HOLD)
    # DQA NC pads are isolated inside the package. TI allows the PCB traces
    # to pass across them. Each path MUST be routed straight through in copper.
    for ref, x, y, angle, part, nets in (
            ('D5', 24, 16.8, 90, 'TPD4E02B04', ['HOST_TX1P', 'HOST_TX1N', 'HOST_RX2N', 'HOST_RX2P']),
            ('D6', 24, 25.35, -90, 'TPD4E02B04', ['HOST_TX2P', 'HOST_TX2N', 'HOST_RX1N', 'HOST_RX1P']),
            ('D7', 27.4, 16.8, 90, 'TPD4E05U06', ['HOST_DP', 'HOST_DM', 'HOST_CC1', 'HOST_CC2'])):
        a, b, d, e = nets
        c.add(ref, part+'DQAR', USON, x, y,
              u_pins('IO1 IO2 GND IO3 IO4 NC_ROUTE NC_ROUTE GND NC_ROUTE NC_ROUTE',
                     [a, b, G, d, e, e, d, G, b, a]),
              pg=pg, rot=angle, height=0.55, url=SCHEM+part.lower()+'.pdf',
              note='Route 1-10, 2-9, 4-7 and 5-6 as short straight tracks. NC pads have no internal link.')
    c.add('D8', 'TPD1E10B06DYAR', 'Diode_SMD:D_SOD-523', 28.4, 25.35,
          u_pins('IO1 IO2', ['HOST_VBUS', G]), pg=pg, height=0.77, url=SCHEM+'tpd1e10b06.pdf')
    r('5.1k 1%', 29.65, 16.8, 'HOST_CC1', G, rot=90)
    r('5.1k 1%', 31.15, 16.8, 'HOST_CC2', G, rot=90)
    cap(32.05, 25.35, 'HOST_VBUS', '100n 16V')
    r('100k', 32.05, 24.05, 'HOST_VBUS', G)
    _window(c, 'U5', pg, 36.5, 20, AON, 'HOST_VBUS', 'HOST_VBUS_OK', '90.9k', '130k', r, cap)
    r('100k', 36.5, 16.2, 'HOST_VBUS_OK', G)
    _buffer(c, 'U6', pg, 36.5, 28.5, H33, 'HOST_VBUS_OK', 'HUB_RESET_N', cap)
    # One AC coupling capacitor at each transmitter. The host is responsible
    # for AC coupling its own transmitters on RX1 and RX2.
    for lane, px, py, angle in (('1', 16.2, 36.3, 180), ('2', 18.45, 30.45, 90)):
        for j, sign in enumerate('PN'):
            suffix = lane+sign
            cap(px+j*(angle == 90)*1.18, py+j*(angle == 180)*1.2,
                'HUB_TX'+suffix, '100n 10V X7R', ret='HOST_TX'+suffix, rot=angle)


def _hub(c):
    pg = 'USB HUB'
    _, r, cap = block(c, 21, pg)
    # CH634DS1 V2.0, Fig. 3 (X), Tables 4-4 and 5-3, WCH example on p30.
    # TXA/TXB and RXA/RXB denote physical wires. In the example the Type-A
    # P3 wiring is B=positive while the swapped P1 UFP uses A=positive.
    pins = u_pins(
        'P4_SS_TXB P4_SS_TXA P4_VDD12 P4_SS_RXB P4_SS_RXA P4_HS_DP P4_HS_DM '
        'P3_HS_DP P3_HS_DM P3_SS_TXB P3_SS_TXA P3_VDD12 P3_SS_RXB P3_SS_RXA '
        'P2_SS_TXB P2_SS_TXA P2_VDD12 P2_SS_RXB P2_SS_RXA P2C_SS_RXA P2C_SS_RXB '
        'P2_VDD12 P2C_SS_TXA P2C_SS_TXB P2_HS_DP P2_HS_DM '
        'OVCUR1_N PWREN1_N OVCUR2_N PWREN2_N OVCUR3_N/GANG_EN_N PWREN3_N '
        'OVCUR4_N/GANG_EN_N PWREN4_N VDD33 VDD5 VSW NC P2_CC2 P2_CC1 '
        'P1_CC2 P1_CC1 DVDD12 SUSP/PDHUB_N SMBCLK/EXCH_N RESET_N XO XI SMBDAT/SDA '
        'P1C_SS_TXB P1C_SS_TXA P1_VDD12 P1C_SS_RXB P1C_SS_RXA P1_SS_RXA P1_SS_RXB '
        'P1_VDD12 P1_SS_TXA P1_SS_TXB P1_HS_DP P1_HS_DM UP_HS_DP UP_HS_DM '
        'UP_SS_TXB UP_SS_TXA UP_VDD12 UP_SS_RXB UP_SS_RXA',
        [None, None, H12, None, None, 'HUB_FS_DP', 'HUB_FS_DM',
         'NIC_DP', 'NIC_DM', 'HUB_P3_TXP', 'HUB_P3_TXN', H12, 'HUB_P3_RXP', 'HUB_P3_RXN',
         None, None, H12, None, None, None, None, H12, None, None, None, None,
         'P1_OC_N', None, 'P2_OC_N', None, 'NIC_OC_N', 'NIC_EN_N', 'P4_OC_N', 'FS_OE_N',
         H33, 'SYS5', 'HUB_SW', None, None, None,
         'HOST_CC2', 'HOST_CC1', H12, None, 'HUB_EXCH_N', 'HUB_RESET_N', 'HUB_XO', 'HUB_XI',
         'HUB_SMBDAT', 'HUB_TX2N', 'HUB_TX2P', H12, 'HOST_RX2N', 'HOST_RX2P',
         'HOST_RX1P', 'HOST_RX1N', H12, 'HUB_TX1P', 'HUB_TX1N', 'HOST_DP', 'HOST_DM',
         None, None, None, None, H12, None, None])
    pins[0] = ('EP_GND', G)
    c.add('U1', 'CH634X', 'G1:CH634X_QFN68_EP5.6', 24, 37.5, pins, pg=pg, height=0.90,
          lcsc='C48985831', url=LCSC_PDF+'b65412d087152bea9fc7d3ccccc3b5bf.pdf?productCode=C48985831',
          roles=_roles(inputs=(4, 5, 13, 14, 18, 19, 20, 21, 27, 29, 31, 33, 45, 46, 48, 53, 54, 55, 56, 67, 68),
                       outputs=(1, 2, 10, 11, 15, 16, 23, 24, 28, 30, 32, 34, 47, 50, 51, 58, 59, 64, 65),
                       io=(6, 7, 8, 9, 25, 26, 39, 40, 41, 42, 44, 49, 60, 61, 62, 63), sources=(35, 37)),
          note='Self-powered mode 1. PDHUB# open, SMBDAT=EXCH#=0. P1 becomes UFP, P3=NIC, P4=MCU. '
               'HOLD fabrication pending stencil, thermal via and EP review against WCH p28 and assembly process.')
    r('0R', 21.8, 31.85, 'HUB_SMBDAT', G)
    r('0R', 25.2, 31.85, 'HUB_EXCH_N', G)
    for net, y in (('P1_OC_N', 38.55), ('P2_OC_N', 37.3), ('P4_OC_N', 35.0), ('FS_OE_N', 33.75)):
        r('47k' if net == 'FS_OE_N' else '10k', 30.5, y, net, H33)
    c.add('Y1', 'SX32Y024000BC1T', XTAL, 23.6, 28.6,
          u_pins('XI CASE XO CASE', ['HUB_XI', G, 'HUB_XO', G]), pg=pg, height=0.8,
          lcsc='C271629', url=LCSC_PDF+'17defdf15a8146c0da35e5407ee37301.pdf?productCode=C271629',
          note='24 MHz, CL=12 pF. 20 pF pair assumes 2 pF stray, tune with assembled board.')
    cap(20.85, 28.6, 'HUB_XI', '20p C0G', rot=90)
    cap(26.4, 28.6, 'HUB_XO', '20p C0G', rot=90)
    c.add('L1', 'FNR3015S2R2NT', IND, 29.1, 29.1, ['HUB_SW', H12],
          pg=pg, height=1.5, url=IND_DOC, note='Place pad 1 at VSW and minimize SW copper. '+IND_NOTE)
    for y in (27.05, 28.8):
        cap(32.65, y, H12, '10u 6.3V X5R', fp=C06)
    for x, y, rail, value in ((26.75, 31.65, 'SYS5', '10u 10V X5R'),
                              (26.75, 33.5, 'SYS5', '1u 10V X7R'),
                              (30.1, 31.65, H33, '10u 6.3V X5R')):
        cap(x, y, rail, value, fp=C06, side='B')
    cap(28.85, 33.5, H33, side='B', rot=90)
    # One local bypass at every 1.2 V pin, including unused PHY blocks.
    for pin, x, y in ((3, 21.6, 42.2), (12, 25.2, 42.2), (17, 27.35, 42.2),
                      (22, 28.95, 39.15), (43, 23.95, 32.7), (52, 19.1, 34.25),
                      (57, 19.1, 36.3), (66, 19.1, 39.95)):
        cap(x, y, H12, side='B', note='U1 pin '+str(pin))
    for j, sign in enumerate('PN'):
        cap(24.8+1.2*j, 44.15, 'HUB_P3_TX'+sign, '100n 10V X7R', ret='NIC_RX'+sign, rot=-90)
    c.add('U4', 'TS3USB221ARSER', QFN+'Texas_UQFN-10_1.5x2mm_P0.5mm', 21, 47.4,
          u_pins('1D+ 1D- 2D+ 2D- GND OE_N D- D+ S VCC',
                 ['USB_DP', 'USB_DM', None, None, G, 'FS_OE_N', 'HUB_FS_DM', 'HUB_FS_DP', G, H33]),
          pg=pg, rot=90, height=0.6, url=SCHEM+'ts3usb221a.pdf',
          roles=_roles(inputs=(6, 9), io=(1, 2, 3, 4, 7, 8), loads=(10,)),
          note='P4 port power gates data only. S=0 selects JR28. The base MCU stays locally powered.')
    cap(18.75, 47.4, H33, rot=90)


def _ethernet(c):
    pg = 'USB ETHERNET'
    _, r, cap = block(c, 41, pg)
    c.add('U3', 'TPS2552DBVR', SOT6, 34.5, 42.2,
          u_pins('IN GND EN_N FAULT_N ILIM OUT',
                 ['SYS5', G, 'NIC_EN_N', 'NIC_OC_N', 'NIC_ILIM', N5]),
          pg=pg, height=1.45, url=SCHEM+'tps2552.pdf',
          roles=_roles(inputs=(3,), od=(4,), sources=(6,)),
          note='P3 power. nFAULT reports to OVCUR3#. 49.9k sets 520 mA typical. Verify startup inrush.')
    r('10k', 34.25, 39.7, 'NIC_OC_N', H33)
    r('47k', 34.25, 38.4, 'NIC_EN_N', H33)
    r('49.9k 1%', 37.5, 42.2, 'NIC_ILIM', G, rot=90)
    cap(31.55, 41.25, 'SYS5', rot=90)
    cap(30, 41.25, 'SYS5', '4.7u 10V X5R', fp=C06, rot=90)
    # Realtek RTL8153B-VB-CG Rev 1.4 Fig 1, §§5, 6.14 and 6.15.
    # 40-pin reference circuit V1.08 sheets 2/3/7: SWR, no EEPROM, 25 MHz.
    c.add('U2', 'RTL8153B-VB-CG', QFN+'QFN-40-1EP_5x5mm_P0.4mm_EP3.6x3.6mm',
          27, 52.2, u_pins(
              'MDIP0 MDIN0 AVDD10 MDIP1 MDIN1 MDIP2 MDIN2 AVDD10 MDIP3 MDIN3 '
              'AVDD33 U3SSTXN U3SSTXP U3VDD10 U3SSRXN U3SSRXP U2DM U2DP U2VDD10 AVDD33 '
              'VDD5 DVDD10_UPS DVDD33 EEDO/LED2 EEDI/ENSWREG VDDREG33 VDDREG5 REGOUT GND '
              'EESK/LED1 EECS LED0 DVDD33 DVDD10 CKXTAL1 CKXTAL2 AVDD10 RSET AVDD33 AVDD33 EP_GND',
              ['MDI_AP', 'MDI_AN', N10, 'MDI_BP', 'MDI_BN', 'MDI_CP', 'MDI_CN', N10, 'MDI_DP', 'MDI_DN',
               N33, 'NIC_TXN', 'NIC_TXP', N10, 'NIC_RXN', 'NIC_RXP', 'NIC_DM', 'NIC_DP', N10, N33,
               N5, 'NIC_1V0_UPS', N33, None, 'NIC_ENSWR', N33, N5, 'NIC_SW', G, 'NIC_EESK', 'NIC_EECS',
               None, N33, N10, 'NIC_XI', 'NIC_XO', N10, 'NIC_RSET', N33, N33, G]),
          pg=pg, rot=180, height=0.9, lcsc='C2802072',
          url=LCSC_PDF+'1414a638ec61e4d403fce56e2a47830a.pdf?productCode=C2802072',
          roles=_roles(inputs=(15, 16, 35), outputs=(12, 13, 30, 31, 32, 36),
                       io=(1, 2, 4, 5, 6, 7, 9, 10, 17, 18, 24, 25),
                       sources=(20, 22, 28), loads=(11, 21, 23, 26, 27, 33, 39, 40)),
          note='Internal SWR and 3.3 V LDO for NIC only. DVDD10_UPS isolated. No EEPROM. '
               'HOLD release until unique MAC and Realtek OTP defaults are verified.')
    for j, sign in enumerate('PN'):
        cap(27.2+1.2*j, 45.8, 'NIC_TX'+sign, '100n 10V X7R', ret='HUB_P3_RX'+sign, rot=90)
    r('10k', 21.4, 51.28, 'NIC_ENSWR', N33, rot=90)
    r('2.49k 1%', 29.85, 56.6, 'NIC_RSET', G, rot=90)
    c.add('L2', 'FNR3015S2R2NT', IND, 20, 54.3, ['NIC_SW', N10], pg=pg, rot=180,
          height=1.5, url=IND_DOC, note='Keep the loop from pin 28 to pad 1 short. Filtered side feeds 1 V. '+IND_NOTE)
    cap(17, 54.3, N10, '4.7u 6.3V X5R', fp=C06, rot=90)
    cap(15.45, 54.3, N10, rot=90)
    # Parallel reservoir caps, then local HF caps at the individual pins.
    for pin, rail, value, x, y in (
            (21, N5, '10u 10V', 20, 50.25), (27, N5, '10u 10V', 20, 54.5),
            (26, N33, '4.7u 6.3V', 16.8, 50.25), (20, N33, '4.7u 6.3V', 25.2, 46.5),
            (22, 'NIC_1V0_UPS', '1u 6.3V', 20, 51.95)):
        cap(x, y, rail, value+' X5R', fp=C06, side='B', note='U2 pin '+str(pin))
    for pin, rail, x, y in (
            (3, N10, 30.65, 53.5), (8, N10, 30.65, 51.05), (11, N33, 29.55, 48.8),
            (14, N10, 28, 48.8), (19, N10, 26.5, 48.8), (20, N33, 25, 48.8),
            (21, N5, 23.7, 49.92), (22, 'NIC_1V0_UPS', 22.4, 50.32),
            (23, N33, 24.95, 50.95), (26, N33, 22.55, 52.88), (27, N5, 23.88, 53.28),
            (33, N33, 24.98, 55.95), (34, N10, 26.35, 56.0), (37, N10, 27.65, 56.0),
            (39, N33, 28.95, 56.0), (40, N33, 32.85, 53.5)):
        cap(x, y, rail, '1u 6.3V' if pin in (11, 14, 40) else '100n 10V',
            side='B', rot=90 if pin in (11, 14, 19, 20, 21, 22, 23) else
            -90 if pin in (26, 27, 33, 34, 37, 39) else 0, note='U2 pin '+str(pin))
    c.add('Y2', '7M25000024', XTAL, 26.55, 58.1,
          u_pins('XI CASE XO CASE', ['NIC_XI', G, 'NIC_XO', G]), pg=pg, height=0.8,
          lcsc='C331587', url=LCSC_PDF+'e2a2de667410ebc7685c5f6604e864f1.pdf?productCode=C331587',
          note='25 MHz, CL=16 pF. 27 pF pair assumes 2.5 pF stray, tune after measuring frequency.')
    cap(23.8, 58.1, 'NIC_XI', '27p C0G', rot=90)
    cap(29.85, 58.95, 'NIC_XO', '27p C0G', rot=90)
    for i, net in enumerate(('NIC_ENSWR', 'NIC_EESK', 'NIC_EECS'), 1):
        test(c, 'TP'+str(i), 18.75+i*2.54, 58.4, net, pg)


def _magnetics(c):
    pg = 'GIGABIT MDI'
    _, r, cap = block(c, 71, pg)
    # C4154993 schematic, not a generic magnetics symbol. Cable CMC is on
    # 1..12. The PHY side is 24..13. Never short the four PHY center taps.
    pins = {}
    for i, pair in enumerate('ABCD'):
        cable = 'P4_'+pair
        phy = 'MDI_'+pair
        for j, suffix in enumerate(('CT', 'P', 'N')):
            pins[1+3*i+j] = ('LINE_'+pair+suffix, cable+suffix)
            pins[24-3*i-j] = ('PHY_'+pair+suffix, phy+suffix)
        cap(57.115+3.81*i, 63.05, phy+'CT', '10n 16V X7R', rot=90)
        r('75R 1%', 57.115+3.81*i, 78.6, cable+'CT', 'P4_CM', side='B', fp=R06, rot=90)
    c.add('T1', 'H2424-R', 'G1:H2424-R', 64.1, 73.1, pins, pg=pg, height=6.2,
          lcsc='C4154993', url=LCSC_PDF+'5dc09d0914f0c190c7f0f93f8efaf8a8.pdf?productCode=C4154993',
          note='P4 cable side on JR28. Pin order CT,+,- on each winding. Internal link to second transformer. '
               'Grounds are shared across the mezzanine, no system galvanic isolation claim.')
    cap(62.8, 73.4, 'P4_CM', '1n 2kV', side='B', fp='Capacitor_SMD:C_1812_4532Metric',
        note='Common-mode termination to PCB ground. Validate return current and EMI on the complete stack.')


def _pd_sink(c):
    pg = 'PD SINK'
    _, r, cap = block(c, 81, pg)
    c.add('J2', 'ZDX-CFLS242JS05', TYPEC, *MECH['usb']['power'], _type_c(False),
          pg=pg, height=MECH['usb']['body'][2], fixed=True, url=TYPEC_DOC,
          note='POWER. CC and VBUS only. Drawing specifies 5 A. Verify continuous 20 V / 3 A operation. '+TYPEC_HOLD)
    c.add('D9', 'ESDA25W', 'Package_TO_SOT_SMD:SOT-323_SC-70', 43.1, 21,
          u_pins('IO1 IO2 GND', ['PD_CC1', 'PD_CC2', G]), pg=pg, height=1.1,
          url=ST_PDF+'esdaxxxwx.pdf', note='CC1 and CC2 protection per STUSB4500 Fig 9.')
    c.add('D10', 'TVS2200DRVR', 'Package_SON:WSON-6-1EP_2x2mm_P0.65mm_EP1x1.6mm', 52.4, 25.9,
          u_pins('GND GND GND IN IN IN EP_GND', [G, G, G, RAW, RAW, RAW, G]), pg=pg, height=0.8,
          url=SCHEM+'tvs2200.pdf', rot=90,
          note='22 V VRWM. HOLD surge qualification. Clamp can reach 28.4 V at 40 A, above 28 V absolute '
               'maximum of downstream ICs. Measure at their pins for the required cable and stress envelope.')
    c.add('D11', 'PMEG4010CEH', 'Diode_SMD:D_SOD-123F', 46.2, 16.65,
          u_pins('K A', ['ST_VDD', RAW]), pg=pg, height=1.2,
          url='https://assets.nexperia.com/documents/data-sheet/PMEG4010CEH.pdf',
          note='40 V Schottky. Isolate the STUSB4500 local hold-up during source discharge.')
    c.add('U7', 'STUSB4500QTR', QFN+'QFN-24-1EP_4x4mm_P0.5mm_EP2.7x2.7mm', 45.1, 30,
          u_pins('CC1DB CC1 NC CC2 CC2DB RESET SCL SDA DISCH GND ATTACH_N ADDR0 ADDR1 '
                 'POWER_OK3_N GPIO VBUS_EN_SNK_N A_B_SIDE VBUS_VS_DISCH ALERT_N POWER_OK2_N '
                 'VREG_1V2 VSYS VREG_2V7 VDD EP_GND',
                 ['PD_CC1', 'PD_CC1', None, 'PD_CC2', 'PD_CC2', 'ST_RESET', 'SYS_SCL', 'SYS_SDA',
                  'ST_DISCH', G, None, G, G, None, None, 'ST_SINK_N', None, 'ST_VS', 'ST_ALERT_N',
                  'ST_PDO2_N', 'ST_1V2', G, 'ST_2V7', 'ST_VDD', G]),
          pg=pg, height=1.0, lcsc='C2678061', url=ST_PDF+'stusb4500.pdf',
          roles=_roles(inputs=(6, 7, 12, 13), io=(1, 2, 4, 5, 8),
                       od=(9, 11, 14, 15, 16, 17, 19, 20), sources=(21, 23)),
          note='0x28. HOLD until NVM programmed and read back. Two sink PDOs, 5 V / 0.5 A and 20 V / 3 A '
               '(V2=400, I1=1, I2=11). POWER_ONLY_ABOVE_5V=1, POWER_OK_CFG=10b, REQ_SRC_CURRENT=0. '
               'Keep discharge enabled. Factory profile is unsuitable. Verify ST Fig 12 land/stencil before fab. '
               'VDD only. Apply 5 V at J2 before driving the fixture I2C bus. An unpowered U7 holds SCL/SDA low.')
    # Both dead-battery pins are wired to the respective CC contact. There
    # must be no discrete Rd here. DS12499 Rev 8 §6.1.1 and Fig 9 specify
    # VDD-only power with VSYS grounded for input voltage monitoring.
    cap(42.25, 25.6, 'ST_VDD', '1u 50V X7R', fp=C08)
    cap(44.95, 25.6, 'ST_2V7', '1u 10V X7R', rot=90, fp=C06)
    cap(48.25, 25.6, 'ST_1V2', '1u 10V X7R', rot=90, fp=C06)
    cap(46.6, 25.6, PRE, '1u 10V X7R', rot=90, fp=C06, note='Local reserve for the PD logic pull-ups.')
    r('10k', 41.2, 31.5, 'ST_RESET', G)
    for net, x in (('ST_PDO2_N', 44.25), ('ST_SINK_N', 46.55), ('ST_ALERT_N', 48.85)):
        r('22k', x, 29.5, net, PRE, side='B')
    r('1k 1W pulse', 48.7, 15.7, RAW, 'ST_VS', fp=R25, side='B',
      note='Receptacle voltage sense and discharge. Approx 20 mA at 20 V, keep below 50 mA.')
    r('1k 1W pulse', 45.1, 34.9, 'ROOT20', 'ST_DISCH', fp=R25,
      note='System-side discharge. Check full-stack decay for hard reset and PD detach.')
    # Bench pads are on the Core underside. Program off-stack at 5 V VBUS,
    # supply the fixture AON rail before asserting SCL, use fixture pull-ups.
    for i, net in enumerate((G, AON, 'SYS_SCL', 'SYS_SDA', 'ST_RESET', 'ST_ALERT_N', PRE)):
        test(c, 'TP'+str(10+i), 38+2.54*i, 12, net, pg)
    c.add('U8', 'TPS7B6933QDBVRQ1', DBV, 59, 13,
          u_pins('IN NC GND GND OUT', [RAW, None, G, G, PRE]), pg=pg, height=1.45,
          roles=_roles(sources=(5,)),
          url=SCHEM+'tps7b69-q1.pdf', note='Independent 3.3 V for PD logic. Upstream of eFuse. Do not feed AON.')
    cap(55.65, 13, RAW, '220n 50V X7R', fp=C06, rot=90)
    cap(62.45, 13, PRE, '10u 10V X5R', fp=C08, rot=90, note='Ensure >=2.2 uF effective over bias and temperature.')
    _window(c, 'U9', pg, 65, 23, PRE, RAW, 'PD_WINDOW', '442k', '536k', r, cap)


def _protection(c):
    pg = 'ROOT PROTECTION'
    _, r, cap = block(c, 101, pg)
    c.add('U10', 'LS2406ERQ23', 'G1:LS2406ERQ23', 54.25, 30.1,
          u_pins('NOSS DISCI DISCO EN NC IN MOUT OUT FLTB SS ILIM VLIM GND OUT MOUT IN',
                 [G, G, G, 'EFUSE_EN', None, RAW, 'PD_MOUT', 'FUSED20', 'FUSE_FLT_N',
                  'EFUSE_SS', 'EFUSE_ILIM', 'EFUSE_VLIM', G, 'FUSED20', 'PD_MOUT', RAW]),
          pg=pg, height=0.8, lcsc='C5355481',
          roles=_roles(inputs=(1, 2, 3, 4), od=(9,)),
          url='https://www.littelfuse.com/assetdocs/littelfuse-protection-ic-ls2406erq23-datasheet?assetguid=9243fffc-f882-4c2c-9691-22b03ef6767c',
          note='Back-to-back switch. 2.68 A, 21.84 V and 16.7 ms are nominal only. HOLD for thermal, trip, '
               'controlled turn-on and inrush tests. Recheck the 36 W G1 budget at low line and minimum trip current. '
               'No auxiliary loads on unprotected MOUT. Land pattern per p14.')
    r('1k', 51.05, 31.35, 'RUN_LATCH', 'EFUSE_EN')
    r('47k', 51.05, 30.05, 'EFUSE_EN', G)
    r('10k', 57.55, 32, 'FUSE_FLT_N', PRE, side='B')
    # ILIM must never be shorted directly to ground. Split per the pin table.
    r('5.23k 0.1%', 57.85, 29.95, 'EFUSE_ILIM', 'ILIM_MID', fp=R06)
    r('5.23k 0.1%', 61.05, 29.95, 'ILIM_MID', G, fp=R06)
    r('182k 1%', 57.85, 28.25, 'EFUSE_VLIM', G, fp=R06)
    cap(57.55, 31.45, 'EFUSE_SS', '100n 16V X7R')
    # Nominal VBUS capacitance before the switch is 8.12 uF, including
    # 1 uF behind D11. Require a DC-bias curve for the 6.8 uF reservoir.
    cap(57.25, 25.7, RAW, '6.8u 50V X7R', fp=C1210,
        note='HOLD selection. Verify >=4.7 uF effective at 20 V and total VBUS <=10 uF at attach.')
    cap(50.75, 28.65, RAW, '100n 50V X7R', fp=C06)
    cap(54.25, 30.1, 'PD_MOUT', '100n 50V X7R', fp=C06, side='B', rot=90)
    cap(56.35, 33.35, 'FUSED20', '100n 50V X7R', fp=C06)
    cap(60.55, 34, 'FUSED20', '10u 50V X7R', fp=C1210, note='Verify >=4.7 uF effective at operating voltage.')
    c.add('D12', 'STPS340U', 'Diode_SMD:D_SMB', 58.85, 38.35,
          u_pins('K A', ['FUSED20', G]), pg=pg, height=2.45, url=ST_PDF+'stps340.pdf',
          note='40 V Schottky. Clamp negative OUT transients at cutoff. Short return to power ground.')
    r('10k 0.25W', 58.5, 42.6, 'ROOT20', G, fp=R12,
      note='Passive bleeder even with no PD supply. Not an instantaneous discharge.')
    # Board-independent power-on reset, then a separate load-side supervisor.
    # The latter is advisory to the base, never fed back into the enable path.
    for ref, model, x, y, sense, mr, out in (
            ('U11', 'G33', 68.5, 13, PRE, PRE, 'PD_POR_N'),
            ('U12', 'G01', 66.5, 39, 'ROOT_SENSE', 'RUN_LATCH', 'ROOT_STABLE')):
        c.add(ref, 'TPS3808'+model+'DBVR', SOT6, x, y,
              u_pins('RESET_N GND MR_N CT SENSE VDD', [out, G, mr, None, sense, PRE]),
              pg=pg, height=1.45, url=SCHEM+'tps3808.pdf',
              roles=_roles(inputs=(3, 5), od=(1,), loads=(6,)),
              note='CT open for nominal 20 ms release delay. '+(
                   '3.07 V falling threshold on independent rail.' if model == 'G33'
                   else 'Monitor ROOT20 on the load side of the shunt, approx. 17.9 V falling threshold.'))
        r('10k', x-3, y, out, PRE, rot=90)
        cap(x+3, y-0.95, PRE, rot=90)
    r('432k 0.1%', 67.55, 41.75, 'ROOT20', 'ROOT_SENSE', fp=R06)
    r('10k 0.1%', 67.55, 43.45, 'ROOT_SENSE', G, fp=R06)
    for i, net in enumerate((RAW, 'FUSED20', 'ROOT20', 'PD_WINDOW', 'FUSE_FLT_N', 'ROOT_STABLE')):
        test(c, 'TP'+str(20+i), 57+2.54*i, 36.2, net, pg)


def _interlock(c):
    pg = 'START AND STOP'
    _, r, cap = block(c, 121, pg)
    # The button's fixed 1-2 strap closes the permit loop. Pressing it joins
    # the loop to 3-4 (GND). A missing switch leaves STOP_LOOP pulled low.
    c.add('SW1', 'TS-1103S-C-K', 'G1:TS-1103S-C-K', *MECH['stop']['center'],
          u_pins('COMMON_A COMMON_A COMMON_B COMMON_B', ['STOP_FEED', 'STOP_LOOP', G, G]),
          pg=pg, height=MECH['stop']['total_h'], fixed=True, lcsc='C2940638',
          url=LCSC_PDF+'951dfb9e3f970d388791a7fd4622da3e.pdf?productCode=C2940638',
          note='Operational stop without safety certification. HOLD until 1-2 continuity, actuator tolerances and '
               'mechanical overtravel limit are checked with production samples.')
    r('1k', 70.2, 18.5, PRE, 'STOP_FEED', fp=R06, rot=90)
    r('10k', 91.7, 18.5, 'STOP_LOOP', G, rot=90)
    # The AND input is true only for an explicit PDO2 contract AND a live
    # ST power-path permission. The default ST profile can never qualify:
    # its PDO2 is 15 V and its 20 V contract asserts only POWER_OK3#.
    c.add('U13', 'SN74HCS02PWR', PW14, 73, 33,
          u_pins('1Y 1A 1B 2Y 2A 2B GND 3A 3B 3Y 4A 4B 4Y VCC',
                 ['PD_CONTRACT', 'ST_PDO2_N', 'ST_SINK_N', 'ROOT_BAD', 'ROOT_STABLE', G, G,
                  'ROOT_BAD', 'LOCK_OFF', 'PD_OK_DRV', G, G, None, PRE]),
          pg=pg, height=1.2, url=SCHEM+'sn74hcs02.pdf',
          roles=_roles(inputs=(2, 3, 5, 6, 8, 9, 11, 12), outputs=(1, 4, 10, 13), loads=(14,)),
          note='PD_OK is push-pull, independent of SYS5/AON. Requires run latch and stable load-side voltage.')
    cap(77.7, 31.2, PRE, rot=90)
    c.add('U14', 'SN74HCS08PWR', PW14, 83, 33,
          u_pins('1A 1B 1Y 2A 2B 2Y GND 3Y 3A 3B 4Y 4A 4B VCC',
                 ['PD_POR_N', 'PD_WINDOW', 'INPUT_OK', 'INPUT_OK', 'PD_CONTRACT', 'QUALIFIED', G,
                  'SAFE', 'STOP_LOOP', 'FUSE_FLT_N', 'HW_ALLOW', 'QUALIFIED', 'SAFE', PRE]),
          pg=pg, height=1.2, url=SCHEM+'sn74hcs08.pdf',
          roles=_roles(inputs=(1, 2, 4, 5, 9, 10, 12, 13), outputs=(3, 6, 8, 11), loads=(14,)),
          note='Any stop, input window loss, contract loss or eFuse fault asynchronously clears RUN.')
    cap(87.7, 31.2, PRE, rot=90)
    # FF1 issues just one rising edge per *independent-rail* power cycle.
    # Delay qualification so FF2 clear is released before its clock arrives.
    # Stop/fault has asynchronous priority, independent of the MCU or I2C.
    c.add('U15', 'SN74HCS74PWR', PW14, 82.5, 42.1,
          u_pins('1CLR_N 1D 1CLK 1PRE_N 1Q 1Q_N GND 2Q_N 2Q 2PRE_N 2CLK 2D 2CLR_N VCC',
                 ['PD_POR_N', PRE, 'START_RC', PRE, 'START_ONCE', None, G, 'LOCK_OFF', 'RUN_LATCH',
                  PRE, 'START_ONCE', PRE, 'HW_ALLOW', PRE]),
          pg=pg, height=1.2, url=SCHEM+'sn74hcs74.pdf',
          roles=_roles(inputs=(1, 2, 3, 4, 10, 11, 12, 13), outputs=(5, 6, 8, 9), loads=(14,)),
          note='One start per PD_3V3 POR. After start, releasing STOP or clearing an eFuse fault cannot '
               're-enable ROOT20. Cycle POWER until PD_3V3 drops through POR to re-arm.')
    cap(87.2, 40.3, PRE, rot=90)
    r('47k', 77.7, 40.45, 'QUALIFIED', 'START_RC', rot=90)
    cap(77.7, 42.75, 'START_RC', '100n 10V X7R', rot=90)
    r('1k', 73, 37.2, 'PD_OK_DRV', 'PD_OK',
      note='JR28.27, independent 3.3 V domain. Mate with Ioff input and base 100k pull-down.')
    _buffer(c, 'U16', pg, 73.4, 44, AON, 'RUN_LATCH', 'STOP_OK', cap)
    r('100k', 70.4, 43.15, 'RUN_LATCH', G, rot=90)
    r('100k', 73.4, 46.65, 'STOP_OK', G)
    r('0R', 45.0, 82.8, 'ROOT_N', G, fp=R06,
      note='Root-card identification strap. Pull-up belongs on base.')
    for i, net in enumerate(('PD_CONTRACT', 'QUALIFIED', 'START_ONCE', 'RUN_LATCH', 'PD_OK', 'STOP_OK')):
        test(c, 'TP'+str(30+i), 72+2.54*i, 47.4, net, pg)


def _meter(c):
    pg = 'ROOT METER'
    _, r, cap = block(c, 141, pg)
    # Large pads 1/4 carry the trunk. Small pads 2/3 are isolated Kelvin
    # contacts on the same element. Never merge the voltage and current nets.
    c.add('R140', 'WSK2512R0100DEA', 'Resistor_SMD:R_Shunt_Vishay_WSK2512_6332Metric_T1.19mm',
          53.1, 38.7, u_pins('I+ E+ E- I-', ['FUSED20', 'KELVIN_P', 'KELVIN_N', 'ROOT20']),
          pg=pg, rot=-90, height=0.89, lcsc='C1517461', url='https://www.vishay.com/docs/30108/wsk2512.pdf',
          note='10 mOhm 0.5% 1 W four-terminal. Positive supply current flows from eFuse pad 1 to ROOT20 pad 4.')
    c.add('U17', 'INA226AIDGSR', 'Package_SO:MSOP-10_3x3mm_P0.5mm', 44.85, 40.5,
          u_pins('A1 A0 ALERT_N SDA SCL VS GND VBUS IN- IN+',
                 [G, G, None, 'SYS_SDA', 'SYS_SCL', AON, G, 'ROOT20', 'SENSE_N', 'SENSE_P']),
          pg=pg, height=1.1, lcsc='C49851', url=SCHEM+'ina226.pdf',
          roles=_roles(inputs=(1, 2, 5, 8, 9, 10), io=(4,), od=(3,)),
          note='Fitted. 7-bit address 0x40. IN+ upstream. CAL=0x1400, 100 uA/LSB, 2.5 mW/LSB. '
               'Bus voltage at ROOT20. Excludes the pre-eFuse controller and interlock load.')
    r('4.7R 1%', 49.65, 37.45, 'KELVIN_P', 'SENSE_P', rot=180)
    r('4.7R 1%', 49.65, 41.9, 'KELVIN_N', 'SENSE_N', rot=180)
    cap(48.95, 39.65, 'SENSE_P', '100n 50V X7R', ret='SENSE_N', fp=C06, rot=-90,
        note='Place at IN+ and IN-. Route Kelvin pair away from the VSW and REGOUT nodes.')
    cap(46.95, 43, AON)


def _status(c):
    pg = 'STATUS'
    _, r, cap = block(c, 151, pg)
    c.add('U18', 'PCA9536DR', SO8, 44.8, 47.7,
          u_pins('P0 P1 P2 GND P3 SCL SDA VCC',
                 ['LED_N_K', 'LED_E_K', 'LED_S_K', G, 'LED_W_K', 'SYS_SCL', 'SYS_SDA', AON]),
          pg=pg, height=1.75, url=SCHEM+'pca9536.pdf',
          roles=_roles(inputs=(6,), io=(1, 2, 3, 5, 7)),
          note='7-bit 0x41. Active low N/E/S/W in bits 0/1/2/3. Set output register 1 to 0x0F before '
               'writing 0x00 to configuration register 3. Direction and fault indication assigned by base firmware.')
    cap(49.4, 45.85, AON, rot=90)
    for i, direction in enumerate('NESW', 1):
        x, y = MECH['status'][direction]
        net = 'LED_'+direction
        c.add('D'+str(i), 'APT1608SGC', LED, x, y,
              u_pins('K A', [net+'_K', net+'_A']), pg=pg, fixed=True, height=0.75,
              url='https://www.kingbrightusa.com/images/catalog/SPEC/APT1608SGC.pdf',
              note='Green top emitter, '+direction+' light pipe. Height 0.75 +/-0.10 mm. Verify brightness and optical crosstalk.')
        r('680R 1%', x, y, AON, net+'_A', side='B', fp=R06)


def populate(c):
    """Populate only Core electronics. J8 and H1..H4 belong to the stack."""
    assert JR28[8:12] == ('STOP_OK', 'ROOT_N', 'USB_DP', 'USB_DM')
    assert JR28[24:27] == ('SYS_SCL', 'SYS_SDA', 'PD_OK')
    _uplink(c)
    _hub(c)
    _ethernet(c)
    _magnetics(c)
    _pd_sink(c)
    _protection(c)
    _interlock(c)
    _meter(c)
    _status(c)
