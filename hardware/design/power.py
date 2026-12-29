"""G1 base-board power. Coordinates are shell-global placement seeds.

There is no MCU, bitstream or PD_OK dependency in either cold-start path.
ROOT20 is the already protected Core source. A working root strap shorts ROOT_N
to ground. A missing strap with ROOT20 present inhibits management and outputs.
The ideal-diode FET cannot disconnect its forward body diode. ROOT20 *must*
be cut upstream. No live stacking or parallel bench sources.

The five current-limited diode taps supply only BOOT3V3. A POR strobe captures
the four wet bits (either rail above ~0.77 V). Only decoder codes 1,2,4,8 clock
a parent flip-flop. D needs in-window AUX, DET and a dry MAIN through a
12..28 ms hardware qualification interval before the ~58 ms POR sample.
An AUX or DET loss clears Q asynchronously. A different edge cannot clock
until bias resets. Drop all sources and wait for discharge before retrying.
This is a single sample per bias cycle, not an automatic transfer switch.
Test slow ramps, rapid off/on, strobe races, hot leakage and brownout recovery.
A short bias dip cannot prove that every remote capacitance reached zero.

ROOT_N has a BOOT3V3 pullup. PD_OK is a pre-regulator 3.3 V push-pull input
via 1k on Core and 100k to ground here. External inputs must tolerate Ioff.
MAIN_GOOD = valid hardware role AND BUS20 window AND LMR PG. Independent PD_OK
gates root *exports* only. PWR_FAULT_N is the B-version global high-side flag
(high idle, meaningful with MAIN_GOOD). A low clears both export groups.
The external CPLD must latch all fault pulses, asynchronously remove
requests on stop/DET loss/watchdog/expiry, gate
admission on stable DRY only before turn-on, and require fresh grants.
*_DET_S is a weak BOOT pullup, *_DET_RET is grounded at the connector by the
base integration. *_DET_N, *_AUX_SEL, *_AUX_DRY and *_MAIN_DRY are AON outputs.
*_AUX_FAULT_N reports the local source switch. *_IN_EN requests MAIN intake.
*_AUX_EN and *_OUT_EN request output only. All requests are active high.
Each 20 mOhm shunt has board-positive *_MP / *_APWR and connector-negative
*_MAIN / *_AUX. Kelvin pickups at the inner pad edges give 20 mV/A (20 mW
at 1 A). No INA or MCU ADC assigned here. Measure EF_IMON relative to EF_RTN
with an isolated differential probe. Do not short that island to system GND.

Bring-up estimates only, before real copper, enclosure and tolerance tests.
At 1 A, 25 C two PMEG6030ELP drops are 1.05 V typ, 1.17 V max. Add ~0.165 V
for the high side, up to 0.015 V for the P-FET and 0.040 V for the two shunts,
then contacts, ground and traces. At 1 A a single diode may dissipate 585 mW.
Require copper spreading. At 60 V the new diode specifies 1 uA max at 25 C,
2.1 mA max at 125 C. Validate hot leakage at the actual reverse voltage.
About 110 uA into the 7.02k sense divider can flag a false WET. Check offsets,
gate transient, reverse charge, SOA and thermal runaway on an enclosed unit.
Four 1 A outputs are never a board rating.
At 0.28 ohm per hot channel, four channels alone would dissipate 1.12 W,
~37 K at 32.7 K/W on the TI test board, before bias or adjacent heating.

AON has its own buck. A 5 V to 3.3 V AP2112K at 350 mA would dissipate
0.595 W, ~109 K at 184 K/W. Allocate 180 mA FPGA + 170 mA other loads.
At 4.0 V and assumed 80% efficiency that costs ~361 mA before bias and inrush.
Reserve 400 mA per probe, keep other consumers off, measure current vs time.
The 52.3k TPS2553-1 limit spans 448..562 mA. Never allocate that as load.
At 0.5 A the PMEG4010CEJ 25 C pulse limit of 0.49 V implies 245 mW,
~86 K on the standard footprint or ~37 K with 1 cm2 cathode copper.
Add up to 68 mV switch loss at 135 mOhm and 20 mV in the two shunts.
At 4.0 V and a 2 mA bias load, 120 ohm drops 0.24 V, leaving 3.41 V
at the bias LDO with a 0.35 V rectifier estimate. Confirm startup at cold.
The TPS259470 OVLO trips at ~5.34 V. The calculated static span is
5.236..5.464 V including 1.183..1.223 V threshold, 0.1% dividers and
100 nA leakage. This does not bound fast steps at the 5.5 V buck input.
Check hot faults with protected dummy loads before connecting logic.
SYS5 is regenerated from the locally fused main branch. It feeds the network,
Core, card switches and authorized AUX transmitters only. On a leaf AON stays
on its selected AUX. Check SUM of SYS5 loads against both converter and fuse.
RILIM 8k gives 1.5 A nominal input. The 3 A buck remains a separate limit.
Screen at 2.4 A TOTAL on SYS5, reserving 400 mA per enabled outward AUX.
Allow for tolerances, transient loads, other rail losses and hot derating.
Do not qualify power from this netlist alone. First use isolated current-limited
fixtures and scope actual currents, timing, reverse faults and power loss.
"""
from collections import Counter

from .common import C04, C06, DBV, PW14, PW20, PW24, R04, R06, SCHEM, SO8, SOT, u_pins, v244
from .interface import SIDES

