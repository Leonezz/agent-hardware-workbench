#!/usr/bin/env python3
"""Reproducible partial-BOM cost calculator for G1 30-set LCSC price snapshots.

IMPORTANT: This covers only the tracked key IC / discrete snapshot items from
hardware/output/{base,core,io}/bom.csv. Uncovered / out-of-stock items are listed
separately and are NEVER treated as $0.00. It is NOT a complete BOM and must not
be used as full-unit or final product pricing.
"""

from __future__ import annotations

import argparse
from collections import Counter
import csv
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
from pathlib import Path
import sys
from typing import Iterable, Sequence

DEFAULT_CSV_PATH = Path(__file__).resolve().parent / "bom_snapshot_g1_30sets.csv"
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent.parent / "output"
VALID_SCOPES = frozenset({"base", "core_delta", "io_delta", "alternative"})
VALID_STATUSES = frozenset({"priced", "uncovered"})
SCOPE_TO_BOARD = {
    "base": "base",
    "core_delta": "core",
    "io_delta": "io",
}
PARTIAL_BOM_DISCLAIMER = (
    "仅基于 hardware/output/{base,core,io}/bom.csv 实装物料的关键芯片 30 套各板独立阶梯实查快照（非完整 BOM）。"
    "无货或缺少精确型号阶梯的器件已单列未覆盖且绝不按 0 美元计入合计；"
    "另未含阻容、电感、其余二极管/ESD/MOS/三极管、未列晶振/LED、E28/F24/JR28/Type-C/排母接插件、磁吸、PCB、贴装及外壳，"
    "严禁据此作为完整 BOM 或整机/成品定价。"
)
CENT = Decimal("0.01")
FOUR_DP = Decimal("0.0001")


class BomValidationError(ValueError):
    """Raised when the BOM snapshot CSV has invalid fields or inconsistent math."""


@dataclass(frozen=True)
class BomItem:
    scope: str
    status: str
    replaces_group: str
    group: str
    model: str
    bom_footprint: str
    lcsc_part: str
    qty_per_unit: int
    pricing_tier_sets: int
    tier_qty: int
    applied_ladder_qty: int | None
    stock_qty: int | None
    unit_price_usd: Decimal | None
    subtotal_usd: Decimal | None
    snapshot_date: str
    link: str
    uncovered_reason: str = ""
    notes: str = ""


@dataclass(frozen=True)
class AlternativeSummary:
    group: str
    replaces_group: str
    alternative_cost_usd: Decimal
    replaced_group_cost_usd: Decimal
    delta_usd: Decimal
    base_if_substituted_usd: Decimal
    core_if_substituted_usd: Decimal
    io_if_substituted_usd: Decimal


@dataclass(frozen=True)
class LowStockWarning:
    scope: str
    group: str
    model: str
    lcsc_part: str
    tier_qty: int
    stock_qty: int
    shortfall_qty: int
    unit_price_usd: Decimal
    subtotal_usd: Decimal
    link: str


@dataclass(frozen=True)
class BomSummary:
    is_complete_bom: bool
    disclaimer: str
    snapshot_dates: tuple[str, ...]
    items: tuple[BomItem, ...]
    priced_items: tuple[BomItem, ...]
    uncovered_items: tuple[BomItem, ...]
    low_stock_warnings: tuple[LowStockWarning, ...]
    base_group_subtotals_usd: dict[str, Decimal]
    core_delta_group_subtotals_usd: dict[str, Decimal]
    io_delta_group_subtotals_usd: dict[str, Decimal]
    base_partial_total_usd: Decimal
    core_delta_partial_total_usd: Decimal
    core_partial_total_usd: Decimal
    io_delta_partial_total_usd: Decimal
    io_partial_total_usd: Decimal
    alternatives: tuple[AlternativeSummary, ...]


def round_usd(amount: Decimal) -> Decimal:
    """Round USD amounts to 2 decimal places using commercial half-up rounding."""
    if not amount.is_finite():
        raise BomValidationError(f"Non-finite USD amount: {amount!r}")
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


