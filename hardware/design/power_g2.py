"""G2 base power circuit, including the autonomous E32 cold island.

All sides use the same circuit. ROOT20 is the protected output of the
Core input stage. Its strap is an actual short on ROOT_N. A root has no
enabled edge intake. The root ideal diode ORs into BUS20, not LOCAL20.
Each selected receive fuse drives BUS20. BUS20 branches independently to
the local converter and the extension eFuse feeding EXPORT20. At every hop
the loaded path includes one extension switch, one TX switch, one RX switch
and two shunts. At 1.5 A that is 168 mV typical before copper and contacts
(24 mOhm nominal switches). No other board powers the local management
converter through its pilot. AON3V3 comes exclusively from the local SYS5.

The 5 V pilot is a discovery supply. A 280 ohm, 1%, 0.25 W series resistor
bounds its sustained current below 20 mA even at 5.5 V. Only the cold LDO
and detectors use the diode-isolated taps. After start SYS5 takes over the
cold island. A raw pilot window still has to remain valid on the parent.
The POR captures exactly one occupied edge, after dwell with both contacts
and dry MAIN. A valid cold latch enables its own 1-wire device and a ROLE
pulldown. The transmitting board supplies a switched ROLE pullup and must
keep pilot on. Electrical role needs a complementary pair. No MCU, FPGA,
data bus or downstream power converter is required to accept the first
MAIN. Role, pilot, attach and a second MAIN window supervise the physical
switches. RX_KILL clears the selected parent asynchronously. No other port
can take over until the cold supply collapses and a new capture occurs.

All three LS2406E paths use the real FLTB output, not a synthetic PG.
The part can self-recover. External flip-flops revoke its enable on fault.
LS2406E reports reverse, overvoltage, thermal and overload events. OC/short
indication has ~3 ms typical filtering. Do not infer sub-ms isolation or
selective tripping from DC setpoints. A configured, active-low MAIN INA226
ALERT can independently pull the TX flag low. A selected intake masks
only its opposite TX flag. Idle source faults remain visible to the guard
and block ACK. Neither a held request nor recovery clocks a new grant.
PWR_FAULT_N is an active-high extension-ready signal. Its loss removes
every outward pilot and MAIN grant. The local branch and existing intake
do not depend on extension status. G2 BASE_OK must use MAIN_GOOD, not
PWR_FAULT_N, as its third input.
ACTUAL currents, inrush, hot plugging, contact sequencing, short-circuit
coordination, reverse/idle leakage, DC bias, overshoot, thermal limits,
brownout and latch timing remain to be qualified on current-limited fixtures.
No bitstream fit, safety certification or live-insertion approval is implied.
"""
from collections import Counter

from . import power as g1
from .common import C06, DBV, PW14, PW20, PW24, R06, SCHEM, protected_switch, u_pins, v244
from .interface import SIDES
from .power import A, B, C08, G, NXP, R08, R12, S6, SHUNT, SHUNTS, TS6, TVS

LS_DOC = ('https://www.littelfuse.com/assetdocs/littelfuse-protection-ic-ls2406erq23-datasheet'
          '?assetguid=9243fffc-f882-4c2c-9691-22b03ef6767c')
WSON6 = 'Package_SON:WSON-6-1EP_2x2mm_P0.65mm_EP1x1.6mm'
C1210 = 'Capacitor_SMD:C_1210_3225Metric'
SC70 = 'Package_TO_SOT_SMD:SOT-363_SC-70-6'
SOD323F = 'Diode_SMD:D_SOD-323F'
DSG8 = 'Package_SON:Texas_DSG0008A_WSON-8-1EP_2x2mm_P0.5mm_EP0.9x1.6mm'
POWER_STATUS = ('MAIN_GOOD', 'PWR_FAULT_N') + tuple(
    s + '_' + name for s in SIDES for name in
    ('AUX_SEL', 'AUX_FAULT_N', 'DET_N', 'MAIN_DRY', 'AUX_DRY', 'ROLE_OK', 'MAIN_FAULT_N'))
POWER_REQUESTS = tuple(s + '_' + name for s in SIDES for name in ('RX_KILL', 'OUT_EN', 'AUX_EN'))
# Two series elements per ILIM, as required by the manufacturer's pin table.
# Nominal currents are 1.737 A source, 1.779 A sink and 1.801 A trunk.
ILIM = {'TX': ('8k06', '8k06'), 'RX': ('7k87', '7k87'), 'EXT': ('7k87', '7k68')}


class _Parts(g1._Parts):
    """Preserve G1 local power part numbers, pad order and mechanical seeds."""
    def add(self, prefix, value, fp, x, y, pins, **kw):
        if self.count[prefix] == 199:
            self.count[prefix] = 899  # the next free family starts at 1200
        if self.page == 'Root power' and value == 'SMAJ22A':
            return self.shield(x, y, 'BUS20')
        part = super().add(prefix, value, fp, x, y, pins, **kw)
        if self.page == 'Management':
            part.pins = {k: (pin, 'SYS5' if n == 'AON_IN' else n)
                         for k, (pin, n) in part.pins.items()}
            if part.ref == 'D302':
                part.note = 'Negative transient clamp at the local 5V management branch.'
        return part

    def shield(self, x, y, net):
        return self.add('D', 'TVS2200DRVR', WSON6, x, y,
                        u_pins('GND GND GND IN IN IN EP_GND', [G, G, G, net, net, net, G]),
                        height=.8, url=SCHEM+'tvs2200.pdf',
                        note='22 V standoff, 28.4 V clamp at the 40 A test pulse. '
                             'Check both polarities at the switch. Low-inductance return to GND.')

    def bulk(self, x, y, net, **kw):
        self.add('C', '10u 50V X7R', C1210, x, y, [net, G], height=2.5,
                 note='Adjacent switch bypass. Require >=4.7 uF effective over DC bias and temperature.', **kw)

    def supervisor(self, x, y, rail, mr, out, *, ct=None, pull='100k', supply=None, note=''):
        self.ic('TPS3808G33DBVR', S6, x, y, u_pins('RESET_N GND MR_N CT SENSE VDD',
                [out, G, mr, ct, rail, supply or rail]), 'tps3808',
                note=note or 'CT open, MR low resets immediately. 12..28 ms before release.')
        self.r(pull, x+3.3, y-.8, out, rail)
        self.cap(x+3.3, y+.8, supply or rail)

    def window(self, x, y, rail, key, sense, flag, divider, note):
        # Both open drains share one pullup. The resistor chain is ordered
        # from the monitored contact to ground. Thresholds use 400 mV.
        uv, ov = key+'_UV', key+'_OV'
        self.ic('TPS3700DDCR', TS6, x, y,
                u_pins('OUTA GND INA+ INB- VDD OUTB', [flag, G, uv, ov, rail, flag]),
                'tps3700', note=note)
        self.cap(x, y+2.55, rail)
        for i, (r, a, b) in enumerate(zip(divider, (sense, uv, ov), (uv, ov, G))):
            self.r(r+' 0.1%', x+3.2, y-1.45+1.45*i, a, b,
                   **({'fp': R06} if not i and sense.endswith(('MP', '20')) else {}))

    def schmitt(self, x, y, a, b):
        self.ic('SN74LVC2G17DBVR', S6, x, y, u_pins('1A GND 2A 2Y VCC 1Y',
                [a[0], G, b[0], b[1], A, a[1]]), 'sn74lvc2g17',
                note='Schmitt inputs with Ioff. Translate into AON3V3 only.')
        self.cap(x+3.1, y-.75, A)

    def four(self, logic, x, y, lhs, rhs, out, rail=B):
        self.quad(logic, x, y, [(s+'_'+lhs, s+'_'+rhs, s+'_'+out) for s in SIDES], rail)

    def source_gates(self, x, y, gates):
        # A failed or unconfigured FPGA releases its pins to pulldowns.
        # Use Schmitt inputs on these slow releases. Every input to this
        # device must already be in the AON domain (unlike the LVC11A).
        a, b, c = gates
        pins = u_pins('1A 1B 2A 2B 2C 2Y GND 3Y 3A 3B 3C 1Y 1C VCC',
                      [a[0], a[1], *b, G, c[3], *c[:3], a[3], a[2], A])
        self.ic('SN74HCS11PWR', PW14, x, y, pins, 'sn74hcs11')
        self.bypass14(x, y, A)


