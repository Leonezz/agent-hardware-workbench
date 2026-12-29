"""G2S fixture targets, using the complete fitted circuits and routed seam copper.

This is an arithmetic comparison to the saved G2 screen. No transient, signal
integrity, thermal or fault-tolerance guarantees follow from a positive result.
"""
from collections import Counter
import json
from math import isfinite, log, log1p
from pathlib import Path


B, G = 'BOOT3V3', 'GND'
SIDES = 'NESW'
TRIP = 3.628                    # G2 pilot UV upper corner, rounded up
BOOT_LOW = 3.07 * .985          # low G33 falling threshold
BOOT_START = 3.07 * 1.015 * 1.025
BLANK = (8.2/175 + .0005)*.60  # sender CT effective minimum, seconds


def _require(condition, detail):
    if not condition:
        raise ValueError(('G2S supply budget', detail))


def _inventory(board, shared):
    """Count fitted BOOT loads directly, including the ID page and C1002 once."""
    fitted = {p.ref: p for p in board.parts.values() if not p.dnp}
    nets = {ref: tuple(p.pins[str(i)][1] for i in range(1, len(p.pins)+1))
            for ref, p in fitted.items() if ref.startswith(('C', 'U', 'R', 'Q', 'D'))
            and all(str(i) in p.pins for i in range(1, len(p.pins)+1))}
    rows = Counter((fitted[r].value, ns) for r, ns in nets.items())

    def expect(ref, value, pins):
        _require(ref in fitted and fitted[ref].value == value and nets.get(ref) == pins, ref)

    expect('R312', '100k 0.1%', ('SYS5', 'FB5'))
    expect('R313', '24k9 0.1%', ('FB5', G))
    expect('C1002', '100n 10V', (B, G))
    expect('C326', '15n 5% 50V C0G' if shared else '18n 10% 50V X7R', ('BIAS_CT', G))
    expect('U309', 'TPS3808G33DBVR', ('BIAS_OK', G, B, 'BIAS_CT', B, B))
    expect('U325', 'TPS3808G33DBVR', ('RX_READY', G, 'RX_WAIT', None, B, B))
    expect('R332', '56k 1%', ('BIAS_OK', B))
    expect('R337', '120k 1%', ('RX_READY', B))
    # Four control inputs can be biased before AON starts. Count each
    # even though PATH_OK_HW normally rises only near main handover.
    controls = [('U550', 1 if shared else 2, 'ROOT_N'), ('U334', 1, 'EDGE_ARM'),
                ('U335', 2, 'PATH_OK_HW'), ('U335', 13, 'CAPTURE')]
    for ref, pin, signal in controls:
        _require(nets[ref][pin-1] == signal and 'AON3V3' in nets[ref]
                 and fitted[ref].value.startswith('SN74LVC'), (ref, pin, signal))
    if shared:
        expect('U356', 'TPS3808G30DBVR', ('DWELL_END', G, 'QUAL_START', None, B, B))
        expect('R391', '100k 1%', ('DWELL_END', B))
        expect('R333', '47k', ('CAPTURE', 'LE_DELAY'))
        expect('R334', '100k', ('CAPTURE', 'OE_DELAY'))
        expect('C327', '10n 16V', ('LE_DELAY', G))
        expect('C328', '33n 16V', ('OE_DELAY', G))
        expect('U329', 'SN74HCS74PWR', ('QUAL_START', B, 'DWELL_END', B, 'CAPTURE',
                                        None, G, 'DECODE_OFF', 'VOTE_HELD', B, 'OE_READY',
                                        'LE_LOCKED', 'CAPTURE', B))
        _require(nets['U315'][9:13] == ('DECODE_LE', 'HOLD_LE', 'OE_HOLD', 'OE_DELAY')
                 and nets['U324'][10:13] == ('HOLD_LE', 'VOTE_HELD', 'LE_DELAY')
                 and nets['U327'][9:13] == ('LE_LOCKED', 'DECODE_LE', 'OE_READY', 'OE_HOLD'),
                 'recheck LE and OE paths')
    for s in SIDES:
        n = s+'_'
        # The two AON inputs are replaced together. A one-sided substitution
        # would invalidate both the leakage loads and the delay comparison.
        conditioner = 'SN74LV14APWR' if shared else 'SN74LVC2G17DBVR'
        _require(sum(p.value == conditioner and n+'VALID' in nets[r] and n+'ROLE_WIN' in nets[r]
                     for r, p in fitted.items()) == 1, (n, conditioner))
        parts = [('280R 1% 0.25W', (n+'A_SEND', n+'A_LIMIT')),
                 ('PMEG4010CEJ', (n+'APWR', n+'A_LIMIT')),
                 ('PMEG4010CEJ', ('BOOT_RAW', n+'APWR')),
                 ('SMAJ6.0A', (n+'APWR', G)), ('33k', (n+'APWR', G)),
                 ('100k 0.1%', (n+'APWR', n+'P_UV')), ('4k32 0.1%', (n+'P_UV', n+'P_OV')),
                 ('8k25 0.1%', (n+'P_OV', G)), ('432k 0.1%', (B, n+'DRY_REF')),
                 ('10k 0.1%', (n+'DRY_REF', G)),
                 ('220k 1%', (n+'DS1', B)), ('220k 1%', (n+'DS2', B)),
                 ('10k', (n+'DET_S', n+'DS1')), ('10k', (n+'DET2_S', n+'DS2')),
                 ('10n 16V X7R', (n+'A_CT', G)),
                 ('120k 1%', (n+'A_WET', B)), ('120k 1%', (n+'M_WET', B)),
                 ('47k 1%' if shared else '68k', (n+'PRESENT', n+'VALID')),
                 ('68k', (n+'PRESENT', n+'ROLE_WIN')),
                 ('MMBT5551-7-F', (n+'VETO', G, n+'VALID'))]
        if not shared:
            parts.append(('470k 1%', (n+'DWELL', B)))
        for part in parts:
            _require(rows[part] == 1, part)

    cold = [p for p in fitted.values() if p.ref.startswith('U')
            and any(net == B for _, net in p.pins.values())]
    chips = Counter(p.value for p in cold)
    caps = Counter(fitted[r].value for r, ns in nets.items()
                   if r.startswith('C') and ns in ((B, G), ('BOOT_RAW', G)))
    hcs = sum(p.value.startswith('SN74HCS') for p in cold)
    inputs = sum(role == 'input' for p in cold if p.value.startswith(('SN74HCS', '74HC4514'))
                 for role in p.roles.values())
    supervisors = [p for p in cold if p.value.startswith('TPS3808')]
    mr = sum(nets[p.ref][2] != B for p in supervisors)
    channels = 2*chips['TLV9032DSGR'] + 4*chips['TLV9034PWR']
    known = {'TPS70933DBVR', 'TMUX1511PWR', '74HC4514PW', 'TPS3700DDCR',
             'TPS3808G33DBVR', 'TPS3808G30DBVR', 'TLV9032DSGR', 'TLV9034PWR'}
    _require(all(name in known or name.startswith('SN74HCS') for name in chips)
             and chips['TPS70933DBVR'] == 1 and chips['TMUX1511PWR'] == 3
             and chips['74HC4514PW'] == 1 and chips['TPS3700DDCR'] == 12 and channels == 8
             and chips['TLV9034PWR'] == (2 if shared else 0)
             and chips['TPS3808G30DBVR'] == int(shared), chips)
    _require((len(supervisors), mr, hcs, chips['SN74HCS74PWR'], inputs)
             == ((3, 2, 18, 6, 145) if shared else (6, 5, 16, 3, 128)), 'cold logic inventory')
    _require(caps == {'100n 10V': 39 if shared else 42, '2u2 16V X7R': 1, '470n 50V X7R': 1},
             caps)
    return dict(chips=dict(sorted(chips.items())), capacitors=dict(sorted(caps.items())),
                control_inputs={f'{r}.{k}': n for r, k, n in controls},
                lumped_uF=round((2.2+.47+caps['100n 10V']*.1)*1.20, 3),
                tlv_channels=channels, hcs_packages=hcs, cmos_inputs=inputs,
                tps3808=len(supervisors), mr_pulldowns=mr,
                dwell_pulls_kohm=[100] if shared else [470]*4,
                valid_kohm=47 if shared else 68, role_kohm=68,
                effective_CT_nF=[14, 16] if shared else [13.5, 22.8],
                serial_qualifier_ms=[12, 28] if shared else [0, 0])