def _parse_positive_int(raw: str, field: str, row_num: int) -> int:
    text = raw.strip()
    if not text or not text.isdigit():
        raise BomValidationError(f"Row {row_num}: invalid integer for {field}: {raw!r}")
    value = int(text)
    if value <= 0:
        raise BomValidationError(f"Row {row_num}: {field} must be > 0, got {value}")
    return value


def _parse_optional_non_negative_int(raw: str, field: str, row_num: int) -> int | None:
    text = raw.strip()
    if not text:
        return None
    if not text.isdigit():
        raise BomValidationError(f"Row {row_num}: invalid non-negative integer for {field}: {raw!r}")
    return int(text)


def _parse_positive_decimal(raw: str, field: str, row_num: int) -> Decimal:
    text = raw.strip()
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise BomValidationError(f"Row {row_num}: invalid decimal for {field}: {raw!r}") from exc
    if not value.is_finite():
        raise BomValidationError(f"Row {row_num}: non-finite decimal for {field}: {raw!r}")
    if value <= 0:
        raise BomValidationError(f"Row {row_num}: {field} must be > 0, got {raw!r}")
    return value


def _validate_iso_date(raw: str, row_num: int) -> str:
    text = raw.strip()
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise BomValidationError(f"Row {row_num}: invalid ISO snapshot_date {raw!r}") from exc
    return text