def _switch(p, key, kind, src, dst, enable, fault, x, y):
    """Single direction. A complementary device, if fitted, has its own EN and flag."""
    mid, ss, ilim, tap, ov, en = (key+'_'+n for n in ('MID', 'SS', 'ILIM', 'ITAP', 'VLIM', 'EN'))
    p.ic('LS2406ERQ23', 'G1:LS2406ERQ23', x, y,
         u_pins('NOSS DISCI DISCO EN NC IN MOUT OUT FLTB SS ILIM VLIM GND OUT MOUT IN',
                [G, G, G, en, None, src, mid, dst, fault, ss, ilim, ov, G, dst, mid, src]),
         LS_DOC, height=.8, lcsc='C5355481',
         roles={1:'input', 2:'input', 3:'input', 4:'input', 9:'open_collector'},
         note=kind+' true reverse blocking. FLTB open drain. NOSS=0 for controlled ramp. '
              'No loads on unprotected MOUT. SS 100 nF gives ~16.7 ms. VLIM ~21.84 V. '
              'Validate threshold spread, opposite-port bias, fast swap and thermal coordination.')
    p.r('2k2', x-3.1, y+.7, enable, en)
    p.r('22k', x-3.1, y-.7, en)
    p.r(ILIM[kind][0]+' 0.1%', x+3.2, y+.75, ilim, tap)
    p.r(ILIM[kind][1]+' 0.1%', x+5.6, y+.75, tap)
    p.r('182k 1%', x+3.2, y-.75, ov)
    p.cap(x+3.2, y+2.2, ss, '100n 16V X7R')
    p.cap(x-.1, y-2.9, src, '100n 50V X7R', fp=C06)
    p.cap(x-.1, y+2.9, dst, '100n 50V X7R', fp=C06)
    p.cap(x-3.1, y+2.35, mid, '100n 50V X7R', fp=C06,
          note='Keep the isolated MOUT bypass short. Do not join to another MOUT or rail.')


def _dry_reference(p, side):
    # A local reference prevents the 75 mV node from crossing the board.
    ref = side+'_DRY_REF'
    p.r('432k 0.1%', 28.1, 12, B, ref)
    p.r('10k 0.1%', 28.1, 13.6, ref)
    p.cap(28.1, 15.2, ref, '10n 16V')


def _dry_monitor(p, side):
    # TLV9032DSGR, TI SNOSDA3H Fig 4-4. Pin 9 is the grounded exposed pad.
    # Each edge has its own pair. Only digital indications run to the voter.
    n = side+'_'
    ref = n+'DRY_REF'
    p.ic('TLV9032DSGR', DSG8, 24.8, 13.8,
         u_pins('OUT1 IN1- IN1+ GND IN2+ IN2- OUT2 V+ EP_GND',
                [n+'M_WET', ref, n+'MV', G, n+'P_UV', ref, n+'A_WET', B, G]),
         'tlv9032', lcsc='C3658839', height=.8,
         roles={1:'output', 7:'output', 2:'input', 3:'input', 5:'input', 6:'input'},
         note='Local push-pull wet detectors. Reference ~74.7 mV. Check ~0.77 V MAIN and '
              '~0.67 V pilot thresholds, leakage, ground bounce and pickup.')
    p.cap(24.8, 11.6, B)


def _cold(p):
    p.group('Cold bias', face='B')
    # SYS5 is upstream of AON on both variants. It is only available after
    # the root ideal diode or a pilot-qualified receive path has delivered BUS20.
    p.diode('PMEG4010CEJ', SOD323F, 34.5, 80, 'SYS5', 'BOOT_RAW', height=1.1)
    p.ic('TPS70933DBVR', DBV, 30.2, 84, u_pins('IN GND EN NC OUT',
         ['BOOT_RAW', G, None, None, B]), 'tps709',
         note='Bias LDO only. EN internally pulled high. Check startup headroom at low line and cold.')
    # TPS709 SBVS186H pp. 13-14. EN sources 300 nA internally. Keep
    # local capacitance modest: every cold bypass charges through 280 ohms.
    p.cap(26, 85, 'BOOT_RAW', '470n 50V X7R', fp=C08, rot=180,
          note='Bias input. Retain at least 0.1 uF effective capacitance.')
    p.cap(34.4, 85, B, '2u2 16V X7R', fp=C08,
          note='At 3.3 V require >=1.5 uF effective locally and ESR <=0.2 ohm. Verify DC bias curve.')
    p.r('33k', 33.5, 83.2, B, 'ROOT_N')
    p.r('100k', 33.5, 86.7, 'PD_OK')
    p.r('47k', 26.8, 83, 'ROOT20')
    p.r('100k', 26.8, 86.5, 'ROOT20', 'ROOT_BASE')
    p.r('22k', 26.8, 88, 'ROOT_BASE')
    p.transistor(30.2, 88.6, 'ROOT_BASE', 'ROOT_ABSENT')
    p.r('47k', 33.5, 88.5, 'ROOT_ABSENT', B)
    p.supervisor(35.5, 75.4, B, B, 'BIAS_OK', ct='BIAS_CT', pull='56k 1%',
                 note='3.07 V supervisor. Delay single capture until after the 28 ms worst-case dry dwell.')
    p.cap(32.3, 73.9, 'BIAS_CT', '18n 10% 50V X7R', fp=C06, lcsc='C501840',
          url='https://www.lcsc.com/product-detail/C501840.html',
          note='FH 0603B183K500NT. Require 13.5..22.8 nF effective. Typical capture delay 103.4 ms.')
    # Drive each RC from a low impedance Schmitt output. Otherwise the POR
    # pullup and the two capacitors interact and can destroy the LE/OE margin.
    for i, (net, r, cap) in enumerate((('LE_DELAY', '47k', '10n 16V'), ('OE_DELAY', '100k', '33n 16V'))):
        p.r(r, 32.5, 75.6 + i*1.6, 'CAPTURE', net)
        p.cap(29.7, 75.6 + i*1.6, net, cap)
    p.tp(38.4, 80, 'BIAS_OK')
    p.tp(36.1, 83.3, B)

    p.group('Port voltage', face='B')
    _dry_reference(p, 'N')
    for i, side in enumerate(SIDES[:2]):
        p.group('Port voltage', i, 'B')
        _dry_monitor(p, side)
    p.group('Port voltage', face='B')
    p.four('SN74HCS32', 18.5, 35, 'A_WET', 'M_WET', 'OCC')
    p.four('SN74HCS32', 27.0, 35, 'DS1', 'DS2', 'DET_OPEN')
    p.inv('SN74HCS14', 27, 42.9, [(s+'_M_WET', s+'_MD') for s in SIDES] +
          [('ROOT_N', 'ROOT_STRAP'), ('ROOT_ABSENT', 'ROOT_PRESENT')])
    p.inv('SN74HCS14', 18.5, 43, [(s+'_DET_OPEN', s+'_PRESENT') for s in SIDES] +
          [('LE_DELAY', 'DECODE_LE'), ('OE_DELAY', 'DECODE_OFF')])
    p.quad('SN74HCS08', 18.5, 51, [
        ('ROOT_N', 'ROOT_ABSENT', 'EDGE_ROLE'), ('ROOT_STRAP', 'ROOT_PRESENT', 'CORE_ROLE'),
        ('BIAS_OK', 'EDGE_ROLE', 'EDGE_ARM'), ('BIAS_OK', 'CORE_ROLE', 'ROOT_ALLOW')])

    p.group('Parent latch', face='B')
    p.four('SN74HCS08', 18.5, 59, 'VALID', 'MD', 'CAND')
    p.quad('SN74HCS08', 27, 59, [(s+'_VALID', 'RX_ALLOW', s+'_CLR_N') for s in SIDES])
    decoder = {1: ('LE', 'DECODE_LE'), 23: ('E_N', 'DECODE_OFF'), 12: ('GND', G), 24: ('VCC', B)}
    codes = {1 << i: s + '_STROBE' for i, s in enumerate(SIDES)}
    for i, pad in enumerate((2, 3, 21, 22)):
        decoder[pad] = ('A'+str(i), SIDES[i]+'_OCC')
    for i, pad in enumerate((11, 9, 10, 8, 7, 6, 5, 4, 18, 17, 20, 19, 14, 13, 16, 15)):
        decoder[pad] = ('Q'+str(i), codes.get(i))
    p.ic('74HC4514PW', PW24, 26.8, 50.1, decoder, NXP+'74HC_HCT4514.pdf',
         note='LE goes low before E_N goes low. Only a single occupied edge has a connected output.')
    p.cap(29.6, 55.2, B)

    def ff(s):
        return tuple(s + '_' + key for key in ('CLR_N', 'DWELL', 'STROBE', 'LAT', 'LAT_N'))
    p.dff(18.5, 67, ff('N'), ff('E'))
    p.dff(27, 67, ff('S'), ff('W'))
    # Only the selected side may use the common receive timer. Its two
    # qualifiers are the role window and the wired-AND of MAIN window + FLTB.
    p.four('SN74HCS08', 35.5, 67, 'LAT', 'ROLE_WIN', 'RX_ROLE')
    p.quad('SN74HCS32', 35.5, 59, [
        ('N_RX_ROLE', 'E_RX_ROLE', 'ROLE_NE'), ('S_RX_ROLE', 'W_RX_ROLE', 'ROLE_SW'),
        ('ROLE_NE', 'ROLE_SW', 'RX_LINK'), ('RX_READY', 'ROOT_ALLOW', 'PATH_OK_HW')])
    p.quad('SN74HCS32', 35.5, 51, [
        ('N_RX_SAFE', 'E_RX_SAFE', 'SAFE_NE'), ('S_RX_SAFE', 'W_RX_SAFE', 'SAFE_SW'),
        ('SAFE_NE', 'SAFE_SW', 'RX_WAIT'), (G, G, None)])
    p.supervisor(34, 45, B, 'RX_WAIT', 'RX_READY', pull='120k 1%',
                 note='Hold off until the selected MAIN and ROLE are stable. Reset on any loss.')
    p.quad('SN74HCS08', 35.5, 39, [(s+'_RX_SAFE', 'RX_READY', s+'_TAKE') for s in SIDES])
    p.inv('SN74HCS14', 43.9, 59, [('RX_WAIT', 'RX_LOST'), ('RX_LINK', 'ROLE_LOST'),
          ('BIAS_OK', 'POR_N'), ('POR_N', 'CAPTURE'), (G, None), (G, None)])
    # A falling role or receive grant latches a veto. Neither flag is used
    # as an asynchronous preset. At POR both clocks are already high.
    p.dff(43.9, 67,
          ('EDGE_ARM', B, 'ROLE_LOST', None, 'LINK_ARMED'),
          ('EDGE_ARM', B, 'RX_LOST', None, 'RX_ARMED'))
    p.quad('SN74HCS08', 44, 51, [
        ('LINK_ARMED', 'RX_ARMED', 'RX_UNTRIPPED'), ('RX_UNTRIPPED', 'EDGE_ARM', 'RX_ALLOW'),
        (G, G, None), (G, G, None)])


