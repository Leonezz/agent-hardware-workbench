"""Pin-level checks and discrete event tests for the G2S schematic.

Call audit(base_g2.circuit(), base_g2s.circuit()). No PCB or HDL tools needed.
The event order is an assumption to validate on hardware. A step represents an
observed logic level, never a time quantum or a minimum detectable pulse width.
"""
from collections import Counter, namedtuple
from functools import lru_cache
from itertools import product

from design import power_g2
from design.interface import Circuit, SIDES


B, A, G = 'BOOT3V3', 'AON3V3', 'GND'
MASKS = range(16)
ALL = 15
QUAD = ((1, 2, 3), (4, 5, 6), (9, 10, 8), (12, 13, 11))
INV = ((1, 2), (3, 4), (5, 6), (9, 8), (11, 10), (13, 12))
FF = ((1, 2, 3, 4, 5, 6), (13, 12, 11, 10, 9, 8))
ADDR = (2, 3, 21, 22)
OUTPUTS = (11, 9, 10, 8, 7, 6, 5, 4, 18, 17, 20, 19, 14, 13, 16, 15)
FRONT = {'N': ('U357', 0), 'W': ('U357', 3), 'S': ('U379', 0), 'E': ('U379', 3)}
VALID_PULLS = ('R382', 'R429', 'R476', 'R1223')


def _pads(p, *pins):
    return tuple(p.pins[str(i)][1] for i in pins)


def _part(c, ref, value, *nets):
    p = c.parts[ref]
    assert p.value == value and not p.dnp, (ref, p.value, value, p.dnp)
    if nets:
        actual = _pads(p, *range(1, len(p.pins) + 1))
        assert actual == nets, (ref, actual, nets)
    return p


def _comparators(c):
    # TI SNOSDA3H. Read +, -, OUT in that order. PW differs from DSG.
    channels = Counter()
    for p in c.parts.values():
        if p.value == 'TLV9032DSGR':
            assert _pads(p, 8, 4, 9) == (B, G, G) and len(p.pins) == 9, p.ref
            triples = ((3, 2, 1), (5, 6, 7))
        elif p.value == 'TLV9034PWR':
            assert _pads(p, 3, 12) == (B, G) and len(p.pins) == 14, p.ref
            triples = ((5, 4, 2), (7, 6, 1), (9, 8, 14), (11, 10, 13))
        else:
            continue
        assert not p.dnp, p.ref
        for pins in triples:
            channels[_pads(p, *pins)] += 1
    expected = Counter((s+'_'+inp, s+'_DRY_REF', s+'_'+out) for s in SIDES
                       for inp, out in (('MV', 'M_WET'), ('P_UV', 'A_WET')))
    assert channels == expected, ('WET', channels - expected, expected - channels)
    return channels


def _switches(c):
    paths, unused = Counter(), 0
    for p in c.parts.values():
        if p.value == 'TMUX1511PWR':
            rail, ground = _pads(p, 14, 7)
            assert len(p.pins) == 14, p.ref
            paths_on_chip = ((1, 2, 3), (4, 5, 6), (10, 9, 8), (13, 12, 11))
        elif p.value == 'TMUX1101DCKR':
            rail, ground = _pads(p, 5, 3)
            assert len(p.pins) == 5, p.ref
            paths_on_chip = ((4, 2, 1),)
        else:
            continue
        assert ground == G and rail in (A, B, 'SYS5', 'SW3V3') and not p.dnp, p.ref
        for pins in paths_on_chip:
            sel, src, dst = _pads(p, *pins)
            if sel == G or src is None or dst is None:
                assert (sel, src, dst) == (G, None, None), ('unused SPST', p.ref, pins)
                unused += 1
            else:
                assert sel and src != dst, (p.ref, pins)
                paths[p.value, rail, sel, src, dst] += 1
    return paths, unused