def load_bom_snapshot(csv_path: Path = DEFAULT_CSV_PATH) -> list[BomItem]:
    """Load and strictly validate a partial-BOM CSV snapshot."""
    required_columns = {
        "scope",
        "status",
        "replaces_group",
        "group",
        "model",
        "bom_footprint",
        "lcsc_part",
        "qty_per_unit",
        "pricing_tier_sets",
        "tier_qty",
        "applied_ladder_qty",
        "stock_qty",
        "unit_price_usd",
        "subtotal_usd",
        "snapshot_date",
        "link",
        "uncovered_reason",
    }
    items: list[BomItem] = []
    seen_scope_model: set[tuple[str, str]] = set()

    with Path(csv_path).open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            raise BomValidationError("BOM CSV is empty or missing header row")
        missing = required_columns - set(reader.fieldnames)
        if missing:
            raise BomValidationError(f"BOM CSV missing columns: {sorted(missing)}")

        for row_num, row in enumerate(reader, start=2):
            if None in row:
                raise BomValidationError(
                    f"Row {row_num}: unexpected extra CSV columns (check unquoted commas): {row[None]!r}"
                )
            scope = (row["scope"] or "").strip()
            if scope not in VALID_SCOPES:
                raise BomValidationError(
                    f"Row {row_num}: invalid scope {scope!r}, expected one of {sorted(VALID_SCOPES)}"
                )
            status = (row["status"] or "").strip()
            if status not in VALID_STATUSES:
                raise BomValidationError(
                    f"Row {row_num}: invalid status {status!r}, expected one of {sorted(VALID_STATUSES)}"
                )

            replaces_group = (row["replaces_group"] or "").strip()
            group = (row["group"] or "").strip()
            model = (row["model"] or "").strip()
            bom_footprint = (row["bom_footprint"] or "").strip()
            lcsc_part = (row["lcsc_part"] or "").strip()
            link = (row["link"] or "").strip()
            uncovered_reason = (row["uncovered_reason"] or "").strip()
            notes = (row.get("notes") or "").strip()
            snapshot_date = _validate_iso_date(row["snapshot_date"] or "", row_num)

            if not group or not model or not bom_footprint:
                raise BomValidationError(
                    f"Row {row_num}: group, model, and bom_footprint must be non-empty"
                )
            key = (scope, model)
            if key in seen_scope_model:
                raise BomValidationError(
                    f"Row {row_num}: duplicate (scope, model) entry {key!r}"
                )
            seen_scope_model.add(key)

            if scope == "alternative" and not replaces_group:
                raise BomValidationError(
                    f"Row {row_num}: alternative item {model!r} must declare replaces_group"
                )
            if scope != "alternative" and replaces_group:
                raise BomValidationError(
                    f"Row {row_num}: non-alternative item {model!r} must not set replaces_group"
                )

            qty = _parse_positive_int(row["qty_per_unit"] or "", "qty_per_unit", row_num)
            tier_sets = _parse_positive_int(
                row["pricing_tier_sets"] or "", "pricing_tier_sets", row_num
            )
            tier_qty = _parse_positive_int(row["tier_qty"] or "", "tier_qty", row_num)
            if tier_qty != qty * tier_sets:
                raise BomValidationError(
                    f"Row {row_num}: tier_qty ({tier_qty}) != qty_per_unit * pricing_tier_sets ({qty * tier_sets})"
                )

            if link and not (link.startswith("https://") or link.startswith("http://")):
                raise BomValidationError(f"Row {row_num}: invalid link URL {link!r}")

            if status == "priced":
                if not lcsc_part or not lcsc_part.startswith("C"):
                    raise BomValidationError(
                        f"Row {row_num} ({model}): priced item must have an LCSC C-number, got {lcsc_part!r}"
                    )
                if not link:
                    raise BomValidationError(
                        f"Row {row_num} ({model}): priced item must include a direct source link"
                    )
                if uncovered_reason:
                    raise BomValidationError(
                        f"Row {row_num} ({model}): priced item must not set uncovered_reason"
                    )
                applied_ladder_qty = _parse_positive_int(
                    row["applied_ladder_qty"] or "", "applied_ladder_qty", row_num
                )
                if applied_ladder_qty > tier_qty:
                    raise BomValidationError(
                        f"Row {row_num} ({model}): applied_ladder_qty ({applied_ladder_qty}) > tier_qty ({tier_qty})"
                    )
                stock_qty = _parse_positive_int(row["stock_qty"] or "", "stock_qty", row_num)
                unit_price = _parse_positive_decimal(
                    row["unit_price_usd"] or "", "unit_price_usd", row_num
                )
                csv_subtotal = _parse_positive_decimal(
                    row["subtotal_usd"] or "", "subtotal_usd", row_num
                )
                computed_subtotal = (unit_price * qty).quantize(FOUR_DP, rounding=ROUND_HALF_UP)
                if csv_subtotal != computed_subtotal:
                    raise BomValidationError(
                        f"Row {row_num} ({model}): CSV subtotal_usd {csv_subtotal} != computed {computed_subtotal}"
                    )
            else:
                if scope == "alternative":
                    raise BomValidationError(
                        f"Row {row_num} ({model}): alternative row cannot be uncovered"
                    )
                if not uncovered_reason:
                    raise BomValidationError(
                        f"Row {row_num} ({model}): uncovered item must specify uncovered_reason"
                    )
                if (row["unit_price_usd"] or "").strip() or (row["subtotal_usd"] or "").strip():
                    raise BomValidationError(
                        f"Row {row_num} ({model}): uncovered item must leave unit_price_usd and subtotal_usd empty (never $0)"
                    )
                if (row["applied_ladder_qty"] or "").strip():
                    raise BomValidationError(
                        f"Row {row_num} ({model}): uncovered item must leave applied_ladder_qty empty"
                    )
                applied_ladder_qty = None
                stock_qty = _parse_optional_non_negative_int(
                    row["stock_qty"] or "", "stock_qty", row_num
                )
                unit_price = None
                computed_subtotal = None

            items.append(
                BomItem(
                    scope=scope,
                    status=status,
                    replaces_group=replaces_group,
                    group=group,
                    model=model,
                    bom_footprint=bom_footprint,
                    lcsc_part=lcsc_part,
                    qty_per_unit=qty,
                    pricing_tier_sets=tier_sets,
                    tier_qty=tier_qty,
                    applied_ladder_qty=applied_ladder_qty,
                    stock_qty=stock_qty,
                    unit_price_usd=unit_price,
                    subtotal_usd=computed_subtotal,
                    snapshot_date=snapshot_date,
                    link=link,
                    uncovered_reason=uncovered_reason,
                    notes=notes,
                )
            )

    if not items:
        raise BomValidationError("BOM CSV contains no line items")
    return items