def _interlock(p):
    p.group('Power grants', face='B')
    # Translate only toward the powered management domain. The cold island
    # must remain autonomous while AON and the guard I/O buffers are off.
    p.ic('SN74LVC244APWR', PW20, 77.4, 35.6,
         v244([s+suffix for suffix in ('_LAT', '_LAT_N') for s in SIDES],
              [s+suffix for suffix in ('_AUX_SEL', '_CHILD') for s in SIDES], vcc=A),
         'sn74lvc244a', note='CHILD means not selected as a parent. It is not an output grant.')
    p.cap(80.2, 39.9, A)
    monitor = [(s+'_'+src, s+'_'+dst) for src, dst in
               [('A_WET', 'AUX_DRY'), ('M_WET', 'MAIN_DRY'), ('PRESENT', 'DET_N')] for s in SIDES]
    p.inv('SN74LV14A', 86, 35.6, monitor[:6], A)
    p.inv('SN74LV14A', 86, 43.7, monitor[6:], A)
    p.schmitt(76.8, 43.3, ('LOCAL_PG', 'BUCK_OK'), ('PD_OK', 'PD_CLEAN'))
    p.ic('SN74LVC1G32DBVR', DBV, 76.8, 47.9,
         u_pins('A B GND Y VCC', ['EDGE_ARM', 'PD_CLEAN', G, 'ROLE_EXPORT', A]),
         'sn74lvc1g32')
    p.cap(79.8, 47.2, A)
    p.triple(86, 51.8, [
        ('BUCK_OK', 'PATH_OK_HW', 'CAPTURE', 'MAIN_GOOD'),
        ('MAIN_GOOD', 'ROLE_EXPORT', 'EXT_CLEAN', 'EXT_SAFE'),
        ('EXT_ARMED', 'V_ARMED', 'EXT_PASS', 'EXT_ON')])
    p.r('47k', 80.5, 50.1, 'MAIN_GOOD')
    # Separate pulldown and pullup keys. Only the selected receiver closes
    # its pulldown. Other sides can advertise source only with active pilot.
    for i, (rail, sel, key, reference) in enumerate(((B, 'LAT', 'RD', G), (A, 'A_TX', 'RP', A))):
        y = 56.3 + 8.1*i
        channels = [(s+'_'+sel, s+'_'+key, reference) for s in SIDES]
        p.ic('TMUX1511PWR', PW14, 77.4, y, protected_switch(channels, rail), 'tmux1511',
             note='Powered-off protected ROLE selection. Four independent contacts, one pole per edge.')
        p.bypass14(77.4, y, rail)
    p.four('SN74HCS08', 86, 59.9, 'MAIN_DRY', 'AUX_DRY', 'BOTH_DRY', A)
    # Pilot voltage is allowed to ramp before low-voltage fault reporting.
    # The series resistor limits the short from the first instant of command.
    p.inv('SN74HCS14', 86, 68, [(s+'_A_CHECK', s+'_A_BLANK') for s in SIDES] +
          [('EXT_DWELL', 'EXT_LOST'), ('EXT_VALID', 'V_LOST')], A)
    p.four('SN74HCS32', 77.4, 72.5, 'A_BLANK', 'PILOT_OK', 'AUX_FAULT_N', A)
    # Only the actual upstream port can legitimately reverse-bias its TX
    # switch. Use U330's AON-domain copy of LAT. Masking every idle port
    # with !A_TX would hide a latched INA226 ALERT from the guard at ACK.
    # The raw TX flag still inhibits the local MAIN latch independently.
    p.four('SN74HCS32', 86, 76.1, 'AUX_SEL', 'TX_FLT_N', 'MAIN_FAULT_N', A)
    # These gates combine only fast signals. The INA226/LS2406E open drain
    # is conditioned by a Schmitt input, separately from the command line.
    p.four('SN74HCS08', 68.9, 66.4, 'A_TX', 'TX_FLT_N', 'TX_CLEAN', A)
    p.four('SN74HCS08', 68.9, 58.3, 'TX_CLEAN', 'PILOT_OK', 'TX_ARM', A)

    p.group('Main outputs')
    _switch(p, 'TRUNK', 'EXT', 'BUS20', 'EXPORT20', 'EXT_POST', 'EXT_FLT_N', 71.4, 53.5)
    p.bulk(66, 53.5, 'BUS20', rot=90)
    p.bulk(71.4, 59.4, 'EXPORT20')
    p.shield(66.1, 58.1, 'EXPORT20')
    p.r('22k', 76.8, 52.8, 'EXT_FLT_N', A)
    p.r('10k 1% 0.125W', 77, 58.8, 'EXPORT20', fp=R06)
    p.tp(66.5, 61.4, 'EXPORT20')
    p.window(63, 55.8, A, 'EXT', 'EXPORT20', 'EXT_SNS', ('340k', '3k40', '6k34'),
             'Actual extension voltage window ~14.36..22.07 V. A loss after first valid is latched.')
    p.r('33k', 62.4, 53.2, 'EXT_POST', 'EXT_SNS')
    p.schmitt(63, 50, ('EXT_SNS', 'EXT_VALID'), ('EXT_FLT_N', 'EXT_CLEAN'))
    p.r('47k', 66, 50.8, 'PWR_FAULT_N')
    p.supervisor(69, 47, A, 'SYS5', 'EXT_POR', ct='EXT_CT', pull='10k', supply='SYS5',
                 note='SYS5 powered AON supervisor. 130 pF gives 0.75..1.75 ms, earlier than EXT_DWELL.')
    p.cap(66, 46.4, 'EXT_CT', '130p 5% 50V C0G')
    p.supervisor(74.6, 47, A, 'EXT_SAFE', 'EXT_DWELL', pull='22k')
    p.dff(80.4, 53.5,
          ('EXT_POR', A, 'EXT_LOST', None, 'EXT_ARMED'),
          ('EXT_POR', A, 'V_LOST', None, 'V_ARMED'), A)