def _loads(inv, attached, historic=False):
    """Static µA allocations. A fully low pull-up already includes its sink."""
    boot = 3.4
    chips = inv['chips']
    timer_pulls = [120, 56] + inv['dwell_pulls_kohm']
    return dict(
        ic=inv['tlv_channels']*35 + chips['TPS3700DDCR']*13 + inv['tps3808']*(6+1.7)
        + inv['hcs_packages']*2 + chips['TMUX1511PWR']*70 + chips['74HC4514PW']*80,
        wet=7*boot/(.120*.99),
        timers=boot*(sum(1000/k for k in timer_pulls)/.99 + inv['mr_pulldowns']/.070),
        references=4*boot/(.442*.999),
        bleeds=2*TRIP*(1/(.033*.99)+1/(.11257*.999)),
        allowances=20+20+40,
        contacts=attached*boot*(2/.230+1000/inv['valid_kohm']+1000/inv['role_kohm'])/.99,
        logic=4*10+(1+attached)*5+(2 if historic else len(inv['control_inputs']))*10+inv['cmos_inputs'])


def _cases(inv, feed, copper, historic=False):
    series = 280*1.01 + 1 + copper
    ct_lo, ct_hi = inv['effective_CT_nF']
    qual_min, qual_max = (ct_lo/175+.0005)*.60, (ct_hi/175+.0005)*1.40
    add_min, add_max = inv['serial_qualifier_ms']
    cap_min, cap_max = qual_min+add_min/1000, qual_max+add_max/1000
    rows = []
    for attached in range(1, 5):
        current = sum(_loads(inv, attached, historic).values())*1e-6
        for vf in (.31, .40):
            pilot = feed - vf - current*series
            # TPS709 max 650 mV at 50 mA is not a low-current limit.
            dropout_ohm = .650/.050
            uv = pilot - TRIP
            por = pilot - vf - BOOT_START - current*dropout_ohm
            start = (.00195 + .00060 - series*inv['lumped_uF']*1e-6*log1p(-TRIP/pilot)
                     if uv > 0 else None)
            # G2's individual qualifiers ran in parallel with BIAS_CT.
            # G2S starts its *serial* witness interval only after BIAS_CT.
            slack = None if start is None else qual_min-start-(0 if add_min else .028)-.001
            budget = None if start is None else .239-start-cap_max-.010-.006-.004
            ready = (start is not None and start < BLANK and por > 0
                     and slack > 0 and budget >= .010)
            rows.append(dict(
                connected=attached, feed_V=feed, diode_V_each=vf, cold_mA=round(current*1000, 4),
                uv_margin_mV=round(uv*1000, 2), por_margin_mV=round(por*1000, 2),
                extra_dc_load_uA=round(min(uv/series, por/(series+dropout_ohm))*1e6, 2),
                rise_ms=None if start is None else round(start*1000, 3),
                blank_min_ms=round(BLANK*1000, 3),
                capture_ms=[round(t*1000, 3) for t in (cap_min, cap_max)],
                dwell_margin_ms=None if start is None else round(slack*1000, 3),
                id_and_commit_budget_ms=None if start is None else round(budget*1000, 3),
                clears_screen=ready))
    return rows