def _arrays(old, c):
    # Pin numbers from the YC124 isolated (not bussed) circuit drawing.
    ohms = {'YC124-FR-0710KL': '10k', 'YC124-FR-0722KL': '22k'}
    packs = {r for r in c.parts if r.startswith('RN')}
    if not packs:
        return set(), packs
    assert packs == {'RN%d' % i for i in range(3, 11)}, packs
    removed = set()
    for index in range(3, 11):
        side, low = divmod(index - 3, 2)
        # TX_EN remains a discrete pulldown. Do not mix the two directions
        # or connect either pad of the spare section on an odd-numbered RN.
        originals = (157, 158, 159, 160) if low else (152, 153, 155)
        p = c.parts['RN%d' % index]
        assert p.fp == 'G2:YC124' and len(p.pins) == 8, p.ref
        assert p.value in ohms and not p.dnp, (p.ref, p.value)
        if not low:
            assert _pads(p, 4, 5) == (None, None), ('spare section', p.ref)
        for j, number in enumerate(originals):
            r = old.parts['R%d' % (number+30*side)]
            assert not r.dnp and r.value == ohms[p.value], (p.ref, r.ref, r.value)
            assert _pads(p, j+1, 8-j) == _pads(r, 1, 2), (p.ref, j+1, 8-j, r.ref)
            assert _pads(p, 8-j) == (G if low else A,), (p.ref, 8-j)
            removed.add(r.ref)
    return removed, packs


def _unchanged(old, c, removed, packs):
    # Derive the scope independently of the generator's change ledger. This
    # also catches a new connection on a previously unused guard or MCU pin.
    gone = set('U311 C331 U401 C483 R438 R485 R1232 U389 C461 '
               'U1001 C1001 U368 C416 U390 C462 U551 C551'.split()) | removed
    rewired = set('C326 R391 U152 U182 U212 U242 U310 U315 U316 U324 U327 U329 U339 '
                  'U340 U356 U357 U367 U378 U379 U400 U550'.split()) | set(VALID_PULLS)
    assert old.parts.keys() - c.parts.keys() == gone, 'unexpected removed or retained references'
    assert c.parts.keys() - old.parts.keys() == packs, 'unexpected added references'
    fixed = old.parts.keys() - gone - rewired
    for ref in fixed:
        a, b = old.parts[ref], c.parts[ref]
        assert (a.value, a.fp, a.dnp, a.pins) == (b.value, b.fp, b.dnp, b.pins), ('changed', ref)
    return len(fixed)