G, B, A = 'GND', 'BOOT3V3', 'AON3V3'
S6 = SOT + '-6'
TS6 = 'Package_TO_SOT_SMD:TSOT-23-6'
R08 = 'Resistor_SMD:R_0805_2012Metric'
R12 = 'G1:CRF1206_R020'
C08 = 'Capacitor_SMD:C_0805_2012Metric'
C12 = 'Capacitor_SMD:C_1206_3216Metric'
NXP = 'https://assets.nexperia.com/documents/data-sheet/'
DIODES = 'https://www.diodes.com/assets/Datasheets/'
TVS = 'https://www.vishay.com/docs/88390/smaj50a.pdf'
SHUNT = 'https://www.bourns.com/docs/product-datasheets/CRF.pdf'
SOD123F = 'Diode_SMD:D_SOD-123F'
POWER_STATUS = ('MAIN_GOOD', 'PWR_FAULT_N') + tuple(
    s + '_' + name for s in SIDES for name in
    ('AUX_SEL', 'AUX_FAULT_N', 'DET_N', 'MAIN_DRY', 'AUX_DRY'))
POWER_REQUESTS = tuple(s + '_' + name for s in SIDES for name in ('IN_EN', 'OUT_EN', 'AUX_EN'))
SHUNTS = tuple((s + '_' + near, s + '_' + far, .020)
               for s in SIDES for near, far in (('MP', 'MAIN'), ('APWR', 'AUX')))


class _Parts:
    """One numbering sequence per prefix, shared by all power pages."""
    def __init__(self, circuit):
        self.c, self.count = circuit, Counter()
        self.group('Root power')

    def group(self, name, turn=0, face='F'):
        self.page, self.turn, self.face = name, turn, face

    def add(self, prefix, value, fp, x, y, pins, *, rot=0, side=None, **kw):
        for _ in range(self.turn):
            x, y = 106 - y, x
        self.count[prefix] += 1
        ref = prefix + str(300 + self.count[prefix])
        return self.c.add(ref, value, fp, round(x, 3), round(y, 3), pins,
                          pg=self.page, rot=(rot - 90*self.turn) % 360,
                          side=side or self.face, **kw)

    def r(self, val, x, y, a, b=G, *, fp=R04, **kw):
        self.add('R', val, fp, x, y, [a, b], height=.8 if fp in (R12, R08) else .55, **kw)

    def cap(self, x, y, net, value='100n 10V', *, ret=G, fp=C04, **kw):
        height = {C04: .55, C06: .95, C08: 1.35, C12: 1.8}[fp]
        self.add('C', value, fp, x, y, [net, ret], height=height, **kw)

    def ic(self, part, fp, x, y, pins, sheet, **kw):
        url = sheet if sheet.startswith('https://') else SCHEM + sheet + '.pdf'
        kw.setdefault('height', 1.45 if fp in (DBV, S6) else 1.2)
        self.add('U', part, fp, x, y, pins, url=url, **kw)

    def diode(self, part, fp, x, y, anode, cathode, *, url=None, **kw):
        self.add('D', part, fp, x, y, u_pins('K A', [cathode, anode]),
                 url=url or NXP + part + '.pdf', **kw)

    def transistor(self, x, y, base, collector, **kw):
        self.add('Q', 'MMBT5551-7-F', SOT, x, y, u_pins('B E C', [base, G, collector]),
                 height=1.3, url=DIODES + 'MMBT5551.pdf', **kw)

    def tp(self, x, y, net):
        self.add('TP', net, 'TestPoint:TestPoint_Pad_D1.0mm', x, y, [net], height=.01)

    def bypass14(self, x, y, rail):
        # Board generator flips back-side footprints about their local X axis.
        self.cap(x + 2.8, y + (3.6 if self.face == 'B' else -3.6), rail)

    def quad(self, name, x, y, pairs, rail=B):
        # PW14, 74x08 AND or 74x32 OR. Pin order is reversed on the right row.
        a, b, c, d = pairs
        pins = u_pins('1A 1B 1Y 2A 2B 2Y GND 3Y 3A 3B 4Y 4A 4B VCC',
                      [*a, *b, G, c[2], c[0], c[1], d[2], d[0], d[1], rail])
        self.ic(name + 'PWR', PW14, x, y, pins, name.lower())
        self.bypass14(x, y, rail)

    def inv(self, name, x, y, pairs, rail=B):
        first, last = pairs[:3], pairs[3:]
        pins = u_pins('1A 1Y 2A 2Y 3A 3Y GND 4Y 4A 5Y 5A 6Y 6A VCC',
                      [*(v for pair in first for v in pair), G,
                       *(v for pair in last for v in reversed(pair)), rail])
        self.ic(name + 'PWR', PW14, x, y, pins, name.lower())
        self.bypass14(x, y, rail)

    def dff(self, x, y, a, b, rail=B):
        # Each channel is (active-low clear, D, CLK, Q, /Q). Preset is inactive.
        pins = u_pins('1CLR_N 1D 1CLK 1PRE_N 1Q 1Q_N GND 2Q_N 2Q 2PRE_N 2CLK 2D 2CLR_N VCC',
                      [*a[:3], rail, *a[3:], G, b[4], b[3], rail, b[2], b[1], b[0], rail])
        self.ic('SN74HCS74PWR', PW14, x, y, pins, 'sn74hcs74')
        self.bypass14(x, y, rail)

    def triple(self, x, y, gates):
        # SN74LVC11A, not the pinout of a 2-input quad. Inputs have Ioff.
        a, b, c = gates
        pins = u_pins('1A 1B 2A 2B 2C 2Y GND 3Y 3A 3B 3C 1Y 1C VCC',
                      [a[0], a[1], *b, G, c[3], *c[:3], a[3], a[2], A])
        self.ic('SN74LVC11APWR', PW14, x, y, pins, 'sn74lvc11a')
        self.bypass14(x, y, A)


def _bias(p, key, rail, x, y, root=False):
    # K toward the common node. No cross connection from these taps to AON.
    p.r('4k7 1% 0.25W' if root else '120R 1% 0.5W', x, y, rail, key + '_TAP', fp=R08,
        note='Bias only. 5.5V short <47mA, 255mW. High power 0805 required.' if not root else 'Bias only. 22V short <5mA, 105mW.')
    p.diode('BAT46WH', SOD123F, x + 3.8, y, key + '_TAP', 'BOOT_RAW', height=1.1)


