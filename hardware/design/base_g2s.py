"""G2S, four independent E32 paths with shared supervision. Schematic candidate.

The routed G2 is the immutable starting circuit. Group names are also the
cost ledger: every removed, substituted or rewired reference has one owner.
Coordinates imported from G2 are seeds, never evidence of routability.
"""
from . import base_g2
from .common import PW14, R04, SCHEM, protected_switch, u_pins
from .interface import SIDES, assign_roles
from .power import A, B, G, C08, S6

# Yageo "Mounting", table 3. The generic MNR04 land is too short for YC124.
ARRAY = 'G2:YC124'
ARRAYS = {
    '10k': ('YC124-FR-0710KL', 'C136853'),
    '22k': ('YC124-FR-0722KL', 'C728720'),
}


def _edit(c, group, ref):
    assert c.changes.setdefault(ref, group) == group
    return c.parts[ref]


def _omit(c, group, refs):
    for ref in refs.split():
        _edit(c, group, ref)
        del c.parts[ref]


def _nets(p, changes):
    for pin, net in changes.items():
        p.pins[str(pin)] = (p.pins[str(pin)][0], net)


def _ic(p, mpn, code, sheet, pins, note, *, fp=PW14, roles=None):
    p.value, p.fp, p.lcsc = mpn, fp, code
    p.url = sheet if sheet.startswith('https://') else SCHEM + sheet + '.pdf'
    p.pins = {str(pin): pair for pin, pair in pins.items()}
    p.roles = {str(pin): role for pin, role in (roles or {}).items()}
    p.height, p.note = (1.2 if fp == PW14 else 1.45), note


def _wet(c):
    # TI SNOSDA3H table 4-3, PW package (not the RUC or RTE pin order).
    # Keep all four references and all eight pull-ups. Never multiplex WET.
    group = 'wet'
    _omit(c, group, 'U311 C331 U401 C483')
    for ref, x, y in (('U310', 'N_', 'W_'), ('U400', 'S_', 'E_')):
        _ic(_edit(c, group, ref), 'TLV9034PWR', 'C3658293', 'tlv9034',
            u_pins('OUT2 OUT1 V+ IN1- IN1+ IN2- IN2+ IN3- IN3+ IN4- IN4+ V- OUT4 OUT3',
                   [x+'A_WET', x+'M_WET', B, x+'DRY_REF', x+'MV', x+'DRY_REF', x+'P_UV',
                    y+'DRY_REF', y+'MV', y+'DRY_REF', y+'P_UV', G, y+'A_WET', y+'M_WET']),
            'Two faces per package. Keep each divider and its 75 mV reference local. '
            'Review common failure, ground pickup and the 100 nF loop at pad 3.',
            roles={i: 'output' if i in (1, 2, 13, 14) else 'input'
                   for i in range(1, 15) if i not in (3, 12)})