def _protection(c):
    # Keep the two directions, the startup limiter, both grant FFs and
    # asynchronous revocation independent of FPGA configuration and clock.
    assert sum(p.value == 'LS2406ERQ23' for p in c.parts.values()) == 9
    for i, s in enumerate(SIDES):
        n = s + '_'
        _part(c, VALID_PULLS[i], '47k 1%', n+'PRESENT', n+'VALID')
        _part(c, ('R386', 'R433', 'R480', 'R1227')[i], '68k', n+'PRESENT', n+'ROLE_WIN')
        # Keep the ROLE and EVENT paths on separate dies. SPST channel 3
        # carries the source ID link. Both unused selectors must be grounded.
        _part(c, 'U%d' % (152+30*i), 'TMUX1511PWR', n+'ISO', n+'EVENT', n+'IO_EVENT',
              G, None, None, G, n+'ID_BUS', n+'ID_HOST', n+'A_TX', None, None, G, A)
        for j, (key, src, dst, flag) in enumerate((
                ('TXLS', 'EXPORT20', n+'MP', n+'TX_FLT_N'),
                ('RXLS', n+'MP', 'BUS20', n+'RX_SAFE'))):
            p = _part(c, 'U%d' % (350 + 11*i + j), 'LS2406ERQ23')
            assert _pads(p, 4, 6, 16, 8, 14, 9) == (n+key+'_EN', src, src, dst, dst, flag), p.ref
        _part(c, 'U%d' % (358 + 11*i), 'TPS3808G33DBVR',
              n+'A_CHECK', G, n+'AUX_EN', n+'A_CT', A, A)
        _part(c, 'U%d' % (360 + 11*i), 'SN74HCS74PWR',
              n+'A_CLEAR', n+'BOTH_DRY', n+'A_CLK', A, n+'A_TX', None, G,
              None, n+'M_DRIVE', A, n+'M_CLK', n+'MAIN_DRY', n+'M_CLEAR', A)
        assert _pads(c.parts['U%d' % (700 + 10*i)], 3) == (n+'TX_FLT_N',)
    _part(c, 'U550', 'SN74LVC2G17DBVR', 'ROOT_N', G, 'PD_OK', 'PD_SENSE', A, 'ROOT_SENSE_N')
    _part(c, 'U333', 'SN74LVC2G17DBVR', 'LOCAL_PG', G, 'PD_OK', 'PD_CLEAN', A, 'BUCK_OK')
    # Read the AON conditioning chain by physical pin. In particular a
    # non-Schmitt NAND or a BOOT input on the HC132 cannot pass this check.
    restore = _part(c, 'U339', 'SN74HCS14PWR')
    inhibit = _part(c, 'U340', '74HC132PW,118')
    for p in (restore, inhibit):
        assert _pads(p, 7, 14) == (G, A), p.ref
    assert _pads(restore, 11, 10, 13, 12) == ('EXT_DWELL', 'EXT_LOST', 'EXT_VALID', 'V_LOST')
    for i, s in enumerate(SIDES):
        ref, first = FRONT[s]
        p = _part(c, ref, 'SN74LV14APWR')
        assert _pads(p, 7, 14) == (G, A), p.ref
        n = s + '_'
        for pair, nets in zip(INV[first:first+3], (('ROLE_WIN', 'ROLE_N'),
                                                   ('ROLE_N', 'ROLE_OK'), ('VALID', 'PILOT_N'))):
            assert _pads(p, *pair) == tuple(n+k for k in nets), (p.ref, pair)
        assert _pads(restore, *INV[i]) == (n+'PILOT_N', n+'PILOT_OK')
        assert _pads(inhibit, *QUAD[i]) == (n+'A_CHECK', n+'PILOT_N', n+'AUX_FAULT_N')


def _timer(c):
    # TI TPS3808 SBVS050N Tables 4-1 and 6.5. Compare only quasi-static
    # falling thresholds over temperature. Differential response to a short
    # dip cannot be deduced from a DC threshold separation.
    _part(c, 'U309', 'TPS3808G33DBVR', 'BIAS_OK', G, B, 'BIAS_CT', B, B)
    _part(c, 'C326', '15n 5% 50V C0G', 'BIAS_CT', G)
    _part(c, 'R391', '100k 1%', 'DWELL_END', B)
    name = c.parts['U356'].value
    _part(c, 'U356', name, 'DWELL_END', G, 'QUAL_START', None, B, B)
    threshold = {'TPS3808G30DBVR': 2.79, 'TPS3808G33DBVR': 3.07}
    assert name in threshold, ('unchecked supervisor', name)
    por_min = 3.07*.985
    timer_max = threshold[name]*1.015
    same_grade = por_min - threshold['TPS3808G33DBVR']*1.015
    assert same_grade < 0 < por_min-timer_max, ('supervisor threshold order', name, timer_max, por_min)
    return dict(timer=name, por_min_v=round(por_min, 6), timer_max_v=round(timer_max, 6),
                dc_separation_v=round(por_min-timer_max, 6),
                g33_negative_control_v=round(same_grade, 6))


Phase = namedtuple('Phase', 'start capture transparent enabled done oe release')