def _port(p, side, turn):
    n = side+'_'
    aux, main = n+'APWR', n+'MP'
    p.group('Edge '+side+' power', turn)
    for point, bus, xy in [('MAIN', main, (30, 14.7)), ('AUX', aux, (30, 9))]:
        p.r('20m 1% CRF1206-FZ-R020ELF', *xy, bus, n+point, fp=R12, url=SHUNT,
            note='1 W metal strip. Kelvin pad 1 positive for export. Separate sense traces at pad edges.')
    p.shield(25.5, 14.7, main)
    p.diode('PMEG4010CEJ', SOD323F, 25.5, 12.3, G, main, height=1.1,
            note='Negative kick clamp. Check transient current and undershoot at both IN and OUT.')
    # Two opposite back-to-back devices permit direction-qualified power
    # without forward body-diode paths, even if the other board powers first.
    _switch(p, n+'TXLS', 'TX', 'EXPORT20', main, n+'TX_POST', n+'TX_FLT_N', 18.6, 17.5)
    _switch(p, n+'RXLS', 'RX', main, 'BUS20', n+'RX_POST', n+'RX_SAFE', 18.6, 25.4)
    p.r('22k', 24.2, 16.6, n+'TX_FLT_N', A,
        note='LS2406E FLTB and optional active-low INA226 ALERT. No pull into BOOT.')
    p.bulk(13.1, 17.5, 'EXPORT20', rot=90)
    p.bulk(13.1, 25.4, 'BUS20', rot=90)
    p.bulk(23, 21.5, main)
    # Neither QOD nor the pilot output capacitor is on the contact side.
    # In particular the switch's pulsed 3 A protection is not the pilot limit.
    p.ic('TPS22919DCKR', SC70, 18.8, 7.9, u_pins('IN GND ON NC QOD OUT',
         ['PILOT5', G, n+'A_TX', None, n+'A_SEND', n+'A_SEND']), 'tps22919',
         lcsc='C2149796', height=1.1,
         note='QOD on isolated local side. External 280 ohm resistor limits the connector, not internal ISC.')
    p.cap(15.5, 6.8, 'PILOT5', '1u 10V X7R', fp=C06, rot=90)
    p.cap(15.5, 9.6, n+'A_SEND')
    p.r('22k', 18.8, 10.1, n+'A_TX')
    p.r('280R 1% 0.25W', 22.2, 7.9, n+'A_SEND', n+'A_LIMIT', fp=R08,
        note='Pilot short at 5.5 V: <=19.85 mA, <=110 mW. Check resistor temperature derating.')
    p.diode('PMEG4010CEJ', SOD323F, 26, 8.1, n+'A_LIMIT', aux,
            height=1.1, note='Blocks reverse power into a disabled source and its QOD resistor.')
    p.diode('SMAJ6.0A', 'Diode_SMD:D_SMA', 32.2, 11.8, G, aux, height=2.3, url=TVS,
            note='Unidirectional pilot transient suppression. Not rated for sustained 20 V misalignment.')
    p.r('33k', 26, 10, aux, note='Connector drain. Verify reverse leakage and wet indication at high temperature.')
    p.diode('PMEG4010CEJ', SOD323F, 26, 6, aux, 'BOOT_RAW', height=1.1,
            note='Diode OR for cold identification only. No path to SYS5 or AON.')
    p.r('4k7 1%', 29.5, 17.6, n+'ROLE', n+'RP')
    p.r('4k7 1%', 29.5, 19, n+'ROLE', n+'RD')

    p.group('Edge '+side+' receive', turn, 'B')
    # Contacts close to the opposite RET. Neither DET may force a high
    # voltage onto a logic input. Any open circuit withdraws PRESENT.
    for i, key in enumerate(('DET_S', 'DET2_S')):
        pin = n+'DS'+str(i+1)
        p.r('10k', 28.4, 6.1+1.45*i, n+key, pin)
        p.r('220k 1%', 31.1, 6.1+1.45*i, pin, B,
            note='Check open-contact leakage and pullup RC vs the actual DET-first separation interval.')
    p.r('6k34 0.1% 0.125W', 28.7, 9.1, main, n+'MV', fp=R06,
        note='Also drains contact capacitance. Residual charge does not vanish at switch-off.')
    p.r('681R 0.1%', 28.7, 10.6, n+'MV')
    # WET is actively driven. If the comparator is missing, these resistors
    # pull the downstream inputs towards occupied, including with AON off.
    p.r('120k 1%', 28.7, 12.1, n+'A_WET', B)
    p.r('120k 1%', 28.7, 13.6, n+'M_WET', B)
    p.window(23, 7.7, B, n+'P', aux, n+'VALID', ('100k', '4k32', '8k25'),
             'Pilot ~3.58..5.46 V. Both DET contacts required. Present independently of SYS5 takeover.')
    p.r('68k', 26, 12.1, n+'PRESENT', n+'VALID')
    p.window(17, 7.7, B, n+'R', n+'ROLE', n+'ROLE_WIN', ('340k', '56k2', '93k1'),
             'ROLE ~1.31..2.10 V. Matched 4k7 / 4k7 nominal ~1.63 V including both divider loads.')
    p.r('68k', 20, 12.1, n+'PRESENT', n+'ROLE_WIN')
    p.window(11, 7.7, B, n+'M', main, n+'RX_SAFE', ('340k', '3k40', '6k34'),
             'Receive MAIN ~14.36..22.07 V, wire-AND with RX FLTB and selected role.')
    p.r('47k', 14, 12.1, n+'RX_ROLE', n+'RX_SAFE')
    p.supervisor(24.7, 17.3, B, n+'CAND', n+'DWELL', pull='470k 1%',
                 note='12..28 ms dry MAIN + dual DET + valid pilot before a single POR sample.')
    # Hardware revoke remains effective with AON off. The MCU/FPGA side
    # can only sink VALID via this transistor, never supply it.
    p.r('22k', 11.6, 14.4, n+'RX_KILL')
    p.r('22k', 11.6, 15.9, n+'RX_KILL', n+'VETO')
    p.r('100k', 11.6, 17.4, n+'VETO')
    p.transistor(15, 16, n+'VETO', n+'VALID')
    p.schmitt(19.8, 16.5, (n+'ROLE_WIN', n+'ROLE_OK'), (n+'VALID', n+'PILOT_OK'))
    # A held request cannot re-clock either flip-flop. RAW request loss
    # resets Q through a separate fast path. Each RC delays only the clock.
    for i, (req, clock) in enumerate((('AUX_EN', 'A_CLK'), ('OUT_EN', 'M_CLK'))):
        # AUX_EN also drives MR with a 70k minimum internal pullup.
        p.r('4k7', 11.5, 20.5+1.5*i, n+req)
        p.r('22k', 14, 20.5+1.5*i, n+req, n+clock)
        p.cap(16.5, 20.5+1.5*i, n+clock, '1n 5% 50V C0G')
    p.supervisor(11.1, 25.2, A, n+'AUX_EN', n+'A_CHECK', pull='22k', ct=n+'A_CT',
                 note='10 nF gives ~57.6 ms typical pilot blanking. The 280 ohm limit is always active.')
    p.source_gates(21.1, 24.4, [
        (n+'CHILD', n+'ATTACHED', 'PWR_FAULT_N', n+'SOURCE_OK'),
        (n+'SOURCE_OK', n+'AUX_EN', n+'AUX_FAULT_N', n+'A_CLEAR'),
        (n+'TX_ARM', n+'OUT_EN', n+'ROLE_OK', n+'M_CLEAR')])
    p.dff(29.6, 24.4,
          (n+'A_CLEAR', n+'BOTH_DRY', n+'A_CLK', n+'A_TX', None),
          (n+'M_CLEAR', n+'MAIN_DRY', n+'M_CLK', n+'M_DRIVE', None), A)


