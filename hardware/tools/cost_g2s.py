"""Reconcile G2/G2S schematic references against one China price snapshot."""
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from decimal import Decimal
import json
from pathlib import Path
import re


PRICES = Path(__file__).resolve().parents[1] / 'budget' / 'g2_shared_cn.csv'
SPECS = (('value', 'value'), ('footprint', 'fp'), ('lcsc', 'lcsc'),
         ('sheet', 'pg'), ('dnp', 'dnp'), ('note', 'note'))
R04 = 'Resistor_SMD:R_0402_1005Metric'
# Only these exact value / footprint pairs use a representative passive SKU.
# Keep precision dividers and different voltage or power ratings separate.
PASSIVES = {
    ('Capacitor_SMD:C_0402_1005Metric', '100n 10V'): '0402B104K100NT',
    ('Capacitor_SMD:C_0603_1608Metric', '18n 10% 50V X7R'): '0603B183K500NT',
    ('Capacitor_SMD:C_0805_2012Metric', '15n 5% 50V C0G'): 'C2012C0G1H153JT000N',
}
for _ohms, _code in [('2k2', '2201'), ('10k', '1002'), ('22k', '2202'), ('47k', '4702'),
                      ('68k', '6802'), ('100k', '1003'), ('470k', '4703')]:
    for _suffix in ('', ' 1%'):
        PASSIVES[R04, _ohms + _suffix] = '0402WGF' + _code + 'TCE'


@dataclass(frozen=True)
class Quote:
    mpn: str
    lcsc: str
    price: Decimal
    stock: int
    moq: int
    url: str
    date: str


def _quotes():
    prices = {}
    with PRICES.open(encoding='utf-8', newline='') as f:
        for row in csv.DictReader(f):
            if not row['cny_each']:
                continue
            q = Quote(row['mpn'], row['lcsc'], Decimal(row['cny_each']),
                      int(row['stock']), int(row['moq']), row['url'], row['date'])
            if (q.mpn in prices or row['qty_min'] or not q.price.is_finite() or q.price <= 0
                    or q.stock < 0 or q.moq < 1 or not q.lcsc
                    or not q.url.startswith('https://item.szlcsc.com/')):
                raise ValueError(('Expected one public China unit price per SKU', row))
            prices[q.mpn] = q
    return prices


def _mpn(p):
    if p is None:
        return None
    return PASSIVES.get((p.fp, p.value), p.value)


def _sort(key):
    return [int(x) if x.isdigit() else x for x in re.split(r'(\d+)', key)]


def _board(c, prices):
    # Connector choice changes the physical reference, never the priced ICs.
    parts = {r: p for r, p in c.parts.items() if not p.dnp and not r.startswith(('TP', 'H'))}
    if not {'J7', 'J8'} <= parts.keys():
        raise ValueError('Expected both assembly options on the common PCB')
    del parts['J7']  # Core fits J8. IO substitutes exactly one unpriced J7.
    chips = Counter()
    demand = Counter()
    for r, p in parts.items():
        m = _mpn(p)
        if r.startswith('U'):
            chips[m] += 1
        if m in prices:
            if p.lcsc and p.lcsc != prices[m].lcsc:
                raise ValueError(('Conflicting C code', r, m, p.lcsc, prices[m].lcsc))
            demand[m] += 1
    priced = chips.keys() & prices.keys()
    count = sum(chips.values())
    covered = sum(chips[m] for m in priced)
    # A shared part moving from an edge sheet to the parent sheet must not
    # appear as four savings. Report the complete affected sheet population.
    sections = {'Cold bias', 'Port voltage', 'Parent latch', 'Power grants', 'Pilot identity', 'Hard inhibit'}
    power = {r for r, p in parts.items() if p.pg in sections or p.pg.startswith('Edge ')}
    summary = dict(fitted=len(parts), fitted_by_kind=dict(Counter(re.match('[A-Z]+', r)[0] for r in parts)),
                   selection_and_edges=dict(fitted=len(power), ic_count=sum(r.startswith('U') for r in power),
                       sheets=sorted({parts[r].pg for r in power})),
                   logic_packages=sum(q for m, q in chips.items() if m.startswith(('SN74', '74HC'))),
                   ic_count=count, ic_priced=covered,
                   ic_coverage_pct=round(100 * covered / count, 2) if count else None,
                   ic_mpn_count=len(chips), ic_mpn_priced=len(priced),
                   ic_missing={m: chips[m] for m in sorted(chips.keys() - priced)},
                   ic_cny=sum((prices[m].price * chips[m] for m in priced), Decimal(0)) if covered else None)
    return parts, demand, summary