def _edge(inv, row, historic=False):
    _require(all(isfinite(row[k]) and row[k] >= 0 for k in ('pilot_milliohm', 'main_milliohm')), row)
    copper = row['pilot_milliohm']*1.30/1000
    normal, stress = (_cases(inv, feed, copper, historic) for feed in (4.85, 4.75))
    _require(all(v['clears_screen'] for v in normal), ('pilot at operating feed', row, normal))
    main = row['main_milliohm'] + 3*24 + 2*20

    def margin(cases):
        return min(min(v['uv_margin_mV'], v['por_margin_mV']) for v in cases)

    return dict(source=row['source'], sink=row['sink'],
                main_partial_drop_at_1A5_mV=round(main*1.5, 2),
                main_partial_loss_at_1A5_mW=round(main*1.5**2, 2),
                pilot_copper_hot_ohm=round(copper, 6),
                pilot_min_margin_mV=margin(normal), stress_min_margin_mV=margin(stress),
                pilot_min_extra_dc_load_uA=min(v['extra_dc_load_uA'] for v in normal),
                stress_min_extra_dc_load_uA=min(v['extra_dc_load_uA'] for v in stress),
                pilot_min_dwell_margin_ms=min(v['dwell_margin_ms'] for v in normal),
                pilot_min_id_budget_ms=min(v['id_and_commit_budget_ms'] for v in normal),
                stress_clears_screen=all(v['clears_screen'] for v in stress),
                pilot_cases=normal, stress_cases=stress)