def _por_gates(p):
    """Final authorization is independent of undefined CMOS outputs at low VCC."""
    p.group('Power grants', face='B')
    # The 3.07 V supervisor monitors AON but is already powered by SYS5.
    # Its open drain is pulled up only to AON. A 0.4 V reset low divides
    # to <0.28 V (TPS22919 VIL <=0.35 V). QOD drains the common pilot feed.
    p.ic('TPS22919DCKR', SC70, 56, 50, u_pins('IN GND ON NC QOD OUT',
         ['SYS5', G, 'PILOT_GATE', None, 'PILOT5', 'PILOT5']), 'tps22919',
         lcsc='C2149796', height=1.1, note='Remove all pilot source power when AON is below reset.')
    p.r('68k 1%', 52.9, 49.3, 'EXT_POR', 'PILOT_GATE')
    p.r('150k 1%', 52.9, 50.8, 'PILOT_GATE')
    p.cap(56, 47.7, 'SYS5', '1u 10V X7R', fp=C06)
    p.cap(56, 52.3, 'PILOT5')
    # Isolate every switch EN while its controlling logic is outside spec.
    # The receiving gates operate from BOOT even if SYS5 never rises. The
    # 22k resistor after every gate is a physical off path, not an IC default.
    for rail, sel, drive, post, x, y in ((B, 'BIAS_OK', 'TAKE', 'RX_POST', 51.5, 66.4),
                                         ('SYS5', 'EXT_POR', 'M_DRIVE', 'TX_POST', 60.4, 66.4)):
        pins = protected_switch([(sel, s+'_'+drive, s+'_'+post) for s in SIDES], rail)
        p.ic('TMUX1511PWR', PW14, x, y, pins, 'tmux1511',
             note='Active-high power-good gate. Powered-off protection. One independent EN per channel.')
        p.bypass14(x, y, rail)
    p.ic('TMUX1101DCKR', 'Package_TO_SOT_SMD:SOT-353_SC-70-5', 59.8, 50,
         u_pins('D S GND SEL VDD', ['EXT_POST', 'EXT_ON', G, 'EXT_POR', A]), 'tmux1101',
         lcsc='C2673506', height=1.1, roles={1:'bidirectional', 2:'bidirectional', 4:'input'},
         note='Normally open. SEL high only after AON qualifies. Both analog nodes are AON referenced.')
    p.cap(62.2, 50, A)


def populate(c):
    """Populate power only. E32, ESD, ID switches, INA226 and guard are in base_g2."""
    assert SIDES == ('N', 'E', 'S', 'W')
    p = _Parts(c)
    g1._root_and_buck(p)
    g1._low_voltage(p)
    _cold(p)
    _interlock(p)
    for turn, side in enumerate(SIDES):
        _port(p, side, turn)
    p.group('Power grants', face='B')
    p.inv('SN74HCS14', 60.4, 58.3, [(s+'_DET_N', s+'_ATTACHED') for s in SIDES] +
          [('EXT_LOST', 'EXT_PASS'), ('V_LOST', 'EXT_WINDOW')], A)
    _por_gates(p)
    # Preserve the physical part numbering of the four identical stages.
    for turn, side in enumerate(SIDES):
        p.group('Edge '+side+' receive', turn, 'B')
        p.cap(14.4, 22.9, side+'_A_CT', '10n 16V X7R',
              note='Pilot start timer. Require 8.2..11.5 nF effective. Keep adjacent to pin 4.')
    p.group('Power grants', face='B')
    p.ic('SN74LVC1G11DBVR', S6, 64.2, 54.1, u_pins('A GND B Y VCC C',
         ['EXT_WINDOW', G, 'EXT_ON', 'PWR_FAULT_N', A, 'BASE_OK']), 'sn74lvc1g11',
         note='Extension-ready gate only. BASE_OK is independent of this output. '
              'A latched extension trip revokes grants even with residual charge on EXPORT20.')
    p.cap(67.3, 53.3, A)
    # Append extra edge circuits here to keep all four power stages stable.
    for turn, side in enumerate(SIDES[1:], 1):
        p.group('Port voltage', turn, 'B')
        _dry_reference(p, side)
        if turn > 1:
            _dry_monitor(p, side)