def _pin(p, k):
    if p is None or k not in p.pins:
        return None
    label, net = p.pins[k]
    return [label, net, p.roles.get(k, 'passive')]


def _changes(old, new, group, ref):
    a, b = old.parts.get(ref), new.parts.get(ref)
    if a is None and b is None:
        raise ValueError(('Unknown change reference', ref))
    pins = set(a.pins if a else ()) | set(b.pins if b else ())
    edits = {k: [_pin(a, k), _pin(b, k)] for k in sorted(pins, key=_sort) if _pin(a, k) != _pin(b, k)}
    if a is None or b is None:
        action = 'add' if b else 'remove'
    elif a.dnp != b.dnp:
        action = 'remove' if b.dnp else 'add'
    elif (_mpn(a), a.fp) != (_mpn(b), b.fp):
        action = 'replace'
    else:
        action = 'rewire' if edits else 'metadata'
    row = dict(group=group, ref=ref, action=action)
    for side, p in [('old', a), ('new', b)]:
        for column, attr in SPECS:
            row[side + '_' + column] = getattr(p, attr, '')
    # pad -> [before, after]. Each side is [label, net, ERC role] or null for an absent pad.
    row['pin_changes'] = json.dumps(edits, ensure_ascii=False, separators=(',', ':'))
    return row


def _totals(lines):
    result = {key: sum(line[key] for line in lines)
              for key in ('old_qty', 'new_qty', 'old_cny', 'new_cny')}
    result['removed'] = result['old_qty'] - result['new_qty']
    result['saving_cny'] = result['old_cny'] - result['new_cny']
    return result


def _line(group, action, a, b, refs):
    row = dict(group=group, action=action, refs=' '.join(refs))
    for side, q in [('old', a), ('new', b)]:
        qty = len(refs) if q else 0
        row.update({side + '_mpn': q.mpn if q else '', side + '_lcsc': q.lcsc if q else '',
                    side + '_qty': qty, side + '_cny_each': q.price if q else '',
                    side + '_cny': q.price * qty if q else 0, side + '_url': q.url if q else '',
                    side + '_date': q.date if q else ''})
    row['saving_cny'] = row['old_cny'] - row['new_cny']
    return row


def _batch(n, before, after, prices, related, delta):
    stock = {}
    for m in sorted(before.keys() | after.keys()):
        q = prices[m]
        old, new = before[m] * n, after[m] * n
        stock[m] = dict(lcsc=q.lcsc, stock=q.stock, moq=q.moq, related=m in related,
                        old_need=old, new_need=new, old_short=max(old - q.stock, 0),
                        new_short=max(new - q.stock, 0), old_below_moq=0 < old < q.moq,
                        new_below_moq=0 < new < q.moq)
    return dict(old_cny=n * delta['old_cny'], new_cny=n * delta['new_cny'],
                saving_cny=n * delta['saving_cny'], stock=stock)


def _options(before, after, fitted, prices, groups, delta):
    """Separate packaging price from functional integration, with no stock assumptions."""
    dual, alt, quad = (prices[k] for k in ('TLV9032DSGR', 'TLV9032PWR', 'TLV9034PWR'))
    if (before[dual.mpn], after[dual.mpn], before[quad.mpn], after[quad.mpn]) != (4, 0, 0, 2):
        raise ValueError('Revisit comparator quantities')
    packs = groups.get('array')
    package_only = 4 * (dual.price - alt.price)
    result = dict(
        dual_TSSOP8_only=dict(mpn=alt.mpn, lcsc=alt.lcsc, url=alt.url, stock=alt.stock,
                              qty=4, unit_cny=alt.price, saving_cny=package_only,
                              G2S_additional_saving_cny=delta['saving_cny']-package_only,
                              scope='Price sensitivity only. Requires a different footprint and layout.'),
        quad_TSSOP14_only=dict(saving_cny=groups['wet']['saving_cny'],
                                removed=groups['wet']['removed']),
        digital_changes_excluding_arrays_and_comparators=dict(
            saving_cny=sum(groups[k]['saving_cny'] for k in ('arm', 'dwell', 'host', 'inputs', 'spst')),
            removed=sum(groups[k]['removed'] for k in ('arm', 'dwell', 'host', 'inputs', 'spst'))))
    if packs:
        result['placement_break_even_cny'] = -packs['saving_cny'] / packs['removed']
    # A price comparison for functionally different alternatives. Do not
    # include these or their unpriced surrounding networks in the ledger.
    # U395 is the fifth TPS22919. It is not one of the four pilot outputs.
    monitors = ['U'+str(700+10*i+j) for i in range(4) for j in range(2)]
    pilots = ['U'+str(352+11*i) for i in range(4)]
    for tag, refs, name, substitute in (
            ('pilot_current', monitors[1::2], 'INA226AIDGSR', 'INA4235AIYBJR'),
            ('all_current', monitors, 'INA226AIDGSR', 'INA4235AIYBJR'),
            ('pilot_switch', pilots, 'TPS22919DCKR', 'TPS2054BDR')):
        qty = len(refs)
        if (after[name] != before[name] or after[substitute] or
                any(fitted[r].value != name for r in refs)):
            raise ValueError(('revisit four-channel comparison', name))
        result[tag] = dict(retained=name, refs=refs, count=qty, cost_cny=qty*prices[name].price,
                           alternative=substitute, alternative_count=qty//4,
                           alternative_cost_cny=qty//4*prices[substitute].price,
                           scope='IC subtotal only. Different control, fault or monitoring interfaces.')
    return result