def _levels(inv):
    """Solve for tolerable extra sink current, not a guaranteed Q303 leakage."""
    high, comparison = [], []
    for aon, load, threshold in [('off', 5, .70*BOOT_LOW), ('on', 1, .70*3.465)]:
        # Both TPS3700 outputs are wired together. VALID has two HCS
        # inputs, ROLE one. LV14A sees either Ioff or a powered input.
        for signal, k, hcs in [('VALID', inv['valid_kohm'], 2), ('ROLE_WIN', inv['role_kohm'], 1)]:
            fixed = hcs + 2*.3 + load
            headroom = (BOOT_LOW-threshold)*1000 - k*1.01*fixed
            extra = (headroom-100)/(k*1.01)
            _require(extra > 0, (aon, signal, extra))
            row = dict(aon=aon, net=signal, pull_kohm=k, fixed_sink_uA=fixed,
                       target_high_V=round(threshold, 5), driver_drop_limit_mV=round(headroom, 2),
                       extra_sink_at_100mV_drop_uA=round(extra, 3))
            if aon == 'on':
                # Table 6.5 specifies 2.31 V at 3.3 V. Sweep above the
                # proportional estimate instead of asserting it at 3.465 V.
                assumed_sink = fixed + (5 if signal == 'VALID' else 0)
                high_v = BOOT_LOW - .100 - k*1.01*assumed_sink/1000
                row['threshold_sweep'] = [dict(test_V=round(v, 5),
                    margin_mV=round((high_v-v)*1000, 2)) for v in (2.31, threshold, 2.55)]
            if signal == 'VALID':
                row['Q303_sensitivity'] = [
                    dict(assumed_leak_uA=q, driver_drop_limit_mV=round(headroom-k*1.01*q, 2),
                         margin_at_100mV_drop_mV=round(headroom-k*1.01*q-100, 2))
                    for q in (.05, 5, 50)]
            high.append(row)
        # Hold the high-level target and transistor assumptions constant to
        # separate the effect of the changed AON buffer from the pull-up.
        for label, k, aon_input in [('G2_LVC2G17', 68, 10 if aon == 'off' else 5),
                                    ('LV14A_original_pull', 68, load),
                                    ('G2S_LV14A', inv['valid_kohm'], load)]:
            base = (BOOT_LOW-threshold)*1000-k*1.01*(2+.6+aon_input)
            comparison.append(dict(aon=aon, variant=label, pull_kohm=k,
                                   extra_sink_at_100mV_drop_uA=round((base-100)/(k*1.01), 3),
                                   driver_drop_limit_at_5uA_Q303_mV=round(base-k*1.01*5, 2)))
    pulls = {}
    for net, k, leakage, threshold in (
            ('WET_AON_off', 120, 7, .70*BOOT_LOW), ('WET_AON_on', 120, 3, .70*3.465),
            ('BIAS_OK', 56, 11.3, .70*BOOT_LOW), ('RX_READY', 120, 5.3, .70*BOOT_LOW),
            ('DWELL_END', 100, 1.3, .70*BOOT_LOW)):
        margin = 1000*(BOOT_LOW-threshold)-k*1.01*leakage
        _require(margin > 0, (net, margin))
        pulls[net] = dict(pull_kohm=k, sink_uA=leakage, margin_mV=round(margin, 2))
    return dict(BOOT_floor_V=round(BOOT_LOW, 5), pulled_high=high, other_pulls=pulls,
                VALID_comparison=comparison,
                PRESENT_both_pulls_low_uA=round(3.4*1000*(1/47+1/68)/.99+5, 2),
                scope='Target 0.70 x receiving rail, BOOT at G33 falling floor, AON up to 3.465 V. '
                'SN74LV14A section 6.5 gives 2.31 V at 3.3 V. Scaling to 3.465 V is an assumption. '
                'Sweep uses 100 mV driver loss and 5 uA extra on VALID. 2.55 V is a stress case. '
                'R +1%, TPS3700 two open drains at 0.3 uA each, HCS 1 uA/input, LV14A 5 uA off '
                'or 1 uA on (G2 LVC2G17 10/5 uA). Measure PRESENT under the shared load. '
                'The assumed 100 mV VOH drop '
                'is a fixture target, not the HCS14 20 uA guarantee at this load. VALID extra '
                'sink includes Q303..Q306 and contamination. MMBT5551 ICBO 0.05/50 uA limits at '
                '120 V and 25/100 C do not bound actual leakage with the fitted base network at '
                '3.3 V. Negative allowance means the logic-high target fails, not a negative pin '
                'voltage. Test both AON states at temperature and during power transitions.')