def _logic(c):
    """Read the actual package pins. Evaluate steady gates, not analog delay or metastability."""
    from itertools import product
    rules, dffs = {}, {}

    def add(pin, op, *sources):
        if pin is not None:
            assert pin not in rules, pin
            rules[pin] = (op, sources)

    for part in c.parts.values():
        v = part.value
        if not (v.startswith('SN74') or v == '74HC132PW,118'):
            continue
        q = {int(i): net for i, (_, net) in part.pins.items()}
        if v == '74HC132PW,118':
            for a, b, y in ((1, 2, 3), (4, 5, 6), (9, 10, 8), (12, 13, 11)):
                add(q[y], lambda inputs: not all(inputs), q[a], q[b])
        elif v in ('SN74HCS08PWR', 'SN74HCS32PWR'):
            for a, b, y in ((1, 2, 3), (4, 5, 6), (9, 10, 8), (12, 13, 11)):
                add(q[y], all if '08' in v else any, q[a], q[b])
        elif v in ('SN74HCS11PWR', 'SN74LVC11APWR'):
            for a, b, d, y in ((1, 2, 13, 12), (3, 4, 5, 6), (9, 10, 11, 8)):
                add(q[y], all, q[a], q[b], q[d])
        elif v in ('SN74HCS14PWR', 'SN74LV14APWR'):
            for a, y in ((1, 2), (3, 4), (5, 6), (9, 8), (11, 10), (13, 12)):
                add(q[y], lambda x: not any(x), q[a])
        elif v == 'SN74LVC244APWR':
            assert q[1] == q[19] == G
            for i in range(4):
                add(q[18-2*i], all, q[2+2*i])
                add(q[9-2*i], all, q[11+2*i])
        elif v == 'SN74LVC2G17DBVR':
            add(q[6], all, q[1])
            add(q[4], all, q[3])
        elif v == 'SN74LVC1G32DBVR':
            add(q[4], any, q[1], q[2])
        elif v == 'SN74LVC1G11DBVR':
            add(q[4], all, q[1], q[3], q[6])
        elif v == 'SN74HCS74PWR':
            assert q[4] == q[10] == q[14]
            for clear, d, clk, out, neg in ((1, 2, 3, 5, 6), (13, 12, 11, 9, 8)):
                dffs[q[out] or q[neg]] = (q[clear], q[d], q[clk])
                if q[out] and q[neg]:
                    add(q[neg], lambda x: not any(x), q[out])
        else:
            raise AssertionError(v)

    def test(**inputs):
        state = {G: False, B: True, A: True, **inputs}

        def read(net):
            if net not in state:
                op, args = rules[net]
                state[net] = op([read(src) for src in args])
            return state[net]
        return read

    for n in (s+'_' for s in SIDES):
        assert dffs[n+'LAT'] == (n+'CLR_N', n+'DWELL', n+'STROBE')
        assert dffs[n+'A_TX'] == (n+'A_CLEAR', n+'BOTH_DRY', n+'A_CLK')
        assert dffs[n+'M_DRIVE'] == (n+'M_CLEAR', n+'MAIN_DRY', n+'M_CLK')
        # Arm only on a fresh clock. Test clearance and data separately:
        # a wet contact must not invalidate the running Q once it is live.
        for bits in product((False, True), repeat=7):
            selected, open1, open2, base, aux, wet_a, wet_m = bits
            read = test(PWR_FAULT_N=base, **{n+'LAT':selected, n+'DS1':open1, n+'DS2':open2,
                        n+'AUX_EN':aux, n+'A_WET':wet_a, n+'M_WET':wet_m,
                        n+'A_CHECK':False, n+'VALID':False})
            assert read(n+'DET_N') == (open1 or open2)
            assert read(n+'A_CLEAR') == (base and aux and not (selected or open1 or open2))
            assert read(n+'BOTH_DRY') == (not (wet_a or wet_m))
        for bits in product((False, True), repeat=7):
            selected, pilot, check, valid, role, main, flag = bits
            read = test(**{n+'LAT':selected, n+'A_TX':pilot, n+'A_CHECK':check, n+'VALID':valid,
                        n+'ROLE_WIN':role, n+'OUT_EN':main, n+'TX_FLT_N':flag})
            assert read(n+'M_CLEAR') == (pilot and valid and role and main and flag)
            assert read(n+'AUX_FAULT_N') == (not check or valid)
            assert read(n+'MAIN_FAULT_N') == (selected or flag)
        # VALID includes the dual contact gate, pilot window and RX_KILL.
        # RX_SAFE is the wired-AND of the selected role, MAIN window and FLTB.
        for bits in product((False, True), repeat=8):
            open1, open2, pilot, kill, role, main, flag, dwell = bits
            valid = test(**{n+'DS1':open1, n+'DS2':open2})(n+'PRESENT') and pilot and not kill
            read = test(ROOT_N=True, ROOT_ABSENT=True, BIAS_OK=True, LINK_ARMED=True, RX_ARMED=True,
                        **{n+'VALID':valid})
            selected = read(n+'CLR_N')  # previously selected, no new strobe
            link = test(**{n+'LAT':selected, n+'ROLE_WIN':role})(n+'RX_ROLE')
            read = test(RX_READY=dwell, **{n+'RX_SAFE':link and main and flag})
            assert read(n+'TAKE') == (not (open1 or open2 or kill) and pilot and role and main and flag and dwell)
    # During reception the opposite, disabled transmitter can report reverse
    # current. Its FLTB must not veto the parent. A receiver not selected
    # as parent contributes zero to RX_WAIT, regardless of its own FLTB.
    for parent in SIDES:
        for flags in range(16):
            inputs = {}
            for i, s in enumerate(SIDES):
                n = s+'_'
                inputs.update({n+'LAT':s == parent, n+'ROLE_WIN':True,
                               n+'A_TX':False, n+'TX_FLT_N':bool(flags & (1 << i))})
            selected = test(**inputs)
            for i, s in enumerate(SIDES):
                n = s+'_'
                assert selected(n+'MAIN_FAULT_N') == (s == parent or bool(flags & (1 << i)))
                assert selected(n+'RX_ROLE') == (s == parent)
                inputs[n+'RX_SAFE'] = selected(n+'RX_ROLE') and (s == parent or bool(flags & (1 << i)))
            read = test(RX_READY=True, **inputs)
            assert not read('RX_LOST')
            assert [s for s in SIDES if read(s+'_TAKE')] == [parent]
    # A falling link or power-valid signal produces a rising veto clock.
    # Each veto has D tied high and only a POR can release its inverted Q.
    for q, clr, clk in (('LINK_ARMED', 'EDGE_ARM', 'ROLE_LOST'), ('RX_ARMED', 'EDGE_ARM', 'RX_LOST'),
                        ('EXT_ARMED', 'EXT_POR', 'EXT_LOST'), ('V_ARMED', 'EXT_POR', 'V_LOST')):
        assert dffs[q] == (clr, B if clr == 'EDGE_ARM' else A, clk)
    for occupied in range(16):
        read = test(**{s+'_RX_SAFE':bool(occupied & (1 << i)) for i, s in enumerate(SIDES)},
                    **{s+'_RX_ROLE':bool(occupied & (1 << i)) for i, s in enumerate(SIDES)})
        assert read('RX_LOST') == read('ROLE_LOST') == (occupied == 0)
    for bits in product((False, True), repeat=6):
        root_n, absent, por, link_ok, rx_ok, ready = bits
        read = test(ROOT_N=root_n, ROOT_ABSENT=absent, BIAS_OK=por,
                    LINK_ARMED=link_ok, RX_ARMED=rx_ok, RX_READY=ready)
        assert read('RX_ALLOW') == (root_n and absent and por and link_ok and rx_ok)
        assert read('PATH_OK_HW') == (ready or (por and not root_n and not absent))
    for bits in product((False, True), repeat=7):
        arm, voltage, dwell, clean, valid, pd, base = bits
        read = test(BASE_OK=base, EXT_ARMED=arm, V_ARMED=voltage, EXT_DWELL=dwell, EXT_FLT_N=clean,
                    EXT_SNS=valid, PD_OK=pd, ROOT_N=False, ROOT_ABSENT=False, BIAS_OK=True,
                    RX_READY=False, LOCAL_PG=True, **({'CAPTURE': True} if 'CAPTURE' in dffs else {}))
        assert read('MAIN_GOOD')  # local power unaffected by export state
        assert read('EXT_SAFE') == (clean and pd)
        assert read('EXT_ON') == (arm and voltage and dwell)
        assert read('PWR_FAULT_N') == (valid and arm and voltage and dwell and base)

    # 4514 truth table sampled once after the independent port dwell.
    mux = next(a for a in c.parts.values() if a.value == '74HC4514PW')
    q = {int(i): n for i, (_, n) in mux.pins.items()}
    assert (q[1], q[23]) == ('DECODE_LE', 'DECODE_OFF')
    for pilot, main in product(range(16), repeat=2):
        read = test(**{s+'_A_WET':bool(pilot & (1 << i)) for i, s in enumerate(SIDES)},
                    **{s+'_M_WET':bool(main & (1 << i)) for i, s in enumerate(SIDES)},
                    **{s+'_VALID':bool(pilot & (1 << i)) for i, s in enumerate(SIDES)})
        code = sum(1 << i for i, pad in enumerate((2, 3, 21, 22)) if read(q[pad]))
        strobe = q[(11, 9, 10, 8, 7, 6, 5, 4, 18, 17, 20, 19, 14, 13, 16, 15)[code]]
        latched = [s for s in SIDES if strobe == s+'_STROBE' and read(s+'_CAND')]
        expected = [SIDES[pilot.bit_length()-1]] if not main and pilot in (1, 2, 4, 8) else []
        assert latched == expected, (pilot, main, latched, expected)


def _corners():
    """Static screens, not an SOA, minimum dwell or hot-leakage certification."""
    from itertools import product
    # TPS3700 SBVS187G p6, thresholds and each comparator input bias.
    # Solve the two adjacent-node KCL equations, including loading of
    # the other sense input. Treat the specified biases as corner bounds.
    for name, resistors, required in (
        ('ROLE', (340000, 56200, 93100), (1.46, 1.80)),
        ('pilot', (100000, 4320, 8250), (3.8, 5.25)),
        ('MAIN', (340000, 3400, 6340), (14.8, 21.0))):
        for polarity, limits in [('rise', (.396, .404)), ('fall', (.387, .400))]:
            bounds = []
            for cases in product((.999, 1.001), repeat=3):
                high, mid, low = (r*t for r, t in zip(resistors, cases))
                for v, iu, io in product(limits, (-25e-9, 25e-9), (-15e-9, 15e-9)):
                    uv = v + high*(v/(mid+low) + iu + io*low/(mid+low))
                    ov = v + (high+mid)*(v/low+io) + high*iu
                    assert uv < required[0] < required[1] < ov
                    bounds.append((uv, ov))
            print(name, polarity, *(f'{min(b):.3f}..{max(b):.3f} V' for b in zip(*bounds)))
    # Matched, open, two sinks and two sources, with two parallel ladders.
    for supply, rp, rd, ladder, leakage in product((3.135, 3.465), (4653, 4747), (4653, 4747),
                                                   (489300*.999, 489300*1.001), (-10e-6, 10e-6)):
        def level(sources, sinks):
            return (sources*supply/rp+leakage)/(sources/rp+sinks/rd+2/ladder)
        assert 1.46 < level(1, 1) < 1.80
        assert min(level(2, 0), level(1, 0)) > 2.15
        assert max(level(0, 2), level(0, 1)) < 1.25
    assert 5.5/(280*.99) < .020 and 5.5**2/(280*.99) < .110
    assert .4*151.5/(151.5+67.32) < .35  # pilot switch ON, supervisor held low
    assert 3.0*100/(100+68*1.01) > 1.0
    assert 3.6 * (4.7*1.01)/(70+4.7*1.01) < .25  # open FPGA output vs supervisor MR
    for kind, parts in ILIM.items():
        nominal = 28/sum(float(r.replace('k', '.')) for r in parts)
        # LS2406E specifies +/-10% at 1, 3 and 5 A test points only.
        # Do not use this interpolation as a guaranteed trip or grading.
        assert 1.5 < nominal*.90/1.001 < nominal*1.10/.999 < 2
        print(f'{kind} current limit {nominal:.3f} A nominal, requires lot and thermal characterization.')


