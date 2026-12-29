"""Read back a routed G2 common board with KiCad 10 Python and kicad-cli.

Use --report PATH to save machine-readable results after all checks pass.
No board or symbol library is edited. Firmware and STEP checks run separately.
"""
import argparse
import contextlib
import csv
import io
import json
import math
import tempfile
from pathlib import Path

import pcbnew as k
import build_g2
import check_channels
from check_kicad import (HW, copper_data, digest, mating, point_by_pin, position, require,
                         rules, terminals)
import check_sense
from design import base_g2, guard_g2, power_g2
from design.interface import Circuit


def local_bypass(footprints):
    """Check the 42 individual bypass placements, including the back-side parts.

    Distances are projected pad centres in board XY. This guards against
    placing a decoupler beside the wrong pin after rotating or flipping an IC.
    Neither loop inductance nor impedance can be inferred from this distance.
    """
    groups = {}
    for ref, count, nets, first, maximum in (
        ('U50', 26, {'SW3V3', 'SW1V1'}, 80, 2.5),
        ('U850', 16, {'AON3V3'}, 850, 4.0),
    ):
        chip = footprints[ref]
        pins = sorted(int(p.GetNumber()) for p in chip.Pads() if p.GetNetname() in nets)
        require(len(pins) == count, ('bypass count', ref, pins))
        rows = []
        index = first
        for pin in pins:
            xy, rail, _ = point_by_pin(chip, pin)
            name = 'C' + str(index)
            cap = footprints[name]
            supply, net, _ = point_by_pin(cap, 1)
            require((cap.GetValue(), net, point_by_pin(cap, 2)[1]) == ('100n 10V', rail, 'GND'),
                    ('bypass net or value', ref, pin, name))
            distance = math.dist(xy, supply)
            require(distance <= maximum, ('bypass moved', ref, pin, name, distance))
            rows.append(dict(pin=pin, rail=rail, capacitor=name, side=cap.GetLayerName(),
                             projected_distance_mm=round(distance, 4)))
            # A 4.7 uF reservoir follows each of the four VCCAUX decouplers.
            if ref == 'U850' and pin % 36 == 0:
                bulk = footprints['C' + str(index + 1)]
                require((bulk.GetValue(), point_by_pin(bulk, 1)[1], point_by_pin(bulk, 2)[1]) ==
                        ('4u7 10V', rail, 'GND'), ('VCCAUX reservoir', ref, pin))
                index += 1
            index += 1
        groups[ref] = rows
    return groups