def _intake(p, key, rail, enable, x, y):
    """True reverse blocking and controlled rise into the common AON input."""
    ov, ilim, ramp, en = (key + suffix for suffix in ('_AOV', '_AILM', '_ASLEW', '_AEN'))
    p.ic('TPS259470LRPWR', 'G1:TI_RPW0010A', x, y,
         u_pins('EN_UVLO OVLO AUXOFF FLT_N IN OUT DVDT GND ILM ITIMER',
                [en, ov, None, None, rail, 'AON_IN', ramp, G, ilim, None]),
         'tps25947', height=1.0,
         note='Latch-off, true RCB. AUXOFF and FLT unused, ITIMER open for fastest protection. '
              'OVLO nominal 5.34V, 4.75k sets ~0.70A backup, 2.2nF gives ~0.91V/ms.')
    # A logic output can be undefined below its specified 2 V supply.
    # Divide by two so even a rail-high glitch there is below EN rising.
    p.r('33k 1%', x - 2.9, y + 1.9, enable, en)
    p.r('33k 1%', x - 2.9, y + .55, en)
    p.r('162k 0.1%', x - 2.9, y - .8, rail, ov)
    p.r('47k 0.1%', x - 2.9, y - 2.15, ov)
    p.r('4k75 1%', x + 2.9, y + 1.9, ilim)
    p.cap(x + 2.9, y - .8, ramp, '2n2 50V C0G', fp=C06)
    p.cap(x, y - 2.45, rail, '1u 35V X7R', fp=C08)
    p.cap(x, y + 2.45, 'AON_IN', '1u 10V X7R', fp=C06, rot=180)


def _port(p, s, turn):
    p.group('Edge ' + s + ' power', turn)
    n = s + '_'
    aux, main = n + 'APWR', n + 'MP'
    for pad, bus, pos in [('MAIN', main, (30.0, 14.7)), ('AUX', aux, (30.0, 9.0))]:
        p.r('20m 1% CRF1206-FZ-R020ELF', *pos, bus, n + pad, fp=R12, url=SHUNT,
            note='1W metal strip. Kelvin pickup on pad 1 is positive for export.')
    p.diode('SMAJ22A', 'Diode_SMD:D_SMA', 19.3, 12.3, G, main,
            height=2.3, url=TVS, note='22V standoff. 35.5V at 11.3A test pulse. Check overshoot vs 40V devices.')
    # K on the input-side source. Off FET body diode points from BUS20 to
    # source, where the series rectifier blocks the return to the connector.
    p.diode('PMEG6030ELP', 'Diode_SMD:D_SOD-128', 26.4, 17.8, main, n + 'M_SRC',
            height=1.1, lcsc='C2908821', note='Low leakage MAIN receive. Provide cathode heat spreading.')
    p.diode('PMEG6030ELP', 'Diode_SMD:D_SOD-128', 26.4, 21.7, n + 'M_SEND', main,
            height=1.1, lcsc='C2908821', rot=180, note='Low leakage MAIN export. Verify off-state diagnostic at temperature.')
    src, gate, sink, base = (n + a for a in ('M_SRC', 'M_GATE', 'M_SINK', 'M_BASE'))
    p.add('Q', 'DMP4015SSS-13', SO8, 19.7, 18, u_pins('S S S G D D D D',
          [src]*3 + [gate] + ['BUS20']*4), lcsc='C508210', height=1.75,
          url=DIODES + 'DMP4015SSS.pdf', note='Source at receive rectifier, drain at BUS20.')
    p.transistor(11.9, 17.7, base, sink)
    p.r('4k7 1%', 9.0, 16.8, n + 'M_TAKE', base)
    p.r('10k', 9.0, 18.3, base)
    p.r('3k3 1%', 11.9, 20.5, sink, gate, fp=R06)
    p.r('4k7 1%', 14.75, 19.55, gate, src, rot=90)
    p.cap(14.75, 16.8, src, '10n 25V', ret=gate, rot=270)
    p.diode('BZT52H-C10', SOD123F, 16.4, 22.5, gate, src, height=1.1,
            url=NXP + 'BZT52H_SER.pdf', note='VGS clamp. Check Miller turn-on, fall time and break-before-make.')
    # Body leakage at high temperature must not slowly charge the isolated
    # switch output into its diagnostic short-to-battery region.
    p.r('6k81 1% 0.125W', 22.0, 22.2, n + 'M_SEND', fp=R06)
    p.r('4k7', 22.0, 23.8, n + 'M_CMD', n + 'M_CTL')
    p.r('47k', 22.0, 25.2, n + 'M_CTL')
    p.ic('TPS2553DBVR-1', S6, 18.8, 7.9,
         u_pins('IN GND EN FAULT_N ILIM OUT', ['SYS5', G, n+'A_TX', n+'AUX_FAULT_N', n+'A_LIM', n+'A_SEND']),
         'tps2553', lcsc='C111738', note='Latch-off suffix -1. Table 9-2, 448..562mA. No AUX pass-through.')
    p.cap(15.5, 6.8, 'SYS5', '1u 10V X7R', fp=C06, rot=90)
    p.r('52k3 1%', 22.0, 7.6, n + 'A_LIM')
    p.r('22k', 15.3, 9.2, n + 'A_TX')
    p.r('10k', 22.0, 9.1, n + 'AUX_FAULT_N', A)
    p.diode('PMEG4010CEJ', 'Diode_SMD:D_SOD-323F', 26.2, 11.5, n+'A_SEND', aux,
            height=1.1, note='Hardware isolation ahead of the TPS2553 reverse-voltage timer.')
    p.r('2k2', 26.1, 9.7, n+'A_SEND', note='Local bleed before rectifier, never across the contact.')
    p.cap(26.1, 8.1, n+'A_SEND')
    p.diode('SMAJ6.0A', 'Diode_SMD:D_SMA', 32.2, 11.8, G, aux, height=2.3, url=TVS,
            note='Unidirectional AUX transient suppression. Does not guarantee INA pin minimum; test undershoot.')
    _bias(p, s, aux, 25.9, 6.1)
    p.group('Edge ' + s + ' receive', turn, 'B')
    _intake(p, s, aux, n+'LAT', 18.8, 9.2)
    # Contact voltage comparators are on BOOT3V3, with fail-safe input pins.
    # UV rising 3.964V, falling 3.909V, OV rising 5.413V. Filter only
    # the sense node (~17.6us); DET remains an immediate interlock and
    # the intake eFuse has its own independent OVLO and reverse blocking.
    p.r('17k4 0.1%', 26.0, 6.0, aux, n+'UV')
    p.r('523R 0.1%', 26.0, 7.45, n+'UV', n+'OV')
    p.r('1k43 0.1%', 26.0, 8.9, n+'OV')
    p.cap(23.7, 6.0, n+'UV', '10n 16V')
    p.r('6k34 0.1% 0.125W', 29.0, 6.0, main, n+'MV', fp=R06)
    p.r('681R 0.1%', 29.0, 7.6, n+'MV')
    p.r('47k', 29.0, 9.1, n+'DET_S', B)
    p.r('68k', 29.0, 10.6, n+'PRESENT', n+'VALID')
    p.ic('TPS3700DDCR', TS6, 25.0, 11.85, u_pins('OUTA GND INA+ INB- VDD OUTB',
         [n+'VALID', G, n+'UV', n+'OV', B, n+'VALID']), 'tps3700',
         note='Both open drains sink the DET-qualified weak pullup outside the AUX window.')
    p.cap(25.1, 14.45, B)
    p.r('68k', 29.0, 12.1, n+'A_WET', B)
    p.r('68k', 29.0, 13.6, n+'M_WET', B)
    # A leaky Schottky across a high-impedance RC can defeat minimum dwell.
    # Use MR to restart a monolithic delay on every rejected candidate.
    p.ic('TPS3808G33DBVR', S6, 25.0, 17.3, u_pins('RESET_N GND MR_N CT SENSE VDD',
         [n+'DWELL', G, n+'CAND', None, B, B]), 'tps3808',
         note='CT open, 12..28ms delay. MR low resets the timer. D qualification only, not asynchronous clear.')
    p.r('100k', 28.4, 16.4, n+'DWELL', B)
    p.cap(28.4, 18.2, B)
    p.triple(18.3, 17.6, [
        (n+'IN_EN', n+'AUX_SEL', 'EDGE_ARM', n+'M_TAKE'),
        (n+'OUT_EN', n+'CHILD', 'M_EXPORT', n+'M_CMD'),
        (n+'AUX_EN', n+'CHILD', 'A_EXPORT', n+'A_TX')])
    for i, name in enumerate(('IN_EN', 'OUT_EN', 'AUX_EN')):
        p.r('22k', 12.5, 15.9 + i*1.5, n+name)