def _csv(path, rows, columns):
    with path.open('w', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=columns, lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)


def write(old, c, folder):
    """Write per-reference and grouped material changes. Return a JSON-compatible summary."""
    prices = _quotes()
    start, before, g2 = _board(old, prices)
    end, after, g2s = _board(c, prices)
    changes = []
    transitions = defaultdict(list)
    related = set()
    for ref in sorted(old.parts.keys() | c.parts.keys() | c.changes.keys(), key=_sort):
        a, b = old.parts.get(ref), c.parts.get(ref)
        if ref not in c.changes:
            # PCB coordinates may have been updated after schematic generation.
            if a is None or b is None or any(getattr(a, k) != getattr(b, k)
                    for k in ('fp', 'value', 'lcsc', 'dnp', 'pins', 'roles', 'pg', 'note')):
                raise ValueError(('Change without a group', ref))
            continue
        if ref in ('J7', 'J8'):
            raise ValueError('Changed assembly option requires separate Core/IO costing')
        group = c.changes[ref]
        row = _changes(old, c, group, ref)
        changes.append(row)
        p, q = start.get(ref), end.get(ref)
        related.update(_mpn(x) for x in (p, q) if x)
        if row['action'] in ('rewire', 'metadata') or not (p or q):
            continue
        for part in (p, q):
            if part and _mpn(part) not in prices:
                raise ValueError(('No public price for changed part', group, ref, part.value, part.fp))
        transitions[group, row['action'], prices.get(_mpn(p)), prices.get(_mpn(q))].append(ref)

    lines = [_line(*key, refs) for key, refs in transitions.items()]
    lines.sort(key=lambda line: (line['group'], _sort(line['refs'].split()[0])))
    groups = {g: _totals([line for line in lines if line['group'] == g])
              for g in sorted(set(c.changes.values()))}
    delta = _totals(lines)
    # Reconstruct the new quantities from the transactions, independent of board totals.
    check = before.copy()
    for line in lines:
        if line['old_qty']:
            check[line['old_mpn']] -= line['old_qty']
        if line['new_qty']:
            check[line['new_mpn']] += line['new_qty']
    if {k: v for k, v in check.items() if v} != dict(after) or delta['removed'] != len(start) - len(end):
        raise ValueError('Material ledger does not reconcile with the two assembled boards')
    summary = dict(
        basis='立创中国站公开标价线性估算，未提供数量阶梯。排除 DNP、TP、H，Core 装 J8，IO 装 J7。'
              '金额仅比较增删与替换物料，另列全板 U 位号公开价小计，两项有重叠。'
              '非整板 BOM。库存按各版本整板用量独立比较，未含备损、整包取整和起购补量。'
              '无现货的公开价仅供估算，缺价 IC 从小计排除。正数为节省，负数为增支。',
        g2=g2, g2s=g2s, groups=groups, delta=delta,
        options=_options(before, after, end, prices, groups, delta),
        batches={str(n): _batch(n, before, after, prices, related, delta) for n in (30, 100)})
    folder.mkdir(parents=True, exist_ok=True)
    # A pin-only revision still emits an empty ledger with the same header.
    fields = [side + '_' + key for side in ('old', 'new') for key, _ in SPECS]
    _csv(folder / 'changes.csv', changes, ['group', 'ref', 'action', *fields, 'pin_changes'])
    _csv(folder / 'cost-delta.csv', lines, list(_line('', '', None, None, [])))
    # Retain Decimal through all arithmetic and both CSVs. Convert only for JSON consumers.
    return json.loads(json.dumps(summary, default=float, allow_nan=False))