def summarize_bom(items: Sequence[BomItem]) -> BomSummary:
    """Aggregate group subtotals, separate alternatives, and track uncovered & low-stock items."""
    if not items:
        raise BomValidationError("Cannot summarize an empty BOM item list")

    base_groups: dict[str, Decimal] = {}
    core_delta_groups: dict[str, Decimal] = {}
    io_delta_groups: dict[str, Decimal] = {}
    alt_groups: dict[str, tuple[str, Decimal]] = {}
    priced_items: list[BomItem] = []
    uncovered_items: list[BomItem] = []
    low_stock_warnings: list[LowStockWarning] = []
    dates: set[str] = set()

    for item in items:
        if item.scope not in VALID_SCOPES:
            raise BomValidationError(f"Unsupported scope: {item.scope!r}")
        if item.status not in VALID_STATUSES:
            raise BomValidationError(f"Unsupported status: {item.status!r}")
        if item.qty_per_unit <= 0:
            raise BomValidationError(f"Invalid qty_per_unit on {item.model!r}")
        dates.add(item.snapshot_date)

        if item.status == "uncovered":
            if item.unit_price_usd is not None or item.subtotal_usd is not None:
                raise BomValidationError(
                    f"Uncovered item {item.model!r} must not carry a numeric price or $0 subtotal"
                )
            if not item.uncovered_reason:
                raise BomValidationError(
                    f"Uncovered item {item.model!r} must specify uncovered_reason"
                )
            uncovered_items.append(item)
            continue

        if item.unit_price_usd is None or not item.unit_price_usd.is_finite() or item.unit_price_usd <= 0:
            raise BomValidationError(f"Invalid unit_price_usd on {item.model!r}")
        if item.stock_qty is None or item.stock_qty <= 0:
            raise BomValidationError(
                f"Priced item {item.model!r} must have positive stock_qty; list out-of-stock parts as uncovered"
            )
        recomputed = (item.unit_price_usd * item.qty_per_unit).quantize(
            FOUR_DP, rounding=ROUND_HALF_UP
        )
        if item.subtotal_usd != recomputed:
            raise BomValidationError(
                f"Subtotal mismatch on {item.model!r}: {item.subtotal_usd} != {recomputed}"
            )

        priced_items.append(item)
        if item.stock_qty < item.tier_qty:
            low_stock_warnings.append(
                LowStockWarning(
                    scope=item.scope,
                    group=item.group,
                    model=item.model,
                    lcsc_part=item.lcsc_part,
                    tier_qty=item.tier_qty,
                    stock_qty=item.stock_qty,
                    shortfall_qty=item.tier_qty - item.stock_qty,
                    unit_price_usd=item.unit_price_usd,
                    subtotal_usd=recomputed,
                    link=item.link,
                )
            )

        if item.scope == "base":
            base_groups[item.group] = base_groups.get(item.group, Decimal("0")) + recomputed
        elif item.scope == "core_delta":
            core_delta_groups[item.group] = (
                core_delta_groups.get(item.group, Decimal("0")) + recomputed
            )
        elif item.scope == "io_delta":
            io_delta_groups[item.group] = (
                io_delta_groups.get(item.group, Decimal("0")) + recomputed
            )
        elif item.scope == "alternative":
            if not item.replaces_group:
                raise BomValidationError(
                    f"Alternative item {item.model!r} must specify replaces_group"
                )
            if item.group in alt_groups:
                prev_replaces, prev_total = alt_groups[item.group]
                if prev_replaces != item.replaces_group:
                    raise BomValidationError(
                        f"Alternative group {item.group!r} has conflicting replaces_group values"
                    )
                alt_groups[item.group] = (prev_replaces, prev_total + recomputed)
            else:
                alt_groups[item.group] = (item.replaces_group, recomputed)

    base_total = sum(base_groups.values(), Decimal("0"))
    core_delta_total = sum(core_delta_groups.values(), Decimal("0"))
    core_total = base_total + core_delta_total
    io_delta_total = sum(io_delta_groups.values(), Decimal("0"))
    io_total = base_total + io_delta_total

    alternatives: list[AlternativeSummary] = []
    for alt_group, (replaces_group, alt_cost) in alt_groups.items():
        if replaces_group not in base_groups:
            raise BomValidationError(
                f"Alternative group {alt_group!r} replaces unknown base group {replaces_group!r}"
            )
        replaced_cost = base_groups[replaces_group]
        delta = alt_cost - replaced_cost
        alternatives.append(
            AlternativeSummary(
                group=alt_group,
                replaces_group=replaces_group,
                alternative_cost_usd=alt_cost,
                replaced_group_cost_usd=replaced_cost,
                delta_usd=delta,
                base_if_substituted_usd=base_total + delta,
                core_if_substituted_usd=core_total + delta,
                io_if_substituted_usd=io_total + delta,
            )
        )

    return BomSummary(
        is_complete_bom=False,
        disclaimer=PARTIAL_BOM_DISCLAIMER,
        snapshot_dates=tuple(sorted(dates)),
        items=tuple(items),
        priced_items=tuple(priced_items),
        uncovered_items=tuple(uncovered_items),
        low_stock_warnings=tuple(low_stock_warnings),
        base_group_subtotals_usd=base_groups,
        core_delta_group_subtotals_usd=core_delta_groups,
        io_delta_group_subtotals_usd=io_delta_groups,
        base_partial_total_usd=base_total,
        core_delta_partial_total_usd=core_delta_total,
        core_partial_total_usd=core_total,
        io_delta_partial_total_usd=io_delta_total,
        io_partial_total_usd=io_total,
        alternatives=tuple(alternatives),
    )