def _pilot_budget(c, *, feed=4.75, copper_ohm=None):
    """Low-line design screen at up to 85 C. Not guaranteed cold-start limits.

    The simultaneous maxima are intentionally pessimistic for listed loads.
    Missing DC, transient, low-temperature and leakage limits are explicit
    fixture targets. Only one peer drives pilot. Other pairs can have closed
    DET contacts but no power. The 1-wire part is powered from the IDQ master.
    """
    from math import log1p
    # TPS3808 SBVS050N pp. 6-7, 11. Use maximum hysteresis AND maximum
    # threshold. The CT estimate interpolates the test-point spread.
    rising = 3.07 * 1.015 * 1.025
    falling = 3.07 * .985
    # These are two DIFFERENT timers. The source blanks its low-voltage
    # warning only until the pilot is stable. The receiver samples DWELL
    # only once, so the earliest capture must follow the latest qualifier.
    # Effective capacitances and the delay interpolations are fixture
    # assumptions, not manufacturer min/max limits at these CT values.
    timing = {a.pins['1'][1]: a.value for a in c.parts.values()
              if a.ref.startswith('C') and a.pins['2'][1] == G}
    assert all(timing[s+'_A_CT'] == '10n 16V X7R' for s in SIDES)
    assert timing['BIAS_CT'] == '18n 10% 50V X7R'
    blank_min = (8.2/175 + .0005)*.60
    capture_min = (13.5/175 + .0005)*.60
    capture_max = (22.8/175 + .0005)*1.40
    assert .025 < blank_min < capture_min < capture_max < .19
    # Pullups must reach the receiving logic's high threshold even with
    # missing WET drivers. Maximum LV14A Ioff 5 uA + 2 HCS inputs at 1 uA
    # each. With AON on, LV14A input current drops to 1 uA. BIAS_OK also
    # sees four TMUX1511 SEL inputs, each budgeted at 2 uA.
    for kohm, leakage_ua in ((120, 7), (470, 1.3), (120, 5.3), (56, 11.3)):
        assert falling - kohm*1.01*leakage_ua/1000 > .70*falling
    assert falling - 120*1.01*3/1000 > .70*3.465
    # TPS709 SBVS186H pp. 5, 13-14. EN is internally pulled up. The
    # arithmetic below includes the second cold TMUX (identity page).
    caps = Counter(a.value for a in c.parts.values() if a.ref.startswith('C')
                   and a.pins['1'][1] in (B, 'BOOT_RAW') and a.pins['2'][1] == G)
    assert caps == {'100n 10V':41, '2u2 16V X7R':1, '470n 50V X7R':1}
    cold_cap = (2.2 + .47 + (caps['100n 10V']+1)*.1) * 1.20e-6
    # Static currents below are in uA. TLV9032 SNOSDA3H p13, TPS3700
    # SBVS187G p6, TPS3808 VDD + SENSE, HCS packages, 3 TMUX1511 and
    # Nexperia 74HC4514 table 6 (80 uA at 85 C). MR pullups are separate.
    ic = 8*35 + 12*13 + 6*(6+1.7) + 16*2 + 3*70 + 80
    boot = 3.4
    wet = 7*boot/(.120*.99)
    timers = boot*((4/.470+1/.120+1/.056)/.99 + 5/.070)
    reference = 4*boot/(.442*.999)
    pilot_trip = 3.628  # maximum pilot rising UV, rounded up from _corners
    bleeds = 2*pilot_trip*(1/(.033*.99)+1/(.11257*.999))
    # Screen allowances, not guaranteed maxima: TPS709 ground at light
    # load 20 uA, rectifier leakage 20 uA, combined external sense 40 uA.
    allowances = 20 + 20 + 40
    # Reserve 1 ohm for both shunts, both TPS22919, the pod, distribution
    # and return. The board audit adds the actual forward trace estimates
    # separately, including both boards and a copper-temperature allowance.
    series = 280*1.01 + 1 + (copper_ohm or 0.)
    rows = []
    if copper_ohm is None:
        print(f'Pilot component screen before PCB copper, {feed:.2f} V feed. '
              f'Pilot blanking >= {1000*blank_min:.1f} ms, '
              f'capture {1000*capture_min:.1f}..{1000*capture_max:.1f} ms. '
              f'TPS3808 G33 rising screen {rising:.3f} V.')
    for attached in range(1, 5):
        contacts = 2*attached*boot*(1/.230+1/.068)/.99
        # 4 high LVC244 inputs, LV14A wet/present, root/bias sensing,
        # plus 128 uA for all cold CMOS gate and 4514 input leakages.
        logic = 4*10 + (1+attached)*5 + 2*10 + 128
        current = (ic+wet+timers+reference+bleeds+allowances+contacts+logic)*1e-6
        assert current < .0026
        for vf in (.31, .40):
            # PMEG4010CEJ table 7: 0.31 V is a 25 C, 10 mA pulse limit.
            # 0.40 V is an additional stress assumption, not a cold limit.
            # TPS709 specifies 650 mV max at 50 mA, not at 2.5 mA. Use
            # a resistive dropout interpolation only for this comparison.
            pilot = feed - vf - current*series
            raw = pilot - vf
            dropout = current*.650/.050
            uv, por = pilot - pilot_trip, raw - rising - dropout
            # Lump both sides of the LDO. Add the TPS22919 typical turn-on
            # time and TPS709 test startup time. This is not a transient sim.
            start = .00195 + .00060 - series*cold_cap*log1p(-pilot_trip/pilot) if uv > 0 else None
            # Worst relative phase for each comparison. Charge the whole
            # ramp before a 28 ms MR release plus 1 ms settling, with no
            # credit for time to reach the bias supervisor threshold.
            # In the other direction reserve 10 ms for decode and ROLE,
            # 6 ms digital dwell, 4 ms for MAIN_WET. The 240th 1 ms tick
            # may arrive after just 239 ms. The remainder must accommodate
            # ID read, host-independent budget check and both SPI commits.
            dwell_slack = None if start is None else capture_min - start - .028 - .001
            id_budget = None if start is None else .239 - start - capture_max - .010 - .006 - .004
            ready = (start is not None and start < blank_min and por > 0
                     and dwell_slack > 0 and id_budget >= .010)
            rows.append(dict(connected=attached, feed_V=feed, diode_V_each=vf,
                             cold_mA=round(current*1000, 4), uv_margin_mV=round(1000*uv, 2),
                             por_margin_mV=round(1000*por, 2),
                             rise_ms=None if start is None else round(start*1000, 3),
                             blank_min_ms=round(1000*blank_min, 3),
                             capture_ms=[round(1000*t, 3) for t in (capture_min, capture_max)],
                             dwell_margin_ms=None if start is None else round(1000*dwell_slack, 3),
                             id_and_commit_budget_ms=None if start is None else round(1000*id_budget, 3),
                             clears_screen=ready))
            if copper_ohm is not None:
                continue
            assert ready, rows[-1]
            print(f'{attached} attached / 1 source, {current*1000:.3f} mA, 2 x {vf:.2f} V assumed: '
                  f'pilot {pilot:.3f} V, BOOT_RAW {raw:.3f} V, '
                  f'input headroom over POR + estimated dropout {(raw-rising-dropout)*1000:.0f} mV, '
                  f'pilot check {start*1000:.2f} ms.')
    return rows