def _cold(c):
    # Start the observation interval once on a clean Schmitt edge. Each
    # asynchronous clear remembers a local loss even if contact is restored
    # before the end of that interval. No OR of candidates drives the timer.
    group = 'dwell'
    _edit(c, group, 'U309').note = 'Start the common qualification interval after BOOT has settled.'
    cap = _edit(c, group, 'C326')
    cap.value, cap.fp, cap.height, cap.lcsc = '15n 5% 50V C0G', C08, 1.45, 'C445728'
    cap.url = 'https://item.szlcsc.com/447330.html'
    cap.note = 'TDK C2012C0G1H153JT000N. Screen at 14..16 nF effective. Measure delay and reset on actual hardware.'
    _nets(_edit(c, group, 'U327'), {8:'QUAL_START', 11:'DECODE_LE', 10:'LE_LOCKED', 13:'OE_HOLD', 12:'OE_READY'})
    # Once the 4514 is enabled, its address must stay closed even if both
    # RC inputs cycle again. U329.9 holds U324.11 high independently of
    # LE_DELAY. The feedback crosses a flip-flop, not a combinational loop.
    _nets(_edit(c, group, 'U315'), {11:'HOLD_LE', 12:'OE_HOLD'})
    hold = _edit(c, group, 'U324')
    _nets(hold, {11:'HOLD_LE', 12:'VOTE_HELD', 13:'LE_DELAY'})
    hold.note = 'Gate 4 holds the address closed after OE. Test LE setup, feedback delay and OE blanking on bias loss.'
    timer = _edit(c, group, 'U356')
    # Separate falling thresholds. Two independent G33s could otherwise let
    # this timer alone retrigger the decoder without resetting the witnesses.
    timer.value, timer.lcsc = 'TPS3808G30DBVR', 'C189211'
    _nets(timer, {1:'DWELL_END', 3:'QUAL_START'})
    timer.note = 'CT open, 12..28 ms. Use 2.79 V above the logic floor and below G33. Test noise and brownouts.'
    pull = _edit(c, group, 'R391')
    pull.value, pull.lcsc, pull.url = '100k 1%', 'C25741', 'https://item.szlcsc.com/26484.html'
    _nets(pull, {1:'DWELL_END'})
    for ref in ('U356','R391','C392'):
        _edit(c, group, ref).pg = 'Parent latch'
    _omit(c, group, 'R438 R485 R1232 U389 C461')
    for ref, bypass, x, y in (('U367','C415','N_','E_'), ('U378','C438','S_','W_')):
        ff = _edit(c, group, ref)
        ff.pg = _edit(c, group, bypass).pg = 'Parent latch'
        _ic(ff, 'SN74HCS74PWR', 'C2866652', 'sn74hcs74',
            u_pins('1CLR_N 1D 1CLK 1PRE_N 1Q 1Q_N GND 2Q_N 2Q 2PRE_N 2CLK 2D 2CLR_N VCC',
                   [x+'CAND', B, 'QUAL_START', B, x+'DWELL', None, G,
                    None, y+'DWELL', B, 'QUAL_START', B, y+'CAND', B]),
            'Continuity witness only. CLR follows VALID and dry MAIN. The final parent latch is separate.')
    group = 'arm'
    _ic(_edit(c, group, 'U316'), 'SN74HCS11PWR', 'C4471174', 'sn74hcs11',
        u_pins('1A 1B 2A 2B 2C 2Y GND 3Y 3A 3B 3C 1Y 1C VCC',
               ['ROOT_N','ROOT_ABSENT','ROOT_STRAP','ROOT_PRESENT','BIAS_OK','ROOT_ALLOW',
                G,'RX_ALLOW','LINK_ARMED','RX_ARMED','EDGE_ARM','EDGE_ARM','BIAS_OK',B]),
        'Three Schmitt ANDs. The role-loss and receive-loss vetoes must both be armed.')
    # Reuse the space and bypass freed by the 3-input ANDs. After the first
    # valid clock, a local reset of U356 alone cannot pulse the decoder.
    # FF2 samples actual LE on the slow RC edge. Loss of CAPTURE clears
    # it without waiting for the RCs. The complementary output drives /E.
    _ic(_edit(c, group, 'U329'), 'SN74HCS74PWR', 'C2866652', 'sn74hcs74',
        u_pins('1CLR_N 1D 1CLK 1PRE_N 1Q 1Q_N GND 2Q_N 2Q 2PRE_N 2CLK 2D 2CLR_N VCC',
                   ['QUAL_START', B, 'DWELL_END', B, 'CAPTURE', None, G, 'DECODE_OFF',
                    'VOTE_HELD', B, 'OE_READY', 'LE_LOCKED', 'CAPTURE', B]),
        'Capture once. Sample LE before enable. Keep LE closed through U324 until CAPTURE clears FF2.')


def _switches(c):
    # No direct supply throw on the EVENT switch. Keep U337 and U336
    # separate, and place the ID reader on the opposite bank to EVENT.
    group = 'spst'
    for i, s in enumerate(SIDES):
        n = s + '_'
        p = _edit(c, group, 'U' + str(152 + 30*i))
        assert p.value == 'TMUX1511PWR' and p.pins['14'][1] == A
        p.pins = {str(k): v for k,v in protected_switch([
            (n+'ISO', n+'EVENT', n+'IO_EVENT'),
            (G, None, None), (n+'A_TX', n+'ID_HOST', n+'ID_BUS')], A).items()}
        p.note = 'CH1 EVENT, CH3 ID reader. CH2/4 off. Check event coupling, hot detach and ID bus capacitance.'
    _omit(c, group, 'U1001 C1001')