def _pilot_leakage(edges):
    """Unallocated shunt current at the two pilot contacts, not LDO output current."""
    result = {}
    for label, key in [('operating', 'pilot_min_margin_mV'), ('stress', 'stress_min_margin_mV')]:
        def remaining(ua_each):
            # Conservative full forward copper for both TVS. These shunts
            # bypass the LDO and so do not add to its dropout estimate.
            return min(e[key] - 2*ua_each*(280*1.01+1+e['pilot_copper_hot_ohm'])/1000
                       for e in edges)

        result[label] = dict(
            equal_share_per_TVS_uA=round(min(e[key]*500/(280*1.01+1+e['pilot_copper_hot_ohm'])
                                             for e in edges), 2),
            cases=[dict(added_per_TVS_uA=ua, min_remaining_mV=round(remaining(ua), 2))
                   for ua in (10, 50, 100, 800)])
    result['scope'] = ('Additional contact leakage above the fixed G2 allowances. One SMAJ6.0A '
                       'at each end, both charged against the full series resistance. Equal '
                       'share assumes no other excess load. Vishay 800 uA at 6 V and 25 C is '
                       'a sensitivity case, not a prediction at the pilot voltage. Measure both '
                       'TVS, reverse-biased Schottky paths and monitor inputs at temperature. '
                       'DC threshold only, excluding ramp, spread in diode drops and contact bounce.')
    return result