def _phases(c):
    """Decode both storage cells and the RC inputs as ordered digital events.

    done and oe are the two previous clocks. release is the registered
    VOTE_HELD level. Its complement drives the decoder enable directly.
    """
    por, timer = c.parts['U309'], c.parts['U356']
    inv = _part(c, 'U327', 'SN74HCS14PWR')
    rc = _part(c, 'U315', 'SN74HCS14PWR')
    hold = _part(c, 'U324', 'SN74HCS32PWR')
    decoder = _part(c, 'U319', '74HC4514PW')
    latch = _part(c, 'U329', 'SN74HCS74PWR',
                  'QUAL_START', B, 'DWELL_END', B, 'CAPTURE', None, G,
                  'DECODE_OFF', 'VOTE_HELD', B, 'OE_READY', 'LE_LOCKED', 'CAPTURE', B)
    for p in (inv, rc, hold):
        assert _pads(p, 7, 14) == (G, B), p.ref
    assert _pads(inv, 5, 6, 9, 8, 11, 10, 13, 12) == (
        'BIAS_OK', 'POR_N', 'POR_N', 'QUAL_START', 'DECODE_LE', 'LE_LOCKED', 'OE_HOLD', 'OE_READY')
    assert _pads(rc, 11, 10, 13, 12) == ('HOLD_LE', 'DECODE_LE', 'OE_DELAY', 'OE_HOLD')
    assert _pads(hold, 12, 13, 11) == ('VOTE_HELD', 'LE_DELAY', 'HOLD_LE')
    assert _pads(decoder, 1, 23, 12, 24) == ('DECODE_LE', 'DECODE_OFF', G, B)
    _part(c, 'R333', '47k', 'CAPTURE', 'LE_DELAY')
    _part(c, 'R334', '100k', 'CAPTURE', 'OE_DELAY')

    @lru_cache(maxsize=None)
    def advance(prev, bias, elapsed, le, oe):
        state = {B: True, G: False, 'LE_DELAY': le, 'OE_DELAY': oe}

        def invert(p, pairs):
            for a, y in pairs:
                src, out = _pads(p, a, y)
                state[out] = not state[src]

        state[_pads(por, 1)[0]] = bias
        invert(inv, INV[2:4])
        done, mr = _pads(timer, 1, 3)
        state[done] = elapsed and state[mr]

        def sample(cell, q, clock):
            clear, data, clk, preset, out, neg = _pads(latch, *cell)
            assert state[preset]
            value = bool(_clock(int(q), int(clock), int(state[clk]), int(state[data]), int(state[clear])))
            state[out] = value
            if neg is not None:
                state[neg] = not value

        def settle():
            x, y, out = _pads(hold, *QUAD[3])
            state[out] = state[x] or state[y]
            invert(rc, INV[4:])
            invert(inv, INV[4:])

        sample(FF[0], prev.capture, prev.done)
        state['VOTE_HELD'] = prev.release
        settle()
        sample(FF[1], prev.release, prev.oe)
        settle()
        track, off = _pads(decoder, 1, 23)
        return Phase(state[mr], state['CAPTURE'], state[track], not state[off],
                     state[done], state['OE_READY'], state['VOTE_HELD'])

    # All previous clock and stored levels against all current levels.
    # Loss of bias clears both cells. A new OE edge can set FF2 only if
    # the latch has closed. FF2 then overrides subsequent LE RC glitches.
    cases = 0
    for bits in product((False, True), repeat=8):
        cap, release, done, ready, bias, elapsed, le, oe = bits
        prev = Phase(True, cap, False, cap and release, done, ready, release)
        actual = advance(prev, bias, elapsed, le, oe)
        new_cap = bias and (cap or (elapsed and not done))
        new_release = new_cap and (release or (le and oe and not ready))
        assert actual == Phase(bias, new_cap, not (le or new_release), new_release,
                               bias and elapsed, oe, new_release), (bits, actual)
        cases += 1

    # Initial POR includes discharge of both RCs. Then enumerate bounded
    # timer glitches with independently delayed, single rising RC edges.
    # Simultaneous LE/OE edges do not establish setup or hold.
    reset = advance(Phase(*([True]*7)), False, False, False, False)
    start = advance(reset, True, False, False, False)
    end = advance(start, True, True, False, False)
    lock = advance(end, True, True, True, False)
    drive = advance(lock, True, True, True, True)
    depth, histories, early = 6, 0, 0
    for inputs in product((False, True), repeat=depth):
        first = inputs.index(True) if any(inputs) else depth
        # depth is the sentinel for an edge that never arrives.
        events = range(min(first+1, depth), depth+1)
        for le_at, oe_at in product(events, repeat=2):
            if le_at == oe_at < depth:
                continue
            prev = start
            for k, timer_high in enumerate(inputs):
                phase = advance(prev, True, timer_high, k >= le_at, k >= oe_at)
                assert phase.capture == (first <= k)
                assert phase.enabled == (le_at < oe_at <= k), (inputs, le_at, oe_at, k)
                assert not (phase.enabled and phase.transparent)
                prev = phase
            histories += 1
            early += oe_at < le_at
    stats = dict(decoder_phases=cases, monotonic_rc_traces=histories, early_oe_rejections=early)
    return advance, (reset, start, end, lock, drive), stats