def verify_against_board_boms(
    items: Sequence[BomItem],
    output_dir: Path = DEFAULT_OUTPUT_DIR,
) -> dict[str, dict[str, int]]:
    """Verify snapshot quantities and separate the two real builds from their union.

    Also verifies that 100% of U* ICs across all three boards are accounted for
    (either priced or explicitly listed as uncovered).
    """
    board_model_qty: dict[str, Counter[str]] = {}
    board_model_fp: dict[str, dict[str, set[str]]] = {}
    board_ic_models: dict[str, set[str]] = {}
    stats: dict[str, dict[str, int]] = {}

    for board in ("base", "core", "io"):
        bom_path = Path(output_dir) / board / "bom.csv"
        if not bom_path.is_file():
            raise BomValidationError(f"Missing board BOM CSV: {bom_path}")
        qty_counter: Counter[str] = Counter()
        fp_map: dict[str, set[str]] = {}
        ic_models: set[str] = set()
        union = 0
        by_sku = Counter()
        components = Counter()
        mapped = {"core": set(), "io": set()}
        with bom_path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                ref = (row["ref"] or "").strip()
                flags = [row.get(name) for name in ("fitted", "fit_core", "fit_io")]
                if not all(f in ("0", "1") for f in flags) or (flags[0] == "1") != ("1" in flags[1:]):
                    raise BomValidationError(f"{board}/{ref}: inconsistent assembly flags {flags}")
                if flags[0] == "0":
                    continue
                union += 1
                for sku, fit in zip(("core", "io"), flags[1:]):
                    if fit == "0":
                        continue
                    if board not in ("base", sku) or ref in mapped[sku]:
                        raise BomValidationError(f"{board}/{ref}: invalid or duplicate fit for {sku}")
                    mapped[sku].add(ref)
                    by_sku[sku] += 1
                    if not ref.startswith(("TP", "H")):
                        components[sku] += 1
                model = (row["value"] or "").strip()
                fp = (row["footprint"] or "").strip()
                qty_counter[model] += 1
                fp_map.setdefault(model, set()).add(fp)
                if ref.startswith("U"):
                    ic_models.add(model)
        for sku, connector in (("core", "J8"), ("io", "J7")):
            expected = {connector} if board in ("base", sku) else set()
            if mapped[sku] & {"J7", "J8"} != expected:
                raise BomValidationError(f"{board}: expected {expected} for {sku}, check J7/J8")
        if board == "base" and mapped["core"] ^ mapped["io"] != {"J7", "J8"}:
            raise BomValidationError("Base SKU differences outside J7/J8 need a separate cost model")
        board_model_qty[board] = qty_counter
        board_model_fp[board] = fp_map
        board_ic_models[board] = ic_models
        stats[board] = {
            "union_footprints": union,
            "core_footprints": by_sku["core"],
            "io_footprints": by_sku["io"],
            "core_components_excluding_holes_and_test_points": components["core"],
            "io_components_excluding_holes_and_test_points": components["io"],
            "unique_ic_models": len(ic_models),
            "priced_rows": 0,
            "uncovered_rows": 0,
        }

    tracked_models_by_board: dict[str, set[str]] = {"base": set(), "core": set(), "io": set()}
    for item in items:
        if item.scope == "alternative":
            continue
        board = SCOPE_TO_BOARD[item.scope]
        actual_qty = board_model_qty[board].get(item.model, 0)
        if actual_qty != item.qty_per_unit:
            raise BomValidationError(
                f"BOM mismatch on {board}: snapshot has {item.model} qty={item.qty_per_unit}, "
                f"actual fitted qty={actual_qty}"
            )
        actual_fps = board_model_fp[board].get(item.model, set())
        if item.bom_footprint not in actual_fps:
            raise BomValidationError(
                f"Footprint mismatch on {board} for {item.model}: "
                f"snapshot={item.bom_footprint!r}, actual={sorted(actual_fps)!r}"
            )
        tracked_models_by_board[board].add(item.model)
        if item.status == "priced":
            stats[board]["priced_rows"] += 1
        else:
            stats[board]["uncovered_rows"] += 1

    for board in ("base", "core", "io"):
        missing_ics = sorted(board_ic_models[board] - tracked_models_by_board[board])
        if missing_ics:
            raise BomValidationError(
                f"Board {board} has ICs missing from snapshot (neither priced nor uncovered): {missing_ics}"
            )

    return stats