def _cold(p):
    p.group('Cold bias', face='B')
    _bias(p, 'ROOT', 'ROOT20', 32.4, 79.9, True)
    p.ic('TPS70933DBVR', DBV, 30.2, 84, u_pins('IN GND EN NC OUT',
         ['BOOT_RAW', G, None, None, B]), 'tps709',
         note='30V bias LDO. EN internally pulled up. Its 6.5V max forbids a direct tie to the high voltage input.')
    p.cap(26.0, 85, 'BOOT_RAW', '1u 50V X7R', fp=C08, rot=180)
    p.cap(34.4, 85, B, '4u7 10V X7R', fp=C08)
    p.r('33k', 33.5, 83.2, B, 'ROOT_N')
    p.r('100k', 33.5, 86.7, 'PD_OK')
    p.r('47k', 26.8, 83.0, 'ROOT20')
    p.r('100k', 26.8, 86.5, 'ROOT20', 'ROOT_BASE')
    p.r('22k', 26.8, 88, 'ROOT_BASE')
    p.transistor(30.2, 88.6, 'ROOT_BASE', 'ROOT_ABSENT')
    p.r('47k', 33.5, 88.5, 'ROOT_ABSENT', B)
    p.ic('TPS3808G33DBVR', S6, 35.5, 75.4,
         u_pins('RESET_N GND MR_N CT SENSE VDD', ['BIAS_OK', G, B, 'BIAS_CT', B, B]),
         'tps3808', note='3.07V supervisor. 10nF gives ~57.6ms nominal after stable bias. Check dwell margin.')
    p.cap(38.6, 76.3, B)
    p.cap(38.6, 74.3, 'BIAS_CT', '10n 5% 16V C0G', fp=C06)
    p.r('10k', 32.5, 74, B, 'BIAS_OK')
    for i, (net, r, cap) in enumerate((('LE_DELAY', '47k', '10n 16V'), ('OE_DELAY', '100k', '33n 16V'))):
        p.r(r, 32.5, 75.6 + i*1.6, 'BIAS_OK', net)
        p.cap(29.7, 75.6 + i*1.6, net, cap)
    p.tp(38.4, 80, 'BIAS_OK')
    p.tp(36.1, 83.3, B)

    p.group('Port voltage', face='B')
    # Open drains indicate WET. A missing pull-down at the comparator is
    # therefore interpreted as a live contact. AON status uses Schmitt inputs.
    p.r('43k2 0.1%', 28.1, 32, B, 'DRY_REF')
    p.r('1k 0.1%', 28.1, 33.6, 'DRY_REF')
    p.cap(28.1, 35.2, 'DRY_REF', '10n 16V')
    for i, (src, dst) in enumerate([('MV', 'M_WET'), ('UV', 'A_WET')]):
        x, y = 18.5 + 8.7*i, 27.0
        pins = {3: ('V+', B), 12: ('GND', G)}
        for j, (s, num) in enumerate(zip(SIDES, (2, 1, 14, 13)), 1):
            pins[num] = ('OUT' + str(j), s + '_' + dst)
            pins[2*j+2] = ('IN' + str(j) + '-', 'DRY_REF')
            pins[2*j+3] = ('IN' + str(j) + '+', s + '_' + src)
        p.ic('LM339LVPWR', PW14, x, y, pins, 'lm339lv',
             note='Failsafe inputs. DRY_REF ~74.7mV. Check ~0.77V threshold against leakage and offset.')
        p.cap(x - 2.8, y + 3.6, B)
    p.quad('SN74HCS32', 18.5, 35, [(s+'_A_WET', s+'_M_WET', s+'_OCC') for s in SIDES])
    p.inv('SN74HCS14', 27.0, 41, [(s+'_M_WET', s+'_MD') for s in SIDES] +
          [('ROOT_N', 'ROOT_STRAP'), ('ROOT_ABSENT', 'ROOT_PRESENT')])
    p.inv('SN74HCS14', 18.5, 43, [(s+'_DET_S', s+'_PRESENT') for s in SIDES] +
          [('LE_DELAY', 'DECODE_LE'), ('OE_DELAY', 'DECODE_OFF')])
    p.quad('SN74HCS08', 18.5, 51, [
        ('ROOT_N', 'ROOT_ABSENT', 'EDGE_ROLE'), ('ROOT_STRAP', 'ROOT_PRESENT', 'CORE_ROLE'),
        ('BIAS_OK', 'EDGE_ROLE', 'EDGE_ARM'), ('BIAS_OK', 'CORE_ROLE', 'ROOT_ALLOW')])
    # Data qualification precedes POR. A later MAIN rise only changes D.
    # The asynchronous clear never depends on MAIN or on the CPLD.
    p.group('Parent latch', face='B')
    p.quad('SN74HCS08', 18.5, 59, [(s+'_VALID', s+'_MD', s+'_CAND') for s in SIDES])
    p.quad('SN74HCS08', 27, 59, [(s+'_VALID', 'EDGE_ARM', s+'_CLR_N') for s in SIDES])
    decoder = {1: ('LE', 'DECODE_LE'), 23: ('E_N', 'DECODE_OFF'), 12: ('GND', G), 24: ('VCC', B)}
    codes = {1 << i: s + '_STROBE' for i, s in enumerate(SIDES)}
    for i, pad in enumerate((2, 3, 21, 22)):
        decoder[pad] = ('A'+str(i), SIDES[i]+'_OCC')
    for i, pad in enumerate((11, 9, 10, 8, 7, 6, 5, 4, 18, 17, 20, 19, 14, 13, 16, 15)):
        decoder[pad] = ('Q'+str(i), codes.get(i))
    p.ic('74HC4514PW', PW24, 26.8, 50.1, decoder, NXP+'74HC_HCT4514.pdf',
         note='LE goes low before E_N goes low. Only a single wet edge has a connected output.')
    p.cap(29.6, 55.2, B)
    def ff(s):
        return tuple(s + '_' + key for key in ('CLR_N', 'DWELL', 'STROBE', 'LAT', 'LAT_N'))
    p.dff(18.5, 67, ff('N'), ff('E'))
    p.dff(27.0, 67, ff('S'), ff('W'))
    p.quad('SN74HCS32', 35.5, 67, [
        ('N_LAT', 'E_LAT', 'PARENT_NE'), ('S_LAT', 'W_LAT', 'PARENT_SW'),
        ('PARENT_NE', 'PARENT_SW', 'PARENT_OK'), ('PARENT_OK', 'ROOT_ALLOW', 'PATH_OK_HW')])
    # Main and management never share the input bus on an ordinary module.
    _intake(p, 'ROOT', 'SYS5', 'ROOT_ALLOW', 46.0, 78.9)