def _check():
    """Run from hardware with python3 -B -m design.power_g2. No files are written."""
    from .interface import Circuit
    c = Circuit('base')
    populate(c)
    nets = Counter(n for part in c.parts.values() for _, n in part.pins.values() if n)
    assert set(POWER_STATUS + POWER_REQUESTS) <= nets.keys()
    assert not {'AON_IN', 'HS_CS_NORTH', 'N_IN_EN', 'E_IN_EN', 'S_IN_EN', 'W_IN_EN'} & nets.keys()
    allowed = {'BASE_OK'} | {s+'_'+k for s in SIDES for k in
                            ('MAIN', 'AUX', 'DET_S', 'DET2_S', 'MAIN_FAULT_N')}
    # U330 drives U341 here. The FPGA-side buffer is added at integration.
    assert all(nets[s+'_AUX_SEL'] == 2 and s+'_A_TX_N' not in nets for s in SIDES)
    assert {n for n, count in nets.items() if count == 1} == allowed
    assert all(301 <= int(a.ref.lstrip('ABCDEFGHIJKLMNOPQRSTUVWXYZ')) <= 499 or
               int(a.ref.lstrip('ABCDEFGHIJKLMNOPQRSTUVWXYZ')) >= 1200 for a in c.parts.values())

    def rows(mpn):
        return [tuple(a.pins[str(i+1)][1] for i in range(len(a.pins)))
                for a in c.parts.values() if a.value == mpn]

    assert set(rows('20m 1% CRF1206-FZ-R020ELF')) == {(a, b) for a, b, _ in SHUNTS}
    fuse, = rows('TPS26600PWPR')
    assert fuse[:2] == ('BUS20',)*2 and fuse[7] == fuse[16] == 'EF_RTN' and fuse[8] == G
    assert fuse[13:16] == ('BUCK_EN', 'LOCAL20', 'LOCAL20')
    assert ('AON_START', G, A+'_SW', 'SYS5', A+'_FB') in rows('TLV62569DBVT')
    assert rows('TPS70933DBVR') == [('BOOT_RAW', G, None, None, B)]
    assert ('ROOT20',)*3 + ('ROOT_GATE',) + ('BUS20',)*4 in rows('DMT4011LSS-13')
    assert ('EXT_POR', G, 'SYS5', 'EXT_CT', A, 'SYS5') in rows('TPS3808G33DBVR')
    assert ('RX_READY', G, 'RX_WAIT', None, B, B) in rows('TPS3808G33DBVR')
    assert ('RX_READY', B) in rows('120k 1%') and ('BIAS_OK', B) in rows('56k 1%')
    assert len(rows('TLV9032DSGR')) == 4
    for side in SIDES:
        n = side+'_'
        ref = n+'DRY_REF'
        assert (B, ref) in rows('432k 0.1%') and (ref, G) in rows('10k 0.1%')
        assert (ref, G) in rows('10n 16V')
        assert (n+'M_WET', ref, n+'MV', G, n+'P_UV', ref, n+'A_WET', B, G) in rows('TLV9032DSGR')
    assert ('EXT_POST', 'EXT_ON', G, 'EXT_POR', A) in rows('TMUX1101DCKR')
    assert rows('SN74LVC1G11DBVR') == [('EXT_WINDOW', G, 'EXT_ON', 'PWR_FAULT_N', A, 'BASE_OK')]
    assert ('PWR_FAULT_N', G) in rows('47k')
    assert ('SYS5', G, 'PILOT_GATE', None, 'PILOT5', 'PILOT5') in rows('TPS22919DCKR')
    switches = rows('LS2406ERQ23')
    assert len(switches) == 9
    paths = [('TRUNK', 'EXT', 'BUS20', 'EXPORT20', 'EXT_POST', 'EXT_FLT_N')]
    gates = {(a[i-1], a[j-1], a[k-1], a[13]) for a in rows('TMUX1511PWR')
             for i, j, k in ((1, 2, 3), (4, 5, 6), (10, 9, 8), (13, 12, 11))}
    for s in SIDES:
        n = s+'_'
        paths += [(n+'TXLS', 'TX', 'EXPORT20', n+'MP', n+'TX_POST', n+'TX_FLT_N'),
                  (n+'RXLS', 'RX', n+'MP', 'BUS20', n+'RX_POST', n+'RX_SAFE')]
        assert (n+'LAT', n+'RD', G, B) in gates and (n+'A_TX', n+'RP', A, A) in gates
        assert ('BIAS_OK', n+'TAKE', n+'RX_POST', B) in gates
        assert ('EXT_POR', n+'M_DRIVE', n+'TX_POST', 'SYS5') in gates
        for wet in ('M_WET', 'A_WET'):
            assert (n+wet, B) in rows('120k 1%')
        assert (n+'DWELL', B) in rows('470k 1%')
        for pin, pad in [('DET_S', 'DS1'), ('DET2_S', 'DS2')]:
            assert (n+pin, n+pad) in rows('10k') and (n+pad, B) in rows('220k 1%')
        for sig in ('AUX_EN', 'OUT_EN'):
            assert (n+sig, G) in rows('4k7')
        assert (n+'RX_KILL', G) in rows('22k')
        assert (n+'RX_KILL', n+'VETO') in rows('22k')
        assert (n+'VETO', G, n+'VALID') in rows('MMBT5551-7-F')
        assert (n+'DWELL', G, n+'CAND', None, B, B) in rows('TPS3808G33DBVR')
        assert (n+'A_CHECK', G, n+'AUX_EN', n+'A_CT', A, A) in rows('TPS3808G33DBVR')
        assert (n+'A_CT', G) in rows('10n 16V X7R')
        assert ('PILOT5', G, n+'A_TX', None, n+'A_SEND', n+'A_SEND') in rows('TPS22919DCKR')
        assert (n+'A_SEND', n+'A_LIMIT') in rows('280R 1% 0.25W')
        assert (n+'APWR', n+'A_LIMIT') in rows('PMEG4010CEJ')
        assert ('BOOT_RAW', n+'APWR') in rows('PMEG4010CEJ')
        assert (n+'PRESENT', n+'VALID') in rows('68k') and (n+'PRESENT', n+'ROLE_WIN') in rows('68k')
        assert (n+'RX_ROLE', n+'RX_SAFE') in rows('47k')
        assert (n+'TX_FLT_N', A) in rows('22k')
        for key, flag in [('P', 'VALID'), ('R', 'ROLE_WIN'), ('M', 'RX_SAFE')]:
            assert (n+flag, G, n+key+'_UV', n+key+'_OV', B, n+flag) in rows('TPS3700DDCR')
    for key, kind, src, dst, auth, fault in paths:
        mid = key+'_MID'
        assert (G, G, G, key+'_EN', None, src, mid, dst, fault, key+'_SS',
                key+'_ILIM', key+'_VLIM', G, dst, mid, src) in switches
        assert nets[mid] == 3 and (mid, G) in rows('100n 50V X7R')
        assert (key+'_SS', G) in rows('100n 16V X7R')
        assert (key+'_VLIM', G) in rows('182k 1%')
        assert (auth, key+'_EN') in rows('2k2') and (key+'_EN', G) in rows('22k')
        assert (key+'_ILIM', key+'_ITAP') in rows(ILIM[kind][0]+' 0.1%')
        assert (key+'_ITAP', G) in rows(ILIM[kind][1]+' 0.1%')
    _logic(c)
    _corners()
    _pilot_budget(c)
    # Cross-sheet contract. In particular U553 must not form a feedback
    # loop through U399. Check real signal drivers after assigning ERC roles.
    from .base_g2 import circuit
    full = circuit()
    assert full.parts['U553'].pins['6'] == ('C', 'MAIN_GOOD')
    assert full.parts['U553'].pins['4'] == ('Y', 'BASE_OK')
    connections = {}
    for a in full.parts.values():
        for pin, (_, net) in a.pins.items():
            if net:
                connections.setdefault(net, []).append((a.ref, a.roles.get(pin, 'passive')))
    assert min(map(len, connections.values())) > 1
    assert all(any(ref not in c.parts for ref, _ in connections[net])
               for net in POWER_REQUESTS + POWER_STATUS)
    for s in SIDES:
        for key, count in (('RX_SAFE', 3), ('TX_FLT_N', 2)):
            kinds = [role for _, role in connections[s+'_'+key]]
            assert kinds.count('open_collector') == count and set(kinds) <= {'open_collector', 'input', 'passive'}
        for key in ('M_WET', 'A_WET'):
            kinds = [role for _, role in connections[s+'_'+key]]
            assert kinds.count('output') == 1 and set(kinds) <= {'output', 'input', 'passive'}
    assert sum(a.value == '100n 10V' and a.ref.startswith('C') and a.pins['1'][1] == B
               for a in full.parts.values()) == 42
    print(f'G2 power checks passed: {len(c.parts)} parts, {len(nets)} nets, {len(paths)} protected MAIN paths.')
    print(f'Integrated base: {len(full.parts)} parts, {len(connections)} nets, no single-terminal nets.')


if __name__ == '__main__':
    _check()