def _item_to_dict(item: BomItem) -> dict[str, object]:
    return {
        "scope": item.scope,
        "status": item.status,
        "replaces_group": item.replaces_group,
        "group": item.group,
        "model": item.model,
        "bom_footprint": item.bom_footprint,
        "lcsc_part": item.lcsc_part,
        "qty_per_unit": item.qty_per_unit,
        "pricing_tier_sets": item.pricing_tier_sets,
        "tier_qty": item.tier_qty,
        "applied_ladder_qty": item.applied_ladder_qty,
        "stock_qty": item.stock_qty,
        "unit_price_usd": f"{item.unit_price_usd:.4f}" if item.unit_price_usd is not None else None,
        "subtotal_usd": f"{item.subtotal_usd:.4f}" if item.subtotal_usd is not None else None,
        "snapshot_date": item.snapshot_date,
        "link": item.link,
        "uncovered_reason": item.uncovered_reason,
        "notes": item.notes,
    }


def summary_to_dict(summary: BomSummary) -> dict[str, object]:
    """Serialize BomSummary to a JSON-compatible dictionary."""
    return {
        "is_complete_bom": summary.is_complete_bom,
        "disclaimer": summary.disclaimer,
        "snapshot_dates": list(summary.snapshot_dates),
        "counts": {
            "total_tracked_rows": len(summary.items),
            "priced_rows": len(summary.priced_items),
            "uncovered_rows": len(summary.uncovered_items),
            "low_stock_warnings": len(summary.low_stock_warnings),
        },
        "items": [_item_to_dict(item) for item in summary.items],
        "base_groups_usd": {
            group: {"exact": f"{val:.4f}", "rounded_2dp": f"{round_usd(val):.2f}"}
            for group, val in summary.base_group_subtotals_usd.items()
        },
        "core_delta_groups_usd": {
            group: {"exact": f"{val:.4f}", "rounded_2dp": f"{round_usd(val):.2f}"}
            for group, val in summary.core_delta_group_subtotals_usd.items()
        },
        "io_delta_groups_usd": {
            group: {"exact": f"{val:.4f}", "rounded_2dp": f"{round_usd(val):.2f}"}
            for group, val in summary.io_delta_group_subtotals_usd.items()
        },
        "totals_usd": {
            "base_partial": {
                "exact": f"{summary.base_partial_total_usd:.4f}",
                "rounded_2dp": f"{round_usd(summary.base_partial_total_usd):.2f}",
            },
            "core_delta_partial": {
                "exact": f"{summary.core_delta_partial_total_usd:.4f}",
                "rounded_2dp": f"{round_usd(summary.core_delta_partial_total_usd):.2f}",
            },
            "core_partial": {
                "exact": f"{summary.core_partial_total_usd:.4f}",
                "rounded_2dp": f"{round_usd(summary.core_partial_total_usd):.2f}",
            },
            "io_delta_partial": {
                "exact": f"{summary.io_delta_partial_total_usd:.4f}",
                "rounded_2dp": f"{round_usd(summary.io_delta_partial_total_usd):.2f}",
            },
            "io_partial": {
                "exact": f"{summary.io_partial_total_usd:.4f}",
                "rounded_2dp": f"{round_usd(summary.io_partial_total_usd):.2f}",
            },
        },
        "alternatives_excluded_from_base_sum": [
            {
                "group": alt.group,
                "replaces_group": alt.replaces_group,
                "alternative_cost_usd": f"{alt.alternative_cost_usd:.4f}",
                "alternative_cost_rounded_2dp": f"{round_usd(alt.alternative_cost_usd):.2f}",
                "replaced_group_cost_usd": f"{alt.replaced_group_cost_usd:.4f}",
                "delta_usd": f"{alt.delta_usd:+.4f}",
                "base_if_substituted_usd": f"{alt.base_if_substituted_usd:.4f}",
                "core_if_substituted_usd": f"{alt.core_if_substituted_usd:.4f}",
                "io_if_substituted_usd": f"{alt.io_if_substituted_usd:.4f}",
            }
            for alt in summary.alternatives
        ],
        "uncovered_items_not_priced_as_zero": [
            _item_to_dict(item) for item in summary.uncovered_items
        ],
        "low_stock_warnings": [
            {
                "scope": w.scope,
                "group": w.group,
                "model": w.model,
                "lcsc_part": w.lcsc_part,
                "tier_qty": w.tier_qty,
                "stock_qty": w.stock_qty,
                "shortfall_qty": w.shortfall_qty,
                "unit_price_usd": f"{w.unit_price_usd:.4f}",
                "subtotal_usd": f"{w.subtotal_usd:.4f}",
                "link": w.link,
            }
            for w in summary.low_stock_warnings
        ],
    }