def _interlock(p):
    p.group('Power grants', face='B')
    # Translate only into AON. There is no bias connection to any unpowered
    # FPGA input via a pullup or to a clamp diode on the management supply.
    p.ic('SN74LVC244APWR', PW20, 77.4, 35.6,
         v244([s+suffix for suffix in ('_LAT', '_LAT_N') for s in SIDES],
              [s+suffix for suffix in ('_AUX_SEL', '_CHILD') for s in SIDES], vcc=A),
         'sn74lvc244a', note='Complementary parent inhibit. CHILD means not selected, not permission.')
    p.cap(80.2, 39.9, A)
    monitor = [(s+'_'+src, s+'_'+dst) for src, dst in
               [('A_WET', 'AUX_DRY'), ('M_WET', 'MAIN_DRY'), ('PRESENT', 'DET_N')] for s in SIDES]
    # SN74LV14A specifies 5uA power-off input leakage. The similarly named
    # SN74LVC14A does not carry that Ioff specification in the TI data sheet.
    p.inv('SN74LV14A', 86, 35.6, monitor[:6], A)
    p.inv('SN74LV14A', 86, 43.7, monitor[6:], A)
    p.ic('SN74LVC2G17DBVR', S6, 76.8, 43.3,
         u_pins('1A GND 2A 2Y VCC 1Y', ['LOCAL_PG', G, 'PD_OK', 'PD_CLEAN', A, 'BUCK_OK']),
         'sn74lvc2g17', note='Schmitt inputs, Ioff. No AON pullup into an unpowered LMR or Core.')
    p.cap(79.8, 42.5, A)
    p.ic('SN74LVC1G32DBVR', DBV, 76.8, 47.9,
         u_pins('A B GND Y VCC', ['EDGE_ARM', 'PD_CLEAN', G, 'ROLE_EXPORT', A]),
         'sn74lvc1g32')
    p.cap(79.8, 47.2, A)
    p.triple(86, 51.8, [
        ('BUCK_OK', 'PATH_OK_HW', A, 'MAIN_GOOD'),
        ('MAIN_GOOD', 'ROLE_EXPORT', A, 'EXPORT_READY'),
        ('EXPORT_READY', 'PWR_FAULT_N', A, 'HS_CLEAR_N')])
    p.r('47k', 80.5, 50.1, 'MAIN_GOOD')
    # Aggregate requests clock two hardware inhibits. Loss of a valid path
    # drops the group asynchronously. Returning PD/PG cannot rearm a held
    # request. All commands in the group must first return to zero.
    p.quad('SN74HCS32', 77.4, 56.3, [
        ('N_OUT_EN', 'E_OUT_EN', 'MR_NE'), ('S_OUT_EN', 'W_OUT_EN', 'MR_SW'),
        ('N_AUX_EN', 'E_AUX_EN', 'AR_NE'), ('S_AUX_EN', 'W_AUX_EN', 'AR_SW')], A)
    p.quad('SN74HCS32', 86, 59.9, [
        ('MR_NE', 'MR_SW', 'MAIN_REQ'), ('AR_NE', 'AR_SW', 'AUX_REQ'),
        (G, G, None), (G, G, None)], A)
    p.dff(77.4, 64.4,
          ('HS_CLEAR_N', A, 'MAIN_REQ', 'M_EXPORT', None),
          ('HS_CLEAR_N', A, 'AUX_REQ', 'A_EXPORT', None), A)

    p.group('Main outputs')
    # Version B. See TI table 5-1. Pins 7/8 are SEH/SEL, 9/10 are
    # global FAULT_N and the multiplexed analog CS, not per-port ST bits.
    ports = [s+'_M_CTL' for s in SIDES]
    outputs = [s+'_M_SEND' for s in SIDES]
    pins = u_pins('GND NC IN1 IN2 IN3 IN4 SEH SEL FAULT_N CS CL GND THER DIAG_EN '
                  'OUT4 OUT4 OUT3 OUT3 NC VS VS VS VS NC OUT2 OUT2 OUT1 OUT1 EP_GND',
                  [G, None, *ports, G, G, 'PWR_FAULT_N', 'HS_CS_NORTH', 'HS_CL', G,
                   'HS_THER', 'HS_DIAG', *[outputs[3]]*2, *[outputs[2]]*2, None, *['BUS20']*4,
                   None, *[outputs[1]]*2, *[outputs[0]]*2, G])
    p.ic('TPS4H160BQPWPRQ1', 'G1:TI_PWP0028V', 71.4, 53.5, pins, 'tps4h160-q1',
         lcsc='C471053', note='Version B. Global open-drain fault, THER high for thermal latch. '
         'SEH=SEL=0 fixes analog test point to N only. Solder EP29 to a via-stitched ground plane.')
    p.r('2k00 1%', 66.2, 55.8, 'HS_CL', note='0.8V x 2500 / 2k = 1A typ per channel. See limits in 6.5.')
    p.r('604R 1%', 66.2, 54.3, 'HS_CS_NORTH', note='North test only, ~2.01V/A. Fault voltage can exceed 3.3V.')
    p.tp(63.6, 54.3, 'HS_CS_NORTH')
    p.r('10k', 66.2, 52.8, 'PWR_FAULT_N', A)
    p.r('4k7', 66.2, 57.4, 'MAIN_GOOD', 'HS_THER')
    p.r('4k7', 66.2, 59, 'MAIN_GOOD', 'HS_DIAG')
    p.cap(76.9, 53.9, 'BUS20', '100n 50V', fp=C06)
    p.cap(76.9, 52, 'BUS20', '1u 50V X7R', fp=C08)