def interfaces(folder, footprints):
    """Compare the engineering table, actual pods, mezzanines and guard pins."""
    # Keep the parent boards alive while SWIG references to their pads are in use.
    boards = {sku: k.LoadBoard(str(HW/'output'/sku/(sku+'.kicad_pcb'))) for sku in ('core', 'io')}
    stack = {sku: {f.GetReference(): f for f in board.GetFootprints()} for sku, board in boards.items()}
    stack['base'] = footprints
    result = mating(stack, g2=True)
    with (folder/'e32.csv').open() as stream:
        pod = list(csv.DictReader(stream))
    require(len(pod) == 32, 'E32 row count')
    for i, line in enumerate(pod):
        require((int(line['pin']), int(line['row']), int(line['column'])) ==
                (i+1, i//16+1, i%16+1), ('E32 location', line))
        field = base_g2.E32[i]
        order = 'first' if field == 'GND' else 'last' if field.startswith('DET') else 'middle'
        require(line['contact_order'] == order, ('contact sequence', line))
        for src, dst in (('N', 'S'), ('E', 'W')):
            require(line[src] == field and line[dst] == base_g2.SWAP.get(field, field),
                    ('complementary contacts', line))
    for filename, data in guard_g2.artifacts().items():
        require((guard_g2.TARGET/filename).read_bytes() == data.encode(), ('stale pin file', filename))
    with (guard_g2.TARGET/'ef2_pins.csv').open() as stream:
        pins = list(csv.DictReader(stream))
    fpga = footprints['U850']
    require(fpga.GetValue() == 'EF2L15LG144B' and len(pins) == 144, 'wrong FPGA or pin count')
    for pin in pins:
        pad = fpga.FindPadByNumber(pin['pin'])
        require(pad is not None, ('missing guard pad', pin))
        net = pad.GetNetname()
        require(pin['pcb_net'] == ('' if net.startswith('unconnected-(') else net),
                ('package vs PCB', pin, net))
    result['guard'] = dict(mpn=fpga.GetValue(), pins=len(pins),
                           rtl_ports=sum(bool(p['rtl_port']) for p in pins),
                           vcc_3v3_pins=sum(p['pcb_net'] == 'AON3V3' for p in pins))
    return result


def check_endpoints(footprints, expected):
    """Reject both missing contacts and extra loads, including across sides."""
    contacts = {name: set() for name in expected}
    for ref, fp in footprints.items():
        for pad in fp.Pads():
            name = pad.GetNetname()
            if name in contacts:
                contacts[name].add((ref, pad.GetNumber()))
    for name, pads in expected.items():
        require(contacts[name] == pads, ('unexpected endpoints', name, contacts[name], pads))


def guard_connections(board, footprints, labels):
    """Read the idle fault path and the service pads back from the saved PCB."""
    def net(ref, pin):
        return point_by_pin(footprints[ref], pin)[1]

    # Trace both sides of each physical 244 channel. This identifies the actual
    # probe sites for a named RTL signal, even where the nets change at a buffer.
    links = {}
    for index in range(900, 909):
        ref = f'U{index}'
        gate = 'GND' if index < 905 else 'GUARD_OE_N'
        require(footprints[ref].GetValue() == 'SN74LVC244APWR'
                and net(ref, 1) == net(ref, 19) == gate
                and net(ref, 10) == 'GND' and net(ref, 20) == 'AON3V3', ('buffer supply or gate', ref))
        for a in (2, 4, 6, 8, 11, 13, 15, 17):
            y = 20-a
            pair = (net(ref, a), net(ref, y))
            if pair[0] == 'GND':
                require(not pair[1] or pair[1].startswith('unconnected-('), ('loaded spare', ref, a))
                continue
            require(pair not in links, ('duplicate buffer', ref, a))
            links[pair] = dict(device=ref, input_pin=a, output_pin=y, oe_n=gate)
    require(len(links) == 70, 'expected 40 inputs, 30 outputs and two unused 244 gates')
    spi = {}
    require(footprints['U840'].GetValue() == 'TMUX1511PWR', 'incorrect SPI isolator')
    for sel, outer, inner in ((1, 2, 3), (4, 5, 6), (10, 9, 8), (13, 12, 11)):
        require(net('U840', sel) == 'EF_SPI_ON', ('ungated SPI contact', sel))
        spi[net('U840', outer), net('U840', inner)] = dict(
            device='U840', board_pin=outer, fpga_side_pin=inner, select_pin=sel)
    paths = {}
    for pin, port, signal, path in guard_g2.pinmap():
        inside = net('U850', pin)
        row = dict(pin=pin, pcb_net=inside, board_net=signal, path=path)
        if path in ('I', 'O') and port != 'guard_ready_n':
            pair = (signal, inside) if path == 'I' else (inside, signal)
            link = links.pop(pair, None)
            require(link and link['oe_n'] == ('GND' if path == 'I' else 'GUARD_OE_N'),
                    ('missing or misdirected buffer', port, pair))
            row.update(link)
        elif path == 'S':
            require((signal, inside) in spi, ('broken SPI path', port))
            row.update(spi.pop((signal, inside)))
        else:
            require(inside == signal, ('unexpected direct net', port, inside, signal))
        paths[port] = row
    require(not links and not spi and len(paths) == 96, 'unaccounted FPGA channels')

    # DS400 tables 2-9-1 and 2-9-5. Internal MSPI and JTAG leave the
    # package D bus unused, with pull-ups until configuration completes.
    # U900 drives D0..D6 even when MR_N is held. Check the actual endpoints
    # independently of the pin allocator. Feature bits need a TD readback.
    mux = {}
    for index, pin in enumerate((2, 1, 11, 12, 27, 28, 34, 35)):
        alias = f'D{index}'
        require(alias in guard_g2.PADS[pin-1].split(','), ('configuration pin table', alias, pin))
        signal = net('U850', pin)
        require(signal and signal not in mux, ('shorted configuration data', alias))
        mux[signal] = set()
        if index == 7:
            require(signal == 'EF_DBG1' and not footprints['R834'].IsDNP(), 'D7 fixture path')
            mux[signal].add(('R834', '1'))
        else:
            row = next((p for p in paths.values() if p['pin'] == pin), None)
            require(row and row['path'] == 'I' and row.get('device') == 'U900'
                    and row['oe_n'] == 'GND' and not footprints['U900'].IsDNP(),
                    ('D bus must be input only', alias, pin))
            row['configuration_pad'] = alias
            mux[signal].add(('U900', str(row['output_pin'])))
        mux[signal].add(('U850', str(pin)))
    check_endpoints(footprints, mux)
    require(net('U850', 68).startswith('unconnected-(') or not net('U850', 68),
            'external configuration SCLK must remain unconnected')

    faults = {}
    for i, (a, b, y) in enumerate(((1, 2, 3), (4, 5, 6), (9, 10, 8), (12, 13, 11))):
        side = 'NESW'[i]
        raw = side+'_TX_FLT_N'
        tx, meter = f'U{350+11*i}', f'U{700+10*i}'
        require(raw == net(tx, 9) == net(meter, 3) == net('U341', b) == net('U342', b),
                ('raw TX fault or current alarm disconnected', side))
        require(net('U330', 18-2*i) == net('U341', a) == side+'_AUX_SEL'
                and net('U341', y) == side+'_MAIN_FAULT_N', ('idle fault hidden', side))
        require(net('U342', a) == side+'_A_TX' and net('U342', y) == side+'_TX_CLEAN',
                ('raw fault bypasses enable interlock', side))
        faults[side] = dict(fltb=tx+'.9', alert=meter+'.3', mask=net('U341', a),
                            report=net('U341', y), tx_gate=net('U342', y))

    silk = {(t.GetText(), position(t.GetPosition()), t.GetLayer(), t.IsMirrored(),
             position(t.GetTextSize()), t.GetTextThickness())
            for t in board.GetDrawings() if t.GetClass() == 'PCB_TEXT'}
    for x, y, text, height, *mirror in labels:
        back = bool(mirror and mirror[0])
        require((text, (x, y), k.B_SilkS if back else k.F_SilkS, back,
                 (height, height), round(height*135000)) in silk, ('incorrect board legend', text))
    pads = {}
    for i in range(19):
        ref = f'TP{820+i}'
        xy, signal, drill = point_by_pin(footprints[ref], 1)
        require(footprints[ref].GetLayer() == k.B_Cu and drill == (0, 0), ('service pad', ref))
        if i < 11:
            require(xy == (round(64.65+2.54*(i//2), 2), (54.33, 56.87)[i%2]),
                    ('JTAG jig alignment', ref, xy))
        pads[ref] = dict(net=signal, pcb_xy_mm=xy)
    for i, (pin, signal) in enumerate(guard_g2.EXPANSION.items()):
        ref, via = f'TP{831+i}', f'R{827+i}'
        require(net('U850', pin) == net(via, 1) == 'EF_'+signal
                and net(via, 2) == pads[ref]['net'] == 'TP_'+signal
                and footprints[via].GetValue() == '1k', ('fixture isolation resistor', ref))
        pads[ref].update(fpga_pin=pin, series_resistor=via)
    return dict(rtl_paths=paths, fault_paths=faults, pads=pads, orientation='Board top-view XY. Pads on back. '
                'TP820 is reference sense only. Leave X at (77.35, 56.87) empty. No powered attachment.')


def pilot_identity(board, footprints, supply, *, shared=False):
    """Trace each ID path, including which side powers and enables each switch."""
    def net(ref, pin):
        return point_by_pin(footprints[ref], pin)[1]

    def fitted(ref, value):
        fp = footprints[ref]
        require(not fp.IsDNP() and fp.GetValue() == value, ('identity BOM', ref, value))

    fitted('U1', 'CH32V307VCT6')
    readers = [f'U{152+30*i}' for i in range(4)] if shared else ['U1001']
    for ref in readers + ['U1002']:
        rail = 'BOOT3V3' if ref == 'U1002' else 'AON3V3'
        fitted(ref, 'TMUX1511PWR')
        require(net(ref, 14) == rail and net(ref, 7) == 'GND', ('ID switch supply', ref))
    expected, paths = {}, {}
    for i, (sel, a, b) in enumerate(((1, 2, 3), (4, 5, 6), (10, 9, 8), (13, 12, 11))):
        s = 'NESW'[i]
        ee, pull, series, esd = f'U{1010+i}', f'R{1010+i}', f'R{1030+i}', f'D{1010+10*i}'
        fitted(ee, 'AT21CS01-STUM10-T')
        fitted(pull, '1k 1%')
        fitted(series, '22R')
        fitted(esd, 'PESD5V0U1UL')
        require(net(pull, 2) == 'AON3V3' and net(esd, 2) == net(ee, 3) == 'GND'
                and (not net(ee, 2) or net(ee, 2).startswith('unconnected-(')), ('ID bias', s))
        reader, rs, ra, rb = (readers[i], 10, 9, 8) if shared else ('U1001', sel, a, b)
        require(net(reader, rs) == net('U337', sel) == net(f'U{352+11*i}', 3) == s+'_A_TX'
                and net('U1002', sel) == net('U336', sel) == net(f'U{320+i//2}', 5+4*(i%2))
                == s+'_LAT', ('ID must follow pilot and selected parent', s))
        expected[s+'_ID_HOST'] = {('U1', str(i+1)), (pull, '1'), (reader, str(ra))}
        expected[s+'_ID_BUS'] = {(reader, str(rb)), (series, '2'), ('U1002', str(a))}
        expected[s+'_IDQ'] = {(f'J{i+1}', '2'), (series, '1'), (esd, '1')}
        expected[s+'_ID_EE'] = {('U1002', str(b)), (ee, '1')}
        paths[s] = dict(mcu=f'PE{i+2}', reader_select=s+'_A_TX', contact=f'J{i+1}.2',
                        responder_select=s+'_LAT', responder=ee, opposite_responder=f'U{1010+(i+2)%4}')
        if shared:
            require([net(reader, pin) for pin in (1, 2, 3, 4, 13)] ==
                    [s+'_ISO', s+'_EVENT', s+'_IO_EVENT', 'GND', 'GND'], ('ID / EVENT partition', s))
            paths[s].update(reader=reader, reader_channel=3, event_channel=1)
    check_endpoints(footprints, expected)

    # A read uses one board's host and the opposite board's EEPROM. Count
    # branches and the traces to disabled switches, which still load IDQ.
    lengths = dict.fromkeys(expected, 0.)
    vias = dict.fromkeys(expected, 0)
    for track in board.GetTracks():
        name = track.GetNetname()
        if name in expected:
            if track.GetClass() == 'PCB_VIA':
                vias[name] += 1
            else:
                lengths[name] += track.GetLength()/1e6
    for s, other in zip('NESW', 'SWNE'):
        active = (s+'_ID_HOST', s+'_ID_BUS', s+'_IDQ',
                  other+'_IDQ', other+'_ID_BUS', other+'_ID_EE')
        require(all(lengths[n] > 0 for n in active), ('missing ID trace', s))
        paths[s].update(opposite_face=other, loaded_trace_mm=round(sum(lengths[n] for n in active), 2),
                        vias=sum(vias[n] for n in active))

    # DS20005857D §§3.5, 4.1.1, 8.2–8.3. One example, not a record format.
    # Reset, recovery, discovery slot, three high gaps (start/restart/stop).
    # 3 address bytes and 16 data bytes, 8 bits + ACK/NACK each. All in us.
    read_us = 500 + 20 + 30 + 3*180 + (3+16)*9*16
    commits_us = 2*(96*2 + 3*2)  # 500 kHz with 2 us CS setup, hold and high.
    budget_ms = min(e['pilot_min_id_budget_ms'] for e in supply['edges'])
    balance_ms = budget_ms - (read_us+commits_us)/1000
    require(balance_ms > 0, 'ID example exceeds pilot timeout')
    # Two fitted series resistors, two TMUX1511 channels (4.5 ohm each,
    # SCDS390B electrical characteristics), 7 ohm extra allowance.
    # Screen a lumped 100 pF line at RPUP +1%. No parasitic load modelling.
    series_ohm = 2*22 + 2*4.5 + 7
    rise_us = -math.log(.30)*(1010+series_ohm)*100e-6
    return dict(paths=paths, payload_bytes=16, bit_slot_us=16, read_ms=read_us/1000,
                prove_and_main_ms=commits_us/1000, available_ms=budget_ms,
                remaining_ms=round(balance_ms, 3), load_pF=100, series_ohm=series_ohm,
                zero_to_70pct_us=round(rise_us, 3), release_us=1.25, sample_us=1.75,
                sample_slack_us=round(1.75-1.25-rise_us, 3),
                scope='Loaded trace totals include stubs on both boards, excluding vertical travel '
                'and the connector. Capacitance is assumed independently. Example high-speed '
                'random sequential read after discovery. Verify SI/O '
                'recharge, levels at both ends, rise time, jitter and parasitic power on hardware. '
                'Balance excludes polling, software, retries and scheduling. No firmware timing claim.')


def transition_budget(footprints):
    """Screen stored charge and an unloaded rail step using fitted PCB values."""
    # Both assemblies fit the same passives. Use the saved pad pairs, including
    # both opposite faces for TX ramp loading, not a copy of the design BOM.
    parts = {}
    for ref, fp in footprints.items():
        if ref[0] in 'RC' and ref[1:].isdigit() and not fp.IsDNP():
            ends = frozenset(point_by_pin(fp, pin)[1] for pin in (1, 2))
            parts.setdefault((ref[0], ends), []).append((ref, fp.GetValue().split()[0]))

    def resistor(a, b='GND'):
        rows = parts.get(('R', frozenset((a, b))), [])
        require(len(rows) == 1, ('check discharge network', a, b, rows))
        value = rows[0][1]
        if 'k' in value:
            return float(value.replace('k', '.')) * 1000
        require(value.endswith('R'), ('unexpected resistance unit', rows))
        return float(value[:-1])

    def capacitors(node):
        rows = sorted(parts.get(('C', frozenset((node, 'GND'))), []))
        require(rows, ('missing rail capacitance', node))
        total = sum(float(v[:-1]) * {'u': 1, 'n': .001, 'p': 1e-6}[v[-1]] for _, v in rows)
        return dict(refs=[ref for ref, _ in rows], uF=round(total, 6))

    def divider(node, key):
        uv, ov = key+'_UV', key+'_OV'
        return resistor(node, uv) + resistor(uv, ov) + resistor(ov)

    def limit(key):
        tap = key+'_ITAP'
        # LS2406ERQ23 tables 2-3. A change of CSS needs a new ramp model.
        require(capacitors(key+'_SS')['uF'] == .1, ('review soft start', key))
        return 28000 / (resistor(key+'_ILIM', tap) + resistor(tap))

    caps = {n: capacitors(n) for n in ('BUS20', 'EXPORT20', *(s+'_MP' for s in 'NESW'))}
    start = 20.
    tss = 16.7
    trunk = limit('TRUNK')
    bleed = 1 / (1/resistor('EXPORT20') + 1/divider('EXPORT20', 'EXT'))
    tau_ext = bleed * caps['EXPORT20']['uF'] / 1000
    edges = {}
    for side, mate in zip('NESW', 'SWNE'):
        node, mv, ref = side+'_MP', side+'_MV', side+'_DRY_REF'
        top, bottom = resistor(node, mv), resistor(mv)
        dry_ref = 3.3 * resistor(ref) / (resistor('BOOT3V3', ref) + resistor(ref))
        dry = dry_ref * (top+bottom) / bottom
        # A single detached face has one MP bank. Once mated, the TX switch
        # must charge both MP banks before the opposite RX can feed its BUS20.
        single = caps[node]['uF']
        tau = single / (1/(top+bottom) + 1/divider(node, side+'_M')) / 1000
        tx, rx = limit(side+'_TXLS'), limit(mate+'_RXLS')
        edges[side] = dict(mate=mate, dry_nominal_V=round(dry, 4), tau_ms=round(tau, 3),
                           initial_mJ=round(.0005*single*start**2, 3),
                           after_20ms_V=round(start*math.exp(-20/tau), 3),
                           decay_to_dry_ms=round(tau*math.log(start/dry), 3),
                           tx_ramp_mean_mA=round((single+caps[mate+'_MP']['uF'])*start/tss, 3),
                           nominal_tx_A=round(tx, 4), nominal_peer_rx_A=round(rx, 4),
                           nominal_trunk_minus_tx_mA=round(1000*(trunk-tx), 2))
    return dict(capacitors=caps, initial_V=start, nominal_ramp_ms=tss, edges=edges,
                nominal_trunk_A=round(trunk, 4), export_tau_ms=round(tau_ext, 3),
                export_ramp_mean_mA=round(caps['EXPORT20']['uF']*start/tss, 3),
                bus_ramp_mean_mA=round(caps['BUS20']['uF']*start/tss, 3),
                idle_export_above_15mV_reverse_after_100mV_step_ms=round(
                    tau_ext*math.log(start/(start-.100+.015)), 3),
                scope='Nominal linear ramps and a disconnected RC decay. No other loads, backfeed, '
                'leakage, DC bias, tolerance or harness. The 100 mV input step assumes instant '
                'isolation of an unloaded EXPORT20 bank. It is not a predicted FLTB width. '
                'Do not use decay estimates as a reconnect delay. Require measured DRY and '
                'the full dwell. Measure droop, reverse flags, latch state, inrush and discharge.')


def seam_budget(routed):
    """Screen all four source/receiver directions using saved PCB copper."""
    cold = Circuit('base')
    power_g2.populate(cold)
    require(cold.parts['R312'].value == '100k 0.1%' and cold.parts['R313'].value == '24k9 0.1%',
            'recalculate SYS5 corners for the fitted LMR33630 divider')
    # SNVSAN3F / LMR33630 electrical characteristics, FB and IFB.
    # Allow either sign of 50 nA (the input direction normally adds voltage).
    low = .985*(1 + 100*.999/(24.9*1.001)) - 50e-9*100100
    high = 1.015*(1 + 100*1.001/(24.9*.999)) + 50e-9*100100
    feed = 4.85
    require(low > feed and high < 5.25, 'review static 5 V set point')
    edges = []
    for row in routed['seam_copper']:
        # Extra 30% on the estimated positive path for temperature. The
        # shunts, switches, pod and return retain a separate 1 ohm allowance.
        resistance = row['pilot_milliohm'] * 1.30 / 1000
        screen = power_g2._pilot_budget(cold, feed=feed, copper_ohm=resistance)
        low_line = power_g2._pilot_budget(cold, feed=4.75, copper_ohm=resistance)
        require(all(v['clears_screen'] for v in screen), ('pilot at operating feed', row))
        # Diagnostic low-line results are kept even when they fail. Never
        # turn a failed threshold crossing into a negative or finite rise.
        margin = min(min(v['uv_margin_mV'], v['por_margin_mV']) for v in screen)
        low_margin = min(min(v['uv_margin_mV'], v['por_margin_mV']) for v in low_line)
        # LS2406E datasheet typical RDS(ON) at 1 A, extrapolated for first
        # order screening only. Three switches and two 20 milliohm shunts.
        main = row['main_milliohm'] + 3*24 + 2*20
        edges.append(dict(source=row['source'], sink=row['sink'],
                          main_partial_drop_at_1A5_mV=round(main*1.5, 2),
                          main_partial_loss_at_1A5_mW=round(main*1.5**2, 2),
                          pilot_copper_hot_ohm=round(resistance, 6),
                          pilot_min_margin_mV=margin, stress_min_margin_mV=low_margin,
                          pilot_min_dwell_margin_ms=min(v['dwell_margin_ms'] for v in screen),
                          pilot_min_id_budget_ms=min(v['id_and_commit_budget_ms'] for v in screen),
                          stress_clears_screen=all(v['clears_screen'] for v in low_line),
                          pilot_cases=screen, stress_cases=low_line))
    require([(e['source'], e['sink']) for e in edges] == list(zip('NESW', 'SWNE')),
            'missing directional power check')
    return dict(local_SYS5_static_V=[round(low, 4), round(high, 4)], pilot_feed_V=feed,
                feed_to_static_low_mV=round(1000*(low-feed), 2), stress_feed_V=4.75,
                edges=edges, timing_scope='Receiver CT effective 13.5..22.8 nF. Check the 28 ms dry qualifier '
                'plus 1 ms settling before capture. Within the 239 ms earliest timeout reserve 10 ms for '
                'decode and ROLE, 6 ms for digital dwell, 4 ms to see MAIN wet. Require at least 10 ms '
                'for a fresh ID, a local budget decision and two FPGA commits. Validate all times on hardware.',
                scope='Fixture targets, not ratings. Check SYS5 at the source during startup. '
                'Static divider bounds exclude transient, line, ripple and load effects. Pilot estimates use '
                'one source, a 1 ohm allowance outside the positive PCB trace, 1.30x copper, assumed '
                'diode drops and interpolated light-load dropout. MAIN is a single loaded branch with '
                'typical switches, shunts and positive discrete copper at 20 C. Excludes connector, '
                'plane spreading, return and heating. No selective fault isolation is inferred.')


def audit(folder, report=None, *, model=None, supply_fn=seam_budget):
    require(__debug__, 'Run without -O. Hardware truth tables use assertions.')
    folder = folder.resolve()
    if model is None:
        model = base_g2.circuit()
        build_g2.configure(model)
    shared = model.generation == 'G2S'
    require(shared == (supply_fn is not seam_budget), 'match the power model to the board revision')
    power = io.StringIO()
    with contextlib.redirect_stdout(power):
        power_g2._check()
        guard_g2.check_hardware()
    path = folder/'base.kicad_pcb'
    before = digest(path)
    with tempfile.TemporaryDirectory() as work:
        xml, tests = rules(folder, 'base', Path(work))
    board = k.LoadBoard(str(path))
    footprints, counts = terminals(board, xml, folder, 'base', model=model)
    for ref, part in model.parts.items():
        fp = footprints[ref]
        require((position(fp.GetPosition()), fp.GetLayerName()) == ((part.x, part.y), part.side+'.Cu')
                and abs((fp.GetOrientationDegrees()-part.rot+180) % 360-180) < 1e-6,
                ('board vs floorplan', ref))
    ports = interfaces(folder, footprints)
    service = guard_connections(board, footprints, model.silk_labels)
    bypass = local_bypass(footprints)
    copper = copper_data('base', board, g2=True)
    sense = check_sense.screen(path, 'g2')
    require(len(sense['channels']) == 8, 'missing current path')
    require(not sense['shared_load'] and not sense['shared_bus'],
            ('shared shunt pickup', sense['shared_load'], sense['shared_bus']))
    channels = check_channels.screen(path, 'base', .02)
    require(before == digest(path) == sense['pcb_sha256'] == channels['pcb_sha256'],
            'board changed during audit')
    files = ('*.kicad_sch', '*.kicad_sym', 'base.kicad_pro', 'base.kicad_pcb', '*.csv',
             'fp-lib-table', 'sym-lib-table', 'base-schematic.pdf')
    signature = {p.name: digest(p) for mask in files for p in sorted(folder.glob(mask))}
    supply = supply_fn(copper['routed_dc'])
    data = dict(board=model.generation+' / E32', checks=tests, counts=counts, interfaces=ports, copper=copper,
                guard_connections=service, current_pickup=sense, channel_review=channels, local_bypass=bypass,
                power_design_screen=power.getvalue().splitlines(),
                routed_supply=supply, pilot_identity=pilot_identity(board, footprints, supply, shared=shared),
                transitions=transition_budget(footprints),
                sha256=signature, scope='Static engineering checks only. No vendor FPGA fit, '
                'thermal, EMI, hot-plug, analogue timing, production or hardware qualification.')
    if report:
        report.write_text(json.dumps(data, indent=2, allow_nan=False, ensure_ascii=False)+'\n')
    print(tests['kicad'], counts, ports)
    print('ERC, DRC, parity and opens: 0. Protected copper:', copper['protected_items_verified'])
    print('Shared sense copper (power / VBUS):', sense['shared_load'], sense['shared_bus'])
    return data


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--folder', type=Path, default=build_g2.DEST)
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    audit(args.folder, args.report)