def _clock(q, old, new, d, clear_n):
    """Four positive-edge D flip-flops, with active-low clear overriding D."""
    rise = new & ~old
    return ((q & ~rise) | (d & rise)) & clear_n


def _source_traces(c):
    """After both grants, exercise asynchronous revoke without a new CLK.

    The cases include combinations that would not be commanded normally,
    such as a missing pilot while blanking has not finished. Follow both
    grant paths to settled levels, without assigning a delay to any gate.
    """
    cases = 0
    for i, s in enumerate(SIDES):
        n = s + '_'
        ref, first = FRONT[s]
        front = c.parts[ref]
        triple = c.parts['U%d' % (359+11*i)]
        latch = c.parts['U%d' % (360+11*i)]
        clear_a, q_a, clear_m, q_m = _pads(latch, 1, 5, 13, 9)
        chain = [_pads(front, *pair) for pair in INV[first:first+3]]
        chain.append(_pads(c.parts['U339'], *INV[i]))
        nand = _pads(c.parts['U340'], *QUAD[i])
        pilot_path = (_pads(triple, 1, 2, 13, 12), _pads(triple, 3, 4, 5, 6))
        main_path = (_pads(c.parts['U342'], *QUAD[i]), _pads(c.parts['U343'], *QUAD[i]),
                     _pads(triple, 9, 10, 11, 8))
        for bits in product((False, True), repeat=9):
            child, attached, supply, aux, check, pilot, role, main, flag = bits
            state = {n+'CHILD': child, n+'ATTACHED': attached, 'PWR_FAULT_N': supply,
                     n+'AUX_EN': aux, n+'A_CHECK': check, n+'VALID': pilot, n+'ROLE_WIN': role,
                     n+'OUT_EN': main, n+'TX_FLT_N': flag}
            for inp, out in chain:
                state[out] = not state[inp]
            state[nand[2]] = not (state[nand[0]] and state[nand[1]])
            for path, clear, q in ((pilot_path, clear_a, q_a), (main_path, clear_m, q_m)):
                for gate in path:
                    state[gate[-1]] = all(state[k] for k in gate[:-1])
                state[q] = _clock(1, 1, 1, 0, state[clear])
            expect_a = child and attached and supply and aux and (not check or pilot)
            expect_m = expect_a and pilot and role and main and flag
            assert (state[q_a], state[q_m]) == (expect_a, expect_m), (s, bits)
            # Release both clears with permissive D. No fresh request
            # clock means neither tripped flip-flop may reacquire a grant.
            assert _clock(state[q_a], 1, 1, 1, 1) == expect_a
            assert _clock(state[q_m], 1, 1, 1, 1) == expect_m
            cases += 1
    return cases