def format_report(summary: BomSummary) -> str:
    """Format a human-readable cost table, uncovered list, and stock warnings."""
    date_str = ", ".join(summary.snapshot_dates)
    lines = [
        f"=== G1 实装三板 30套独立阶梯关键器件快照（非完整 BOM，核查日期: {date_str}） ===",
        f"提示: {summary.disclaimer}",
        "",
        "范围 | 分组 | 型号 | 料号 | 单板量 | 30套需求 | 适用阶梯 | 现货 | 单价(USD) | 小计(USD) | 来源直链",
        "---|---|---|---|---|---|---|---|---|---|---",
    ]
    for item in summary.priced_items:
        tag = f"{item.group} [独立备选，不重复累计]" if item.scope == "alternative" else item.group
        stock_flag = f"{item.stock_qty}!" if (item.stock_qty or 0) < item.tier_qty else str(item.stock_qty)
        assert item.unit_price_usd is not None and item.subtotal_usd is not None
        lines.append(
            f"{item.scope} | {tag} | {item.model} | {item.lcsc_part} | {item.qty_per_unit} | "
            f"{item.tier_qty} | {item.applied_ladder_qty}+ | {stock_flag} | "
            f"{item.unit_price_usd:.4f} | {item.subtotal_usd:.4f} | {item.link}"
        )

    lines.extend(["", "各组已覆盖小计（USD，未取整 / 四舍五入两位；不含未覆盖与备选）:"])
    for group, val in summary.base_group_subtotals_usd.items():
        lines.append(f"  - [base] {group}: ${val:.4f} (约 ${round_usd(val):.2f})")
    lines.append(
        f"  => 共用底板已覆盖部分合计（不含未覆盖、子卡增量与备选）: "
        f"${summary.base_partial_total_usd:.4f} (约 ${round_usd(summary.base_partial_total_usd):.2f})"
    )
    for group, val in summary.core_delta_group_subtotals_usd.items():
        lines.append(f"  - [core_delta] {group}: ${val:.4f} (约 ${round_usd(val):.2f})")
    lines.append(
        f"  => Core模块已覆盖部分合计（共用底板 + Core增量，不含未覆盖与备选）: "
        f"${summary.core_partial_total_usd:.4f} (约 ${round_usd(summary.core_partial_total_usd):.2f})"
    )
    for group, val in summary.io_delta_group_subtotals_usd.items():
        lines.append(f"  - [io_delta] {group}: ${val:.4f} (约 ${round_usd(val):.2f})")
    lines.append(
        f"  => IO模块已覆盖部分合计（共用底板 + IO增量，不含未覆盖与备选）: "
        f"${summary.io_partial_total_usd:.4f} (约 ${round_usd(summary.io_partial_total_usd):.2f})"
    )

    if summary.alternatives:
        lines.extend(["", "独立替代方案（严禁直接叠加到上述合计）:"])
        for alt in summary.alternatives:
            lines.append(
                f"  - {alt.group}（替代 {alt.replaces_group}）: "
                f"${alt.alternative_cost_usd:.4f} (约 ${round_usd(alt.alternative_cost_usd):.2f}), "
                f"相对 {alt.replaces_group} (${alt.replaced_group_cost_usd:.4f}) 净增 ${alt.delta_usd:+.4f}"
            )
            lines.append(
                f"    替换后底板已覆盖部分合计: ${alt.base_if_substituted_usd:.4f} "
                f"(约 ${round_usd(alt.base_if_substituted_usd):.2f}); "
                f"替换后Core已覆盖部分合计: ${alt.core_if_substituted_usd:.4f} "
                f"(约 ${round_usd(alt.core_if_substituted_usd):.2f}); "
                f"替换后IO已覆盖部分合计: ${alt.io_if_substituted_usd:.4f} "
                f"(约 ${round_usd(alt.io_if_substituted_usd):.2f})"
            )

    if summary.low_stock_warnings:
        lines.extend(["", "现货不足 30 套预警（已按 LCSC 公开阶梯计价，采购需提前排期/多渠道）:"])
        for w in summary.low_stock_warnings:
            lines.append(
                f"  - [{w.scope}] {w.model} ({w.lcsc_part}): 30套需 {w.tier_qty} 颗, "
                f"LCSC 现货 {w.stock_qty} 颗 (缺口 {w.shortfall_qty} 颗), 单价 ${w.unit_price_usd:.4f}"
            )

    if summary.uncovered_items:
        lines.extend(["", "单列未覆盖器件（未计入上述合计，绝不按 0 美元计）:"])
        for item in summary.uncovered_items:
            part_str = item.lcsc_part or "无精确C编号"
            stock_str = f"stock={item.stock_qty}" if item.stock_qty is not None else "stock=N/A"
            link_str = f" | {item.link}" if item.link else ""
            lines.append(
                f"  - [{item.scope}] {item.group} / {item.model} ({part_str}, {stock_str}, "
                f"单板 {item.qty_per_unit} 颗 / 30套 {item.tier_qty} 颗): {item.uncovered_reason}{link_str}"
            )

    return "\n".join(lines)


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Recompute G1 30-set partial BOM snapshot costs (NOT a complete BOM)."
    )
    parser.add_argument(
        "--csv",
        type=Path,
        default=DEFAULT_CSV_PATH,
        help=f"Path to BOM snapshot CSV (default: {DEFAULT_CSV_PATH})",
    )
    parser.add_argument(
        "--verify-boms",
        action="store_true",
        help="Verify tracked quantities and footprints against hardware/output/{base,core,io}/bom.csv.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=f"Directory containing base/core/io bom.csv (default: {DEFAULT_OUTPUT_DIR})",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        items = load_bom_snapshot(args.csv)
        summary = summarize_bom(items)
        bom_stats = verify_against_board_boms(items, args.output_dir) if args.verify_boms else None
    except (OSError, BomValidationError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.json:
        payload = summary_to_dict(summary)
        if bom_stats is not None:
            payload["board_bom_verification"] = bom_stats
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(format_report(summary))
        if bom_stats is not None:
            print("\n三板 BOM 核对通过（位号含安装孔及测试点，底板 J7 与 J8 二选一）")
            for board, st in bom_stats.items():
                print(
                    f"  - {board} · 位号并集 {st['union_footprints']}，"
                    f"Core 装配 {st['core_footprints']}，IO 装配 {st['io_footprints']}，"
                    f"IC型号 {st['unique_ic_models']} 种 (快照已标价 {st['priced_rows']} 项 / 单列未覆盖 {st['uncovered_rows']} 项)"
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