def _root_and_buck(p):
    p.group('Root power')
    p.ic('LM74700QDBVRQ1', S6, 41.1, 80.0,
         u_pins('VCAP GND EN CATHODE GATE ANODE',
                ['ROOT_CP', G, 'ROOT20', 'BUS20', 'ROOT_GATE', 'ROOT20']),
         'lm74700-q1', note='Autonomous root ideal diode. EN strapped to ANODE. Upstream protection mandatory.')
    p.add('Q', 'DMT4011LSS-13', SO8, 34.2, 80,
          u_pins('S S S G D D D D', ['ROOT20']*3 + ['ROOT_GATE'] + ['BUS20']*4),
          height=1.75, url=DIODES+'DMT4011LSS.pdf',
          note='40V N-channel. Body diode from ROOT20 to BUS20. At 3A and 11.5mOhm, ~104mW.')
    p.cap(41.1, 77.3, 'ROOT_CP', '220n 25V X7R', ret='ROOT20', fp=C06)
    p.cap(44.1, 78.5, 'ROOT20', '100n 50V', fp=C06)
    p.cap(44.1, 80.5, 'BUS20', '220n 50V', fp=C06)
    p.diode('SMAJ22A', 'Diode_SMD:D_SMA', 41.1, 73.9, G, 'BUS20', height=2.3, url=TVS)
    p.r('22k', 44.1, 82.5, 'BUS20', fp=R06, note='Local trunk bleed after source isolation.')
    p.tp(35.0, 75.9, 'BUS20')

    # The local fuse never sits in series with the onward high-side switch.
    # RTN is an isolated control reference. Do not merge it into a GND pour.
    p.group('Local fuse')
    rtn = 'EF_RTN'
    p.ic('TPS26600PWPR', 'G1:TI_PWP0016A', 51.5, 78.4,
         u_pins('IN IN UVLO NC OVP MODE SHDN RTN GND IMON ILIM DVDT NC FLT_N OUT OUT EP_RTN',
                ['BUS20', 'BUS20', 'EF_UV', None, 'EF_OV', 'EF_MODE', 'EF_SHDN', rtn, G,
                 'EF_IMON', 'EF_ILIM', 'EF_DVDT', None, 'BUCK_EN', 'LOCAL20', 'LOCAL20', rtn]),
         'tps2660', note='402k MODE forces active limit and thermal latch. 12/8k = 1.5A typical. '
         'Only local conversion. Route EP17 and pin 8 to dedicated RTN island with thermal vias. Pin 9 to GND.')
    p.cap(46.4, 76.5, 'BUS20', '1u 50V X7R', fp=C08, rot=180)
    p.r('165k 0.1%', 46.4, 78.5, 'BUS20', 'EF_UV', fp=R06)
    p.r('5k23 0.1%', 46.4, 80, 'EF_UV', 'EF_OV')
    p.r('9k76 0.1%', 46.4, 81.5, 'EF_OV', rtn)
    p.r('402k 1%', 49.1, 82.2, 'EF_MODE', rtn)
    p.r('150k 1%', 51.6, 82.2, 'BUS20', 'EF_SHDN')
    p.r('15k 1%', 54.1, 82.2, 'EF_SHDN', rtn)
    p.r('8k00 0.1%', 56.4, 80.5, 'EF_ILIM', rtn)
    p.r('10k 1%', 56.4, 82.2, 'EF_IMON', rtn,
        note='Nominal 0.783V/A. Kelvin reference this pad 2 when measuring TP302.')
    p.tp(58.5, 82.2, 'EF_IMON')
    p.cap(56.4, 78.8, 'EF_DVDT', '47n 16V X7R', fp=C06, ret=rtn,
          note='Nominal 24.6 x 4.7uA / 47nF = 2.46V/ms, about 8ms at 20V.')
    p.cap(57, 76.5, 'LOCAL20', '1u 50V X7R', fp=C08)
    p.r('100k 1%', 59.2, 78.8, 'LOCAL20', 'BUCK_EN', fp=R06)
    p.r('11k 1%', 59.2, 80.4, 'BUCK_EN',
        note='Open-drain fuse FLT holds EN low during ramp and faults. EN otherwise rises at ~12.4V.')
    p.tp(58.8, 74, 'LOCAL20')

    p.group('Local 5V')
    p.ic('LMR33630ADDAR', 'Package_SO:SOIC-8-1EP_3.9x4.9mm_P1.27mm_EP2.95x4.9mm_Mask2.71x3.4mm',
         65, 78.7, u_pins('PGND VIN EN PG FB VCC BOOT SW AGND',
         [G, 'LOCAL20', 'BUCK_EN', 'LOCAL_PG', 'FB5', 'LMR_VCC', 'LMR_BOOT', 'SW5', G]),
         'lmr33630', lcsc='C841384', height=1.7,
         note='400kHz DDA. Match lot to TI DDA0008B land example. Solder EP9 to quiet GND and stitch. '
              'Table 9-3, 100k/24.9k gives 5.016V nominal. Check DC bias, inductor and crossover.')
    p.cap(59.8, 77.5, 'LOCAL20', '220n 50V X7R', fp=C06, rot=90)
    p.cap(62.0, 74.3, 'LOCAL20', '10u 50V X7R', fp=C12)
    p.cap(70.2, 77.4, 'LMR_BOOT', '100n 16V X7R', fp=C06, ret='SW5', rot=90)
    p.cap(70.2, 79.5, 'LMR_VCC', '1u 10V X7R', fp=C06)
    p.r('100k 0.1%', 67.6, 82.5, 'SYS5', 'FB5')
    p.r('24k9 0.1%', 65.0, 82.5, 'FB5')
    p.r('47k', 62.3, 82.5, 'LMR_VCC', 'LOCAL_PG')
    p.r('100k', 59.9, 83.8, 'LOCAL_PG',
        note='PG comes only from the internal VCC. Divider discharges the flag without any AON backfeed.')
    p.add('L', 'XAL6060-822MEC 8u2', 'Inductor_SMD:L_Coilcraft_XAL6060-XXX',
          70.5, 72.0, ['SW5', 'SYS5'], height=6.1,
          url='https://www.coilcraft.com/getmedia/ea51f14b-7f32-4dc6-8dfe-d4b70549040f/xal60xx.pdf',
          note='Isat 8.4A typ, 26.4mOhm max. At 20V, 400kHz, 8.2uH ripple ~1.14A p-p.')
    for i in range(4):
        p.cap(74.7 - i*3.2, 65.3, 'SYS5', '22u 10V X7R', fp=C12, rot=90)
    p.tp(61.4, 65.3, 'SYS5')

    # UV and OV alone do not prove that the 5 V converter started. Combine
    # both open drains with LMR PG, pulled up only to its internal VCC.
    p.ic('TPS3700DDCR', TS6, 54.3, 70.7,
         u_pins('OUTA GND INA+ INB- VDD OUTB', ['LOCAL_PG', G, 'BUS_UV', 'BUS_OV', A, 'LOCAL_PG']),
         'tps3700', note='Nominal BUS20 window 14.36..22.07V. No pullup to the pre-powered management rail.')
    p.cap(57.2, 69.7, A)
    p.r('340k 0.1%', 51.4, 69.2, 'BUS20', 'BUS_UV', fp=R06)
    p.r('3k40 0.1%', 51.4, 70.9, 'BUS_UV', 'BUS_OV')
    p.r('6k34 0.1%', 51.4, 72.4, 'BUS_OV')