def _sequencing():
    """Independent RC stress assumptions. Delays are in ms, R in kΩ and C in nF."""
    def bounds(k, nf):
        fast, slow = k*.99*nf*.80/1000, k*1.01*nf*1.20/1000
        up_fast = BOOT_LOW + k*.99*.001
        up_slow = BOOT_LOW - .100 - k*1.01*.001
        down_slow = .100 + k*1.01*.001
        early = fast*log((up_fast-.25)/(up_fast-.45*BOOT_LOW))
        late = -slow*log1p(-.70*BOOT_LOW/up_slow)
        discharge = slow*log((3.465-down_slow)/(.25-down_slow))
        return early, late, discharge

    le, oe = bounds(47, 10), bounds(100, 33)
    gap = (oe[0]-le[1])*1000
    reserve_us = 1.
    qual_min = (14/175+.0005)*.60*1000
    _require(gap > reserve_us and oe[1]+reserve_us/1000 < 10
             and max(le[2], oe[2]) < qual_min, ('LE/OE', le, oe))
    # TI SN74LV14A §6.7 and SN74LVC2G17 §5.6, both 3.3 V +/-0.3 V,
    # -40..85 C, CL=50 pF. No corresponding 3.3 V bound for the HC/HCS
    # gates further down the PILOT and fault paths.
    aon = dict(G2_ROLE_or_VALID_buffer_ns=5.4, G2S_ROLE_two_stages_ns=2*18.5,
               G2S_VALID_to_PILOT_N_ns=18.5, ROLE_table_max_difference_ns=round(2*18.5-5.4, 1),
               scope='3.3 V +/-0.3 V, -40..85 C, 50 pF per stage, data-sheet input slew. '
               'Sum of table maxima, not a measured latency difference. Excludes input RC. '
               'PILOT_N then traverses HCS14 for PILOT_OK or HC132 for AUX_FAULT_N. '
               'Neither full path has a 3.3 V maximum here. Check slow crossings and pulses.')
    return dict(LE_rise_ms=[round(t, 4) for t in le[:2]], OE_rise_ms=[round(t, 4) for t in oe[:2]],
                aon_conditioning=aon,
                LE_to_OE_min_us=round(gap, 2), gate_skew_setup_recovery_target_us=reserve_us,
                residual_gap_us=round(gap-reserve_us, 2),
                remaining_decode_role_ms=round(10-oe[1]-reserve_us/1000, 4),
                discharge_to_250mV_ms=round(max(le[2], oe[2]), 4), full_qual_min_ms=round(qual_min, 3),
                scope='U329.5 releases U329.13 and starts both RCs. U324, U315 and U327 '
                'must establish U329.12 before .11. Hypothetical '
                'R +/-1%, effective C +/-20%, input +/-1 uA, CAPTURE VOH/VOL loss 100 mV, '
                'initial 0..250 mV, rising thresholds 45..70% at the BOOT floor. Discharge '
                'from 3.465 V requires a continuously powered low driver. The 1 us allowance '
                'is a test target. HCS14/74/32 tables do not specify a 3.3 V worst-case delay. '
                'Measure setup, clear recovery, asynchronous races and LE/OE order across PVT. '
                'A short brownout can leave residual charge. Verify that U329.9 holds LE closed '
                'and U329.8 inhibits the decoder before LE reopens on reset. Include feedback flight time.')