def _conditioners(c):
    group = 'inputs'
    # BOOT inputs must tolerate AON at zero. No HC132 input touches BOOT.
    for ref, x, y in (('U357','N_','W_'), ('U379','S_','E_')):
        _ic(_edit(c, group, ref), 'SN74LV14APWR', 'C7780', 'sn74lv14a',
            u_pins('1A 1Y 2A 2Y 3A 3Y GND 4Y 4A 5Y 5A 6Y 6A VCC',
                   [x+'ROLE_WIN', x+'ROLE_N', x+'ROLE_N', x+'ROLE_OK', x+'VALID', x+'PILOT_N', G,
                    y+'ROLE_N', y+'ROLE_WIN', y+'ROLE_OK', y+'ROLE_N', y+'PILOT_N', y+'VALID', A]),
            'Ioff Schmitt input pair. Two stages for ROLE. U339 restores PILOT_OK on the AON side.')
    _omit(c, group, 'U368 C416 U390 C462')
    for ref in ('R382','R429','R476','R1223'):
        p = _edit(c, group, ref)
        assert p.value == '68k' and p.pins['2'][1].endswith('_VALID')
        p.value, p.lcsc, p.url = '47k 1%', 'C25792', 'https://item.szlcsc.com/26535.html'
        p.note = 'Increase VALID high-level margin with the veto transistor hot. ROLE_WIN remains 68k.'
    _nets(_edit(c, group, 'U339'),
          {pin: s+'_'+name for s, pins in zip(SIDES, ((1,2),(3,4),(5,6),(9,8)))
           for pin,name in zip(pins, ('PILOT_N','PILOT_OK'))})
    gates = _edit(c, group, 'U340')
    _ic(gates, '74HC132PW,118', 'C8135', 'https://assets.nexperia.com/documents/data-sheet/74HC_HCT132.pdf',
        u_pins('1A 1B 1Y 2A 2B 2Y GND 3Y 3A 3B 4Y 4A 4B VCC',
               ['N_A_CHECK','N_PILOT_N','N_AUX_FAULT_N','E_A_CHECK','E_PILOT_N','E_AUX_FAULT_N',
                G,'S_AUX_FAULT_N','S_A_CHECK','S_PILOT_N','W_AUX_FAULT_N','W_A_CHECK','W_PILOT_N',A]),
        'AON only. AUX_FAULT_N = NOT (A_CHECK AND PILOT_N). Four asynchronous paths, no FPGA clock needed.')
    group = 'host'
    _ic(_edit(c, group, 'U550'), 'SN74LVC2G17DBVR', 'C10429', 'sn74lvc2g17',
        u_pins('1A GND 2A 2Y VCC 1Y', ['ROOT_N',G,'PD_OK','PD_SENSE',A,'ROOT_SENSE_N']),
        'Two status copies only. Keep the independent PD_CLEAN interlock at U333.', fp=S6)
    _omit(c, group, 'U551 C551')


def _packs(c):
    # Non-bussed parts only. Keep gate defaults, timers, sense resistors,
    # all precision references, terminations and FPGA isolation pulls discrete.
    groups = []
    for i in range(4):
        groups.extend(tuple(num+30*i for num in row) for row in ((152,153,155),(157,158,159,160)))
    for index, numbers in enumerate(groups, 3):
        refs = ['R'+str(num) for num in numbers]
        parts = [c.parts[k] for k in refs]
        p = parts[0]
        assert all((q.fp,q.value,q.pg,q.side,q.dnp) == (R04,p.value,p.pg,p.side,False) for q in parts)
        mpn, code = ARRAYS[p.value]
        assert len({q.pins['2'][1] for q in parts}) == 1
        pins = {4: ('R4A', None), 5: ('R4B', None)}
        for j,q in enumerate(parts, 1):
            pins[j] = ('R%dA'%j, q.pins['1'][1])
            pins[9-j] = ('R%dB'%j, q.pins['2'][1])
        new = 'RN'+str(index)
        _omit(c, 'array', ' '.join(refs))
        c.changes[new] = 'array'
        c.add(new, mpn, ARRAY, p.x,p.y,pins,pg=p.pg,side=p.side,rot=p.rot,height=.55,lcsc=code,
              url='https://media.soselectronic.com/KatList/a/A10_rezis_siete/yc124.pdf',
              note='4 x '+p.value+' 1% isolated. Opposing pairs 1-8, 2-7, 3-6, 4-5. Replaces '+', '.join(refs)+'.')


def circuit(*, arrays=True):
    c = base_g2.circuit()
    c.generation, c.changes = 'G2S', {}
    _wet(c)
    _cold(c)
    _switches(c)
    _conditioners(c)
    if arrays:
        _packs(c)
    assign_roles(c)
    return c