def _low_voltage(p):
    p.group('Management')
    # An adjustable supervisor waits for the selected input to finish ramping.
    # Its only load is the AON regulator EN. No firmware or SYS5 is needed.
    p.ic('TPS3808G01DBVR', S6, 33.3, 24.7, u_pins('RESET_N GND MR_N CT SENSE VDD',
         ['AON_START', G, 'AON_IN', None, 'AON_SNS', 'AON_IN']), 'tps3808',
         note='CT open, 12..28ms delay. Nominal trip at 3.83V, about 3.88V rising.')
    p.r('84k5 0.1%', 36.4, 24.3, 'AON_IN', 'AON_SNS')
    p.r('10k 0.1%', 36.4, 25.8, 'AON_SNS')
    p.r('33k', 30.3, 24.2, 'AON_IN', 'AON_START')
    p.cap(36.4, 22.8, 'AON_IN')
    p.diode('PMEG4010CEJ', 'Diode_SMD:D_SOD-323F', 30.2, 26.0, G, 'AON_IN',
            height=1.1, note='Negative transient clamp on common intake output.')
    for bus, en, output, page, x, y in (
        ('AON_IN', 'AON_START', A, 'Management', 31.7, 29.8),
        ('SYS5', 'MAIN_GOOD', 'SW3V3', 'Switch 3V3', 81.2, 31.5),
    ):
        p.group(page)
        sw, fb = output + '_SW', output + '_FB'
        p.ic('TLV62569DBVT', DBV, x, y, u_pins('EN GND SW VIN FB', [en, G, sw, bus, fb]),
             'tlv62569', lcsc='C2071150',
             note='DBV-5, no PG pin. 0.6V x (1 + 453k/100k) = 3.318V. Keep FB away from switch copper. '
                  'Thermal resistance 188.2K/W on test board. Derate by measured loss and temperature.')
        p.cap(x+3.5, y+1.2, bus, '4u7 10V X7R', fp=C08)
        p.r('453k 0.1%', x+3.5, y-2.3, output, fb)
        p.r('100k 0.1%', x+3.5, y-.8, fb)
        p.cap(x+.9, y-2.7, output, '6p8 50V C0G', ret=fb)
        p.add('L', 'XAL4020-222MEC 2u2', 'Inductor_SMD:L_Coilcraft_XAL4020-XXX',
              x-4.9, y+1.1, [sw, output], height=2.1, rot=180,
              url='https://www.coilcraft.com/en-us/products/power/shielded-inductors/molded-inductor/xal/xal40xx/xal4020-222/',
              note='Table 3 reference inductor. Confirm saturation over temperature.')
        p.cap(x-4.9, y+5.0, output, '10u 10V X7R', fp=C08)
        p.tp(x-1.1, y+4.6, output)