def screen(old, c, routed):
    """Match the routed_supply fields used by the ID audit. Fail on G2 reference drift."""
    original, candidate = _inventory(old, False), _inventory(c, True)
    path = Path(__file__).resolve().parents[1]/'output/g2/validation.json'
    saved = json.loads(path.read_text(encoding='utf-8'))
    before = saved['routed_supply']['edges']
    old_rows = saved['copper']['routed_dc']['seam_copper']
    for rows in (before, old_rows, routed['seam_copper']):
        _require([(r['source'], r['sink']) for r in rows] == list(zip(SIDES, 'SWNE')),
                 'missing directional check')
    for row, reference in zip(old_rows, before):
        calc = _edge(original, row, historic=True)
        for group in ('pilot_cases', 'stress_cases'):
            _require(len(reference[group]) == len(calc[group]) == 8, group)
            for expected, actual in zip(reference[group], calc[group]):
                _require(all(actual[k] == v for k, v in expected.items()), (group, expected, actual))
        _require(all(calc[k] == v for k, v in reference.items()
                     if k not in ('pilot_cases', 'stress_cases')), ('G2 reference', row))
    updated = [_edge(original, row) for row in old_rows]
    edges = [_edge(candidate, row) for row in routed['seam_copper']]
    for edge, baseline in zip(edges, updated):
        edge['delta_vs_G2'] = {k: round(edge[k]-baseline[k], 3) for k in (
            'main_partial_drop_at_1A5_mV', 'main_partial_loss_at_1A5_mW', 'pilot_min_margin_mV',
            'stress_min_margin_mV', 'pilot_min_id_budget_ms')}
    low = .985*(1+100*.999/(24.9*1.001))-50e-9*100100
    high = 1.015*(1+100*1.001/(24.9*.999))+50e-9*100100
    _require(low > 4.85 and high < 5.25, 'SYS5 static divider')
    return dict(
        local_SYS5_static_V=[round(low, 4), round(high, 4)], pilot_feed_V=4.85,
        feed_to_static_low_mV=round(1000*(low-4.85), 2), stress_feed_V=4.75, edges=edges,
        cold_inventory=candidate, G2_inventory=original, G2_saved_cases_reproduced=64,
        G2_rebudgeted=updated,
        same_seam_copper_as_G2=routed['seam_copper'] == old_rows,
        four_attached_uA={label: {k: round(v, 3) for k, v in _loads(inv, 4).items()}
                          for label, inv in [('G2', original), ('G2S', candidate)]},
        high_levels=_levels(candidate), gate_delay_screen=_sequencing(),
        contact_leakage_screen=_pilot_leakage(edges),
        timing_scope='U309 effective C0G 14..16 nF, CT/175 + 0.5 ms (CT in nF, quotient in s) '
        'with 0.60/1.40 interpolation, then U356 open CT 12..28 ms. TPS3808 section 6.6 '
        'gives 0.62..1.44 s at 180 nF, not guaranteed bounds at 15 nF. G2S dwell margin is time '
        'before QUAL_START after the pilot ramp and 1 ms settling, not G2 parallel timer slack. '
        'Require uninterrupted qualification through capture. From the 239 ms earliest timeout '
        'reserve 10 ms for decode and ROLE, 6 ms digital dwell, 4 ms MAIN wet, then require at '
        'least 10 ms for fresh ID and commits. Times exclude command scheduling and retries.',
        scope='Fixture estimates to 85 C, not ratings. One pilot source, 1..4 closed DET pairs. '
        'SYS5 static divider excludes ripple, line/load and transients. Pilot series 280 ohm +1%, '
        '1 ohm for switches, shunts, pod and return, routed positive copper x1.30. Two diode drops '
        'of 0.31 V (25 C, 10 mA pulse) or assumed 0.40 V each. Lump BOOT_RAW and BOOT3V3 '
        'capacitance x1.20. Ramp to pilot UV only with 1.95+0.60 ms switch and LDO startup '
        'allowances. TPS709 dropout extrapolated from 650 mV at 50 mA. G33 rising screen '
        'uses 3.07 V x1.015 x1.025. Extra DC load ends at UV or POR, excludes timing. MAIN '
        'positive traces at 20 C plus three typical 24 mOhm switches and two 20 mOhm shunts '
        'exclude contacts, plane spreading, return, vias and heating.',
        current_scope='G2 allocations retained. BOOT at 3.4 V, seven WET pull-ups sunk, all '
        'timer pulls sunk, MR 70k each, two DET loops and both VALID and ROLE pulled low per '
        'attached side. TLV903x 35 uA/channel, TPS3700 13, TPS3808 6+1.7, HCS 2/package, '
        'TMUX1511 70/package, 4514 80. Logic reserves 4x10 uA LVC244, 5 uA each for one WET '
        'and attached PRESENT, 4x10 uA control, 1 uA per cold CMOS logic input. Both revisions '
        'use all four controls, 20 uA above the G2 archive. Allow 20 uA '
        'LDO ground, 20 rectifier leakage and 40 external sensing. ID powered by master. '
        'Confirm all allocations under load and at temperature before relying on the result.',
        references=['https://www.ti.com/lit/ds/symlink/'+part+'.pdf' for part in
                    ('tps3808', 'tps709', 'tps3700', 'tlv9034', 'tmux1511', 'sn74lv14a',
                     'sn74lvc2g17', 'sn74lvc1g17', 'sn74lvc11a', 'sn74lvc1g32',
                     'sn74hcs14', 'sn74hcs74', 'sn74hcs32')]
        + ['https://www.diodes.com/datasheet/download/MMBT5551.pdf',
           'https://www.vishay.com/docs/88390/smaj50a.pdf',
           'https://assets.nexperia.com/documents/data-sheet/74HC_HCT132.pdf',
           'https://assets.nexperia.com/documents/data-sheet/PMEG4010CEJ.pdf'])