def _sequence(c):
    advance, phases, controls = _phases(c)
    reset, start, end, lock, drive = phases
    # Read both asynchronous witness cells and both parent latch packages.
    decoder = c.parts['U319']
    assert _pads(decoder, *ADDR) == tuple(s+'_OCC' for s in SIDES)
    clock_bit = {}
    for i, s in enumerate(SIDES):
        n = s+'_'
        for refs, inputs in (
                (('U367', 'U378'), (n+'CAND', B, 'QUAL_START', B, n+'DWELL', None)),
                (('U320', 'U321'), (n+'CLR_N', n+'DWELL', n+'STROBE', B, n+'LAT', n+'LAT_N'))):
            p = _part(c, refs[i//2], 'SN74HCS74PWR')
            assert _pads(p, 7, 14) == (G, B) and _pads(p, *FF[i % 2]) == inputs, (p.ref, s)
        clock_bit[_pads(p, FF[i % 2][2])[0]] = 1 << i
        for ref, names in (('U312', ('A_WET', 'M_WET', 'OCC')), ('U317', ('VALID', 'MD', 'CAND'))):
            assert _pads(c.parts[ref], *QUAD[i]) == tuple(n+k for k in names), (ref, s)
        assert _pads(c.parts['U314'], *INV[i]) == (n+'M_WET', n+'MD')
        assert _pads(c.parts['U318'], *QUAD[i]) == (n+'VALID', 'RX_ALLOW', n+'CLR_N')
    _part(c, 'U316', 'SN74HCS11PWR', 'ROOT_N', 'ROOT_ABSENT', 'ROOT_STRAP', 'ROOT_PRESENT',
          'BIAS_OK', 'ROOT_ALLOW', G, 'RX_ALLOW', 'LINK_ARMED', 'RX_ARMED', 'EDGE_ARM',
          'EDGE_ARM', 'BIAS_OK', B)
    _part(c, 'U328', 'SN74HCS74PWR', 'EDGE_ARM', B, 'ROLE_LOST', B, None, 'LINK_ARMED', G,
          'RX_ARMED', None, B, 'RX_LOST', B, 'EDGE_ARM', B)
    by_code = tuple(clock_bit.get(y, 0) for y in _pads(decoder, *OUTPUTS))
    assert by_code == tuple(k if k in (1, 2, 4, 8) else 0 for k in MASKS)

    # Inputs are four-bit vectors in physical address order. A set loss
    # bit is a high level on one of U328's clocks (ROLE_LOST or RX_LOST).
    State = namedtuple('State', 'start witness address clocks parent losses veto')

    def step(prev, phase, valid, wet, pilot, edge=True, losses=3):
        start_clocks = ALL*phase.start
        witness = _clock(prev.witness, prev.start, start_clocks, ALL, valid & ~wet)
        address = (pilot | wet) if phase.transparent else prev.address
        clocks = by_code[address] if phase.enabled else 0
        # U316, U328 and U318. U328 samples a constant 1 on a rising
        # loss. A high level already present while reset is not an edge.
        armed = edge and phase.start
        veto = _clock(prev.veto, prev.losses, losses, 3, 3 if armed else 0)
        clear_n = valid if armed and not veto else 0
        parent = _clock(prev.parent, prev.clocks, clocks, witness, clear_n)
        return State(start_clocks, witness, address, clocks, parent, losses, veto)

    # U317: a missing VALID or a wet MAIN clears that face immediately.
    # A recovery before the shared deadline cannot create another clock.
    assert not reset.start and start.start and end.start and lock.start and drive.start
    assert start.transparent and end.transparent and not lock.transparent and not drive.transparent
    assert not any(p.enabled for p in (reset, start, end, lock)) and drive.enabled
    off = step(State(0, ALL, 0, ALL, ALL, 0, 3), reset, ALL, 0, ALL)
    assert off.parent == off.clocks == off.veto == 0
    starts = [step(off, start, mask, 0, mask) for mask in MASKS]
    for first, valid, wet in product(MASKS, repeat=3):
        bounce = step(starts[first], start, valid, wet, valid)
        recovered = step(bounce, end, ALL, 0, ALL)
        assert recovered.witness == first & valid & ~wet, (first, valid, wet)
        assert recovered.parent == 0

    # Every possible accumulated witness mask, occupancy at LE, and VALID
    # at sampling. Include inconsistent WET/VALID observations too. A late
    # face cannot borrow a time interval from another face.
    selections = 0
    for prior, pilot, wet, valid in product(MASKS, repeat=4):
        sampled = step(starts[prior], end, valid, wet, pilot)
        held = step(sampled, lock, valid, wet, pilot)
        selected = step(held, drive, valid, wet, pilot).parent
        expected = (prior & valid & pilot) if not wet and pilot in (1, 2, 4, 8) else 0
        assert selected == expected, (prior, pilot, wet, valid, selected)
        selections += bool(selected)

    # After LE, even a change of all four contacts must leave the held
    # address unchanged. After OE, a legitimate MAIN rise erases the
    # witness, not the parent. Loss/recovery of VALID, either root strap
    # condition or either U328 veto cannot clock a replacement parent.
    locked = []
    for address in MASKS:
        sample = step(starts[address], end, address, 0, address)
        locked.append(step(sample, lock, address, 0, address))
    for address, changed, valid in product(MASKS, repeat=3):
        held = locked[address]
        initial = step(held, drive, address, 0, address)
        active = step(initial, drive, address, initial.parent, address, losses=0)
        assert active.parent == initial.parent == by_code[address]
        for root_n, absent in product((False, True), repeat=2):
            edge = root_n and absent
            # Disappear and return between LE and OE. Neither a newly
            # occupied side nor a previously interrupted side may take over.
            after_le = step(held, lock, valid, 0, changed, edge)
            at_oe = step(after_le, drive, ALL, 0, ALL, edge)
            assert at_oe.address == address
            assert at_oe.parent == (initial.parent & valid if edge else 0)
            for losses in range(4):
                event = step(active, drive, valid, 0, changed, edge, losses)
                restored = step(event, drive, ALL, 0, ALL ^ changed, losses=0)
                expect = initial.parent & valid if edge and not losses else 0
                assert event.parent == restored.parent == expect
                assert restored.veto == (losses if edge else 0)

    # Negative control: with the former level-driven CAPTURE, a timer-only
    # reset reopened LE. N+E had been rejected; now N alone wrongly wins.
    rejected = step(locked[3], drive, 3, 0, 3)
    survivor = step(rejected, drive, 1, 0, 1)
    assert rejected.parent == survivor.parent == 0
    replay = survivor
    for phase in (start, end, lock, drive):
        replay = step(replay, phase, 1, 0, 1)
    assert replay.parent == 1, 'the former level-driven design should expose a second vote'

    # U329.1 keeps CAPTURE high even if U356 loses and regains its output.
    # The RCs remain charged. Repeat for all old and new occupancy codes.
    retry = advance(drive, True, False, True, True)
    returned = advance(retry, True, True, True, True)
    assert retry.capture and returned == drive
    for before, after in product(MASKS, repeat=2):
        prev = step(locked[before], drive, before, 0, before)
        for phase in (retry, returned, retry, returned):
            curr = step(prev, phase, after, 0, after)
            assert curr.address == before and curr.clocks == prev.clocks
            assert curr.parent == (prev.parent & after)
            prev = curr
    # Negative control. In the intermediate circuit LE directly cleared
    # FF2. A later OE pulse then enabled a different address without POR.
    sequence = ((False, True), (True, True), (True, False), (True, True))
    former = survivor
    current = survivor
    former_phase = phase = drive
    for le, oe in sequence:
        enabled = le and (former_phase.enabled or (oe and not former_phase.oe))
        former_phase = Phase(True, True, not le, enabled, True, oe, enabled)
        former = step(former, former_phase, 1, 0, 1)
        phase = advance(phase, True, True, le, oe)
        current = step(current, phase, 1, 0, 1)
        assert current.address == 3 and current.clocks == current.parent == 0
    assert former.parent == 1, 'negative control failed to expose the old second vote'

    # Induction on a settled, enabled state. Both RC inputs and the timer
    # may change in any order, for either level of each previous clock.
    held_cases = 0
    for done, ready, elapsed, le, oe in product((False, True), repeat=5):
        prev_phase = Phase(True, True, False, True, done, ready, True)
        phase = advance(prev_phase, True, elapsed, le, oe)
        assert phase.enabled and phase.capture and phase.release and not phase.transparent
        for before, after in product(MASKS, repeat=2):
            prev = step(locked[before], drive, before, 0, before)
            curr = step(prev, phase, after, 0, after)
            assert curr.address == before and curr.clocks == prev.clocks
            assert curr.parent == (prev.parent & after)
            held_cases += 1
    # A bias reset inhibits U319 without waiting for RC discharge.
    # Discharge and a fresh POR are needed for a new vote.
    for parent, le, oe in product((1, 2, 4, 8), (False, True), (False, True)):
        active = step(locked[parent], drive, parent, 0, parent)
        assert active.parent == parent
        inhibited = advance(drive, False, False, le, oe)
        assert not inhibited.capture and not inhibited.enabled
        cleared = step(active, inhibited, parent, 0, parent)
        assert not cleared.parent and not cleared.start and not cleared.clocks
        next_face = (parent << 1) if parent < 8 else 1
        for phase in (reset, start, end, lock, drive):
            cleared = step(cleared, phase, next_face, 0, next_face)
            assert cleared.parent == (next_face if phase.enabled else 0)
    return dict(**controls, continuity_histories=16**3,
                capture_cases=16**4, capture_accepts=selections,
                changes_between_le_and_oe=16**3 * 4, address_and_revoke_cases=16**3 * 2**4,
                timer_reset_replays=16**2, fresh_por_sequences=16, former_timer_reset_negative_controls=1,
                held_address_glitch_cases=held_cases, former_second_vote_negative_controls=1,
                second_oe_after_le_delay_glitch_can_reclock=False)


def audit(old, c):
    """Return JSON-compatible evidence. Reject any unmodelled electrical edit."""
    if not __debug__:
        raise RuntimeError('G2S checks require Python assertions enabled')
    assert SIDES == ('N', 'E', 'S', 'W')
    removed, packs = _arrays(old, c)
    fixed = _unchanged(old, c, removed, packs)
    before, after = _comparators(old), _comparators(c)
    assert before == after
    for ref, x, y in (('U310', 'N', 'W'), ('U400', 'S', 'E')):
        p = _part(c, ref, 'TLV9034PWR')
        assert _pads(p, 2, 1, 14, 13) == (x+'_M_WET', x+'_A_WET', y+'_M_WET', y+'_A_WET'), ref
    source, old_nc = _switches(old)
    target, new_nc = _switches(c)
    assert source == target, ('SPST', source - target, target - source)
    assert old_nc-new_nc == 4
    _protection(c)
    timer = _timer(c)
    # Reuse the G2 steady-state truth tables without feeding them the
    # MCU/guard/slot parts; only the power sheet's reference domain belongs.
    template = Circuit('base')
    power_g2.populate(template)
    for board in (old, c):
        subset = Circuit('base')
        subset.parts = {r: board.parts[r] for r in template.parts if r in board.parts}
        power_g2._logic(subset)
    checks = dict(unchanged_parts=fixed, wet_channels=sum(after.values()),
                  spst_channels=sum(target.values()), spst_unused_g2=old_nc,
                  spst_unused_g2s=new_nc, resistor_arrays=len(packs),
                  restored_resistors=len(removed), unused_resistors=4*len(packs)-len(removed),
                  independent_edge_fuses=8,
                  independent_pilot_timers=4, steady_state_suites=2,
                  asynchronous_source_revoke_cases=_source_traces(c))
    checks.update(_sequence(c))
    return dict(scope='Schematic pad connectivity, Boolean logic and ordered digital events',
                checks=checks, supervisor=timer,
                limits=['POR discharges both RCs. No guarantee for a precharged startup.',
                        'Settled RC inputs only. Direct faults on the driven LE or /E pin are not covered.',
                        'Measure LE setup, feedback establishment and disable vs LE reopening on bias loss.',
                        'No analog timing, propagation skew, minimum pulses, metastability or brownout proof.',
                        'No proof of equivalent hot-plug, isolation, thermal or physical performance.'])