def populate(c):
    """Populate only the base power circuit. Connectors, sensors and grants live elsewhere."""
    assert SIDES == ('N', 'E', 'S', 'W')  # Channel number, decoder bit and CS mux order
    p = _Parts(c)
    _root_and_buck(p)
    _low_voltage(p)
    _cold(p)
    _interlock(p)
    for turn, side in enumerate(SIDES):
        _port(p, side, turn)


def _check():
    """Check the physical pin graph without generating or overwriting any KiCad files."""
    from .interface import Circuit
    c = Circuit('base')
    populate(c)

    def rows(mpn):
        return [tuple(p.pins[str(i + 1)][1] for i in range(len(p.pins)))
                for p in c.parts.values() if p.value == mpn]

    nets = Counter(net for p in c.parts.values() for _, net in p.pins.values() if net)
    assert not (set(POWER_STATUS + POWER_REQUESTS) - nets.keys())
    assert ('PD_OK', G) in rows('100k') and (B, 'ROOT_N') in rows('33k')
    fuse, = rows('TPS26600PWPR')
    assert fuse[7] == fuse[16] == 'EF_RTN' and fuse[8] == G
    assert fuse[13:16] == ('BUCK_EN', 'LOCAL20', 'LOCAL20')
    assert rows('LMR33630ADDAR') == [(G, 'LOCAL20', 'BUCK_EN', 'LOCAL_PG', 'FB5',
                                     'LMR_VCC', 'LMR_BOOT', 'SW5', G)]
    mux, = rows('74HC4514PW')
    assert (mux[0], mux[22]) == ('DECODE_LE', 'DECODE_OFF')
    hs, = rows('TPS4H160BQPWPRQ1')
    assert hs[6:10] == (G, G, 'PWR_FAULT_N', 'HS_CS_NORTH')
    assert hs[19:23] == ('BUS20',) * 4 and hs[28] == G
    assert len(rows('TPS259470LRPWR')) == 5
    for key in ('ROOT', *SIDES):
        n = key + '_'
        source = 'SYS5' if key == 'ROOT' else n + 'APWR'
        request = 'ROOT_ALLOW' if key == 'ROOT' else n + 'LAT'
        intake, = [r for r in rows('TPS259470LRPWR') if r[0] == n + 'AEN']
        assert intake[4:6] == (source, 'AON_IN') and (request, intake[0]) in rows('33k 1%')
    for i, key in enumerate(SIDES):
        n = key + '_'
        assert mux[(1, 2, 20, 21)[i]] == n + 'OCC'
        assert mux[(8, 9, 6, 17)[i]] == n + 'STROBE'
        assert (n+'DWELL', G, n+'CAND', None, B, B) in rows('TPS3808G33DBVR')
        assert hs[i + 2] == n + 'M_CTL'
        start = (26, 24, 16, 14)[i]
        assert hs[start:start + 2] == (n + 'M_SEND',) * 2
        assert (n+'M_SRC',)*3 + (n+'M_GATE',) + ('BUS20',)*4 in rows('DMP4015SSS-13')
        assert (n+'M_SRC', n+'MP') in rows('PMEG6030ELP')
        assert (n+'MP', n+'M_SEND') in rows('PMEG6030ELP')
        assert (n+'APWR', G) in rows('SMAJ6.0A')
        assert (n+'MP', n+'MV') in rows('6k34 0.1% 0.125W')
        assert (n+'UV', G) in rows('10n 16V')
        assert (n+'APWR', n+'A_SEND') in rows('PMEG4010CEJ')
        assert ('SYS5', G, n+'A_TX', n+'AUX_FAULT_N', n+'A_LIM', n+'A_SEND') in rows('TPS2553DBVR-1')
    assert set(rows('20m 1% CRF1206-FZ-R020ELF')) == {(a, b) for a, b, _ in SHUNTS}
    print(f'Power pin checks passed. {len(c.parts)} parts, {len(nets)} nets, {len(SHUNTS)} shunts.')


if __name__ == '__main__':
    _check()