def signals(before, after):
    """SI/O and comparator fixture sweeps. No PCB capacitance extraction."""
    for bus in (before, after):
        _require(set(bus['paths']) == set(SIDES) and bus['series_ohm'] == 60
                 and (bus['bit_slot_us'], bus['release_us'], bus['sample_us']) == (16, 1.25, 1.75),
                 're-evaluate SI/O timing and series path')
    # DS20005857D §§3.3, 3.5.1 and 3.5.2. Use the slower 0 to 0.70*VPUP,
    # not the shorter VIL to VIH transition. Slot, release and sampling
    # times are the same example as check_g2.pilot_identity.
    factor = -log(.30)*(1010+after['series_ohm'])*1e-6  # us/pF
    sample = after['sample_us']
    allowance = sample-after['release_us']
    _require(round(factor*100, 3) == after['zero_to_70pct_us'], 'ID RC mismatch')
    # SCDS390B §5.6. Two selected switches and two deselected ports
    # attached to the line across a seam. The rest are independent sweeps.
    switches = 2*6+2*4
    fixed = switches+20
    runs = {}
    for rev, bus in [('G2', before), ('G2S', after)]:
        runs[rev] = {}
        for side, row in bus['paths'].items():
            samples = []
            for density in (.10, .20):
                cap = fixed + .4*row['vias'] + density*row['loaded_trace_mm']
                rise = factor*cap
                samples.append(dict(pF_per_mm=density, load_pF=round(cap, 2),
                                    zero_to_70pct_us=round(rise, 4),
                                    sample_slack_ns=round((allowance-rise)*1000, 1),
                                    recovery_after_10us_low_us=round(bus['bit_slot_us']-10-rise, 4)))
            runs[rev][side] = samples
    ref_mv = 3300*10/(432+10)
    return dict(
        id_samples=runs, switch_pF=switches, fixed_total_pF=fixed, via_pF=.4,
        theoretical_load_at_sample_pF=round(allowance/factor, 2),
        dry_ref_mV=round(ref_mv, 3),
        input_shift_as_pct_of_ref={str(v)+'mV': round(100*v/ref_mv, 2) for v in (5, 15)},
        scope='Sensitivity only. 100 pF is the Microchip AC test load. The 1000 pF DC table '
              'limit does not establish read timing. 1k +1% pullup, 60 ohms extra, one pole. '
              'TMUX1511 table maxima at the stated test conditions plus a hypothetical 20 pF '
              'for both ends, pads, TVS and contact. Via and line loads are scenarios. '
              'Theoretical limit has zero margin. Reserve jitter and verify actual thresholds, '
              'clock, recovery >=2 us, tRD and tMRS <=2 us including rise per the data sheet, '
              'parasitic power and EVENT crosstalk. Reference offsets are differential at the '
              'comparator inputs. They are not predicted board noise or connector thresholds.',
        references=['https://ww1.microchip.com/downloads/en/DeviceDoc/AT21CS01-AT21CS11-Data-Sheet-DS20005857D.pdf',
                    'https://www.ti.com/lit/ds/symlink/tmux1511.pdf'])
