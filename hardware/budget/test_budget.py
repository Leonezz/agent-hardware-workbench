#!/usr/bin/env python3
"""Unit tests for G1 partial-BOM cost calculator and arbitrary-branch power tree solver."""

from __future__ import annotations

from decimal import Decimal
from collections import Counter
import io
import json
import math
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

import bom_cost
import power_tree


class TestBomSnapshot(unittest.TestCase):
    def test_default_csv_reconciles_actual_boms_and_avoids_double_counting(self) -> None:
        items = bom_cost.load_bom_snapshot()
        summary = bom_cost.summarize_bom(items)
        bom_stats = bom_cost.verify_against_board_boms(items)

        self.assertFalse(summary.is_complete_bom)
        self.assertEqual(summary.snapshot_dates, ("2026-12-29",))
        self.assertEqual(len(items), 72)
        self.assertEqual(len(summary.priced_items), 57)
        self.assertEqual(len(summary.uncovered_items), 15)

        # Do not bill both alternative sockets, holes or test points in a single build.
        self.assertEqual(bom_stats["base"]["union_footprints"], 846)
        for sku, upper_count, part_count in (("core", 208, 182), ("io", 244, 232)):
            self.assertEqual(bom_stats["base"][f"{sku}_footprints"], 845)
            self.assertEqual(bom_stats[sku][f"{sku}_footprints"], upper_count)
            key = f"{sku}_components_excluding_holes_and_test_points"
            self.assertEqual(bom_stats["base"][key], 812)
            self.assertEqual(bom_stats[sku][key], part_count)
        self.assertEqual(bom_stats["base"]["unique_ic_models"], 36)
        self.assertEqual(bom_stats["core"]["unique_ic_models"], 16)
        self.assertEqual(bom_stats["io"]["unique_ic_models"], 10)

        # Verify key installed quantity / model updates vs outdated doc-12 table
        by_scope_model = {(i.scope, i.model): i for i in items}
        self.assertEqual(by_scope_model[("base", "H2424-R")].qty_per_unit, 5)
        self.assertEqual(by_scope_model[("core_delta", "H2424-R")].qty_per_unit, 1)
        self.assertNotIn(("base", "AP2112K-3.3TRG1"), by_scope_model)
        self.assertEqual(by_scope_model[("base", "TLV62569DBVT")].qty_per_unit, 2)
        self.assertEqual(by_scope_model[("base", "TPS2553DBVR-1")].qty_per_unit, 7)
        self.assertNotIn(("base", "TPS2553DBVR"), by_scope_model)
        self.assertEqual(by_scope_model[("base", "TPS3828-33DBVR")].qty_per_unit, 1)
        self.assertNotIn(("base", "TPS3823-33DBVR"), by_scope_model)
        self.assertEqual(by_scope_model[("base", "PMEG6030ELP")].qty_per_unit, 8)
        self.assertEqual(by_scope_model[("base", "iCE40HX4K-TQ144")].qty_per_unit, 1)
        self.assertEqual(by_scope_model[("base", "INA226AIDGSR")].qty_per_unit, 8)
        self.assertEqual(by_scope_model[("core_delta", "INA226AIDGSR")].qty_per_unit, 1)
        self.assertEqual(by_scope_model[("base", "TMUX1511PWR")].qty_per_unit, 16)
        self.assertEqual(by_scope_model[("io_delta", "TMUX1511PWR")].qty_per_unit, 1)
        self.assertEqual(by_scope_model[("base", "SN74LVC244APWR")].qty_per_unit, 9)
        self.assertEqual(by_scope_model[("io_delta", "SN74LVC244APWR")].qty_per_unit, 1)
        self.assertEqual(by_scope_model[("base", "TPS26600PWPR")].qty_per_unit, 1)
        self.assertEqual(by_scope_model[("base", "W25Q64JVSSIQ")].qty_per_unit, 1)
        self.assertEqual(by_scope_model[("base", "W25Q16JVSSIQ")].qty_per_unit, 1)

        # TPS259470LRPWR is out of stock (stock=0) on LCSC C3662793 -> strictly uncovered, never $0
        tps259470 = by_scope_model[("base", "TPS259470LRPWR")]
        self.assertEqual(tps259470.status, "uncovered")
        self.assertEqual(tps259470.qty_per_unit, 5)
        self.assertEqual(tps259470.stock_qty, 0)
        self.assertIsNone(tps259470.unit_price_usd)
        self.assertIsNone(tps259470.subtotal_usd)

        for uncov in summary.uncovered_items:
            self.assertIsNone(uncov.unit_price_usd)
            self.assertIsNone(uncov.subtotal_usd)
            self.assertTrue(uncov.uncovered_reason)

        # Low-stock warnings must flag FPGA (stock=2 < 30) and alternative LS2406ERQ23 (stock=46 < 240)
        low_stock_keys = {(w.scope, w.model) for w in summary.low_stock_warnings}
        self.assertIn(("base", "iCE40HX4K-TQ144"), low_stock_keys)
        self.assertIn(("alternative", "LS2406ERQ23"), low_stock_keys)
        self.assertEqual(len(summary.low_stock_warnings), 5)

        # Exact unrounded group subtotals (USD)
        self.assertEqual(summary.base_group_subtotals_usd["共用控制与网络"], Decimal("11.3275"))
        self.assertEqual(summary.base_group_subtotals_usd["边电源"], Decimal("8.1994"))
        self.assertEqual(summary.base_group_subtotals_usd["电流采样与电源保护"], Decimal("6.0839"))
        self.assertEqual(summary.base_group_subtotals_usd["辅助电源与监控"], Decimal("11.4997"))
        self.assertEqual(summary.base_group_subtotals_usd["硬件守护与隔离逻辑"], Decimal("35.9904"))
        self.assertEqual(summary.core_delta_group_subtotals_usd["Core增量"], Decimal("14.8975"))
        self.assertEqual(summary.io_delta_group_subtotals_usd["IO卡增量"], Decimal("5.3226"))

        # Totals (must NOT include 8x LS2406ERQ23 alternative or treat uncovered as $0)
        self.assertEqual(summary.base_partial_total_usd, Decimal("73.1009"))
        self.assertEqual(bom_cost.round_usd(summary.base_partial_total_usd), Decimal("73.10"))
        self.assertEqual(summary.core_delta_partial_total_usd, Decimal("14.8975"))
        self.assertEqual(bom_cost.round_usd(summary.core_delta_partial_total_usd), Decimal("14.90"))
        self.assertEqual(summary.core_partial_total_usd, Decimal("87.9984"))
        self.assertEqual(bom_cost.round_usd(summary.core_partial_total_usd), Decimal("88.00"))
        self.assertEqual(summary.io_delta_partial_total_usd, Decimal("5.3226"))
        self.assertEqual(bom_cost.round_usd(summary.io_delta_partial_total_usd), Decimal("5.32"))
        self.assertEqual(summary.io_partial_total_usd, Decimal("78.4235"))
        self.assertEqual(bom_cost.round_usd(summary.io_partial_total_usd), Decimal("78.42"))

        # Separate alternative 8x2.3927 LS2406ERQ23 replacing 边电源 ($8.1994)
        self.assertEqual(len(summary.alternatives), 1)
        alt = summary.alternatives[0]
        self.assertEqual(alt.replaces_group, "边电源")
        self.assertEqual(alt.alternative_cost_usd, Decimal("19.1416"))
        self.assertEqual(bom_cost.round_usd(alt.alternative_cost_usd), Decimal("19.14"))
        self.assertEqual(alt.delta_usd, Decimal("10.9422"))
        self.assertEqual(alt.base_if_substituted_usd, Decimal("84.0431"))
        self.assertEqual(alt.core_if_substituted_usd, Decimal("98.9406"))
        self.assertEqual(alt.io_if_substituted_usd, Decimal("89.3657"))
        self.assertNotEqual(
            alt.base_if_substituted_usd,
            summary.base_partial_total_usd + alt.alternative_cost_usd,
        )

    def test_reconciliation_csv_matches_actual_three_board_boms(self) -> None:
        import csv

        rec_path = Path(__file__).resolve().parent / "bom_reconciliation_g1.csv"
        self.assertTrue(rec_path.is_file())
        with rec_path.open("r", encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))

        totals_by_board = {"base": 0, "core": 0, "io": 0}
        removed_models: set[str] = set()
        for row in rows:
            board = row["board"]
            qty = int(row["actual_fitted_qty"])
            if board in totals_by_board:
                totals_by_board[board] += qty
            if row["reconciliation_status"] == "removed_or_replaced_from_old_snapshot":
                self.assertEqual(qty, 0)
                removed_models.add(row["model"])

        self.assertEqual(totals_by_board, {"base": 846, "core": 208, "io": 244})
        # A footprint substitution or a newly confirmed LCSC code must not
        # disappear behind an unchanged board total.
        for board in totals_by_board:
            path = Path(__file__).resolve().parents[1] / "output" / board / "bom.csv"
            with path.open(encoding="utf-8", newline="") as handle:
                actual = Counter(
                    (r["value"], r["footprint"], r["lcsc"])
                    for r in csv.DictReader(handle) if int(r["fitted"])
                )
            ledger = Counter()
            for r in rows:
                if r["board"] == board and (qty := int(r["actual_fitted_qty"])):
                    ledger[r["model"], r["bom_footprint"], r["bom_lcsc"]] += qty
                    self.assertEqual(int(r["qty_30sets"]), qty * 30)
            self.assertEqual(ledger, actual, board)
        self.assertEqual(
            removed_models,
            {"AP2112K-3.3TRG1", "PMEG4050EP,115", "TPS2553DBVR", "TPS3823-33DBVR"},
        )

    def test_csv_subtotal_mismatch_is_rejected(self) -> None:
        header = (
            "scope,status,replaces_group,group,model,bom_footprint,lcsc_part,qty_per_unit,"
            "pricing_tier_sets,tier_qty,applied_ladder_qty,stock_qty,unit_price_usd,"
            "subtotal_usd,snapshot_date,link,uncovered_reason,notes\n"
        )
        bad_csv = (
            header
            + "base,priced,,测试组,PART1,SOIC-8,C123,2,30,60,30,100,1.0000,9.9999,"
            "2026-12-29,https://www.lcsc.com/product-detail/C123.html,,\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.csv"
            path.write_text(bad_csv, encoding="utf-8")
            with self.assertRaises(bom_cost.BomValidationError):
                bom_cost.load_bom_snapshot(path)

    def test_non_finite_zero_out_of_stock_and_uncovered_zero_are_rejected(self) -> None:
        header = (
            "scope,status,replaces_group,group,model,bom_footprint,lcsc_part,qty_per_unit,"
            "pricing_tier_sets,tier_qty,applied_ladder_qty,stock_qty,unit_price_usd,"
            "subtotal_usd,snapshot_date,link,uncovered_reason,notes\n"
        )
        bad_rows = [
            # NaN unit price
            "base,priced,,测试组,PART1,SOIC-8,C123,1,30,30,30,100,NaN,0.0000,2026-12-29,https://www.lcsc.com/product-detail/C123.html,,\n",
            # Zero price on priced row
            "base,priced,,测试组,PART2,SOIC-8,C124,1,30,30,30,100,0.0000,0.0000,2026-12-29,https://www.lcsc.com/product-detail/C124.html,,\n",
            # Out-of-stock (stock=0) marked as priced
            "base,priced,,测试组,PART3,SOIC-8,C125,1,30,30,30,0,1.0000,1.0000,2026-12-29,https://www.lcsc.com/product-detail/C125.html,,\n",
            # Uncovered row assigned $0 price (must stay empty!)
            "base,uncovered,,测试组,PART4,SOIC-8,C126,1,30,30,,0,0.0000,0.0000,2026-12-29,https://www.lcsc.com/product-detail/C126.html,无货,\n",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for idx, row in enumerate(bad_rows):
                with self.subTest(case=idx):
                    path = Path(tmp) / f"bad_{idx}.csv"
                    path.write_text(header + row, encoding="utf-8")
                    with self.assertRaises(bom_cost.BomValidationError):
                        bom_cost.load_bom_snapshot(path)

    def test_bom_cli_json_output(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = bom_cost.main(["--json", "--verify-boms"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertFalse(payload["is_complete_bom"])
        self.assertEqual(payload["totals_usd"]["base_partial"]["exact"], "73.1009")
        self.assertEqual(payload["totals_usd"]["core_delta_partial"]["exact"], "14.8975")
        self.assertEqual(payload["totals_usd"]["core_partial"]["exact"], "87.9984")
        self.assertEqual(payload["totals_usd"]["io_delta_partial"]["exact"], "5.3226")
        self.assertEqual(payload["totals_usd"]["io_partial"]["exact"], "78.4235")
        self.assertEqual(
            payload["alternatives_excluded_from_base_sum"][0]["alternative_cost_usd"],
            "19.1416",
        )
        self.assertEqual(len(payload["uncovered_items_not_priced_as_zero"]), 15)
        self.assertEqual(payload["board_bom_verification"]["base"]["union_footprints"], 846)

    def test_reject_cross_population_of_connectors(self) -> None:
        snapshot = bom_cost.load_bom_snapshot()
        original = (bom_cost.DEFAULT_OUTPUT_DIR / "base" / "bom.csv").read_text()
        for replacement in ("1,1,1", "1,0,0", "1,0,2", "0,0,1"):
            with self.subTest(flags=replacement), tempfile.TemporaryDirectory() as tmp:
                p = Path(tmp) / "base" / "bom.csv"
                p.parent.mkdir()
                p.write_text(original.replace("Mezzanine,1,0,1,", f"Mezzanine,{replacement},"))
                self.assertNotEqual(original, p.read_text())
                with self.assertRaisesRegex(bom_cost.BomValidationError, "J7"):
                    bom_cost.verify_against_board_boms(snapshot, Path(tmp))


class TestPowerTreeSolver(unittest.TestCase):
    def test_doc12_chain_4x5w(self) -> None:
        res = power_tree.solve_power_tree(power_tree.build_chain_4x5w())
        self.assertTrue(res.converged)
        self.assertEqual(res.node_count, 5)
        self.assertEqual(res.max_hop, 4)

        # Matches doc 12: first hop ~1.13 A, end node ~16.50 V
        self.assertAlmostEqual(res.edges[0].current_a, 1.131968, places=5)
        self.assertAlmostEqual(res.nodes["n4"].voltage_v, 16.497862, places=5)
        self.assertAlmostEqual(res.min_voltage_v or 0.0, 16.497862, places=5)
        self.assertEqual(res.min_voltage_node, "n4")

        # Power conservation: P_root_out = P_loads + P_loss
        self.assertAlmostEqual(
            res.root_output_power_w,
            res.downstream_load_w + res.distribution_loss_w,
            places=9,
        )
        self.assertAlmostEqual(res.root_total_power_w, 28.639361, places=5)

        # Exceeds 1 A per-edge bench target on first hop, within 48 W total root budget
        self.assertFalse(res.edge_limit_ok)
        self.assertTrue(res.total_budget_ok)
        self.assertFalse(res.ok)
        self.assertEqual(len(res.violations), 1)
        self.assertIn("core->n1", res.violations[0])

    def test_doc12_split_2x2x5w(self) -> None:
        res = power_tree.solve_power_tree(power_tree.build_split_2x2x5w())
        self.assertTrue(res.converged)
        self.assertEqual(res.node_count, 5)
        self.assertEqual(res.max_hop, 2)

        # Matches doc 12: first hop ~0.53 A each, end node ~18.42 V
        first_hops = [e for e in res.edges if e.hop == 1]
        self.assertEqual(len(first_hops), 2)
        for edge in first_hops:
            self.assertAlmostEqual(edge.current_a, 0.532137, places=5)
        self.assertAlmostEqual(res.nodes["a2"].voltage_v, 18.423045, places=5)
        self.assertAlmostEqual(res.nodes["b2"].voltage_v, 18.423045, places=5)
        self.assertAlmostEqual(
            res.root_output_power_w,
            res.downstream_load_w + res.distribution_loss_w,
            places=9,
        )
        self.assertTrue(res.edge_limit_ok)
        self.assertTrue(res.total_budget_ok)
        self.assertTrue(res.ok)
        self.assertEqual(res.violations, ())

    def test_arbitrary_branching_16_nodes_max_limits_and_power_balance(self) -> None:
        # 16 nodes total (root + 15), 4 root branches, relay with 3 children, max depth 4, including 0 W relay
        nodes = [
            power_tree.TreeNode("core", None, 6.0),
            # Branch N: relay with 3 children (one goes to hop 4)
            power_tree.TreeNode("n1", "core", 0.0, port="N"),
            power_tree.TreeNode("n2a", "n1", 2.0, port="N"),
            power_tree.TreeNode("n2b", "n1", 2.0, port="E"),
            power_tree.TreeNode("n2c", "n1", 2.0, port="W"),
            power_tree.TreeNode("n3", "n2a", 2.0, port="N"),
            power_tree.TreeNode("n4", "n3", 2.0, port="N"),
            # Branch E: 3 nodes
            power_tree.TreeNode("e1", "core", 2.5, port="E"),
            power_tree.TreeNode("e2", "e1", 2.5, port="E"),
            power_tree.TreeNode("e3", "e2", 2.5, port="S"),
            # Branch S: 3 nodes
            power_tree.TreeNode("s1", "core", 2.0, port="S"),
            power_tree.TreeNode("s2", "s1", 2.0, port="S"),
            power_tree.TreeNode("s3", "s2", 2.0, port="W"),
            # Branch W: 3 nodes
            power_tree.TreeNode("w1", "core", 2.0, port="W"),
            power_tree.TreeNode("w2", "w1", 2.0, port="W"),
            power_tree.TreeNode("w3", "w2", 2.0, port="N"),
        ]
        self.assertEqual(len(nodes), 16)
        res = power_tree.solve_power_tree(nodes)
        self.assertTrue(res.converged)
        self.assertEqual(res.node_count, 16)
        self.assertEqual(res.max_hop, 4)
        self.assertTrue(res.ok)
        self.assertAlmostEqual(
            res.root_output_power_w,
            res.downstream_load_w + res.distribution_loss_w,
            places=9,
        )
        # Verify Kirchhoff current conservation at junction n1 (0 W load)
        edge_by_child = {e.child: e.current_a for e in res.edges}
        self.assertAlmostEqual(
            edge_by_child["n1"],
            edge_by_child["n2a"] + edge_by_child["n2b"] + edge_by_child["n2c"],
            places=9,
        )

    def test_total_root_budget_violation_includes_core_and_losses(self) -> None:
        # Four branches of 11 W each: nominal loads 44 W + Core 6 W = 50 W > 48 W,
        # while each branch stays under 1 A (~0.57 A).
        nodes = [
            power_tree.TreeNode("core", None, 6.0),
            power_tree.TreeNode("n1", "core", 11.0, port="N"),
            power_tree.TreeNode("e1", "core", 11.0, port="E"),
            power_tree.TreeNode("s1", "core", 11.0, port="S"),
            power_tree.TreeNode("w1", "core", 11.0, port="W"),
        ]
        res = power_tree.solve_power_tree(nodes)
        self.assertTrue(res.converged)
        self.assertTrue(res.edge_limit_ok)
        self.assertFalse(res.total_budget_ok)
        self.assertFalse(res.ok)
        self.assertGreater(res.root_total_power_w, 50.0)

    def test_branching_limits_validated(self) -> None:
        # Root with 5 children -> rejected
        five_root_children = [power_tree.TreeNode("core", None, 6.0)] + [
            power_tree.TreeNode(f"c{i}", "core", 1.0) for i in range(5)
        ]
        with self.assertRaisesRegex(power_tree.PowerTreeValidationError, "Branching limit"):
            power_tree.solve_power_tree(five_root_children)

        # Non-root relay with 4 children (1 side is parent, so max 3 children) -> rejected
        four_relay_children = [
            power_tree.TreeNode("core", None, 6.0),
            power_tree.TreeNode("r1", "core", 1.0),
        ] + [power_tree.TreeNode(f"c{i}", "r1", 1.0) for i in range(4)]
        with self.assertRaisesRegex(power_tree.PowerTreeValidationError, "Branching limit"):
            power_tree.solve_power_tree(four_relay_children)

        # Duplicate parent port -> rejected
        dup_port = [
            power_tree.TreeNode("core", None, 6.0),
            power_tree.TreeNode("a", "core", 1.0, port="N"),
            power_tree.TreeNode("b", "core", 1.0, port="N"),
        ]
        with self.assertRaisesRegex(power_tree.PowerTreeValidationError, "Duplicate port"):
            power_tree.solve_power_tree(dup_port)

    def test_max_hops_and_max_nodes_validated(self) -> None:
        # 5 hops -> rejected
        five_hops = [
            power_tree.TreeNode("core", None, 6.0),
            power_tree.TreeNode("h1", "core", 1.0),
            power_tree.TreeNode("h2", "h1", 1.0),
            power_tree.TreeNode("h3", "h2", 1.0),
            power_tree.TreeNode("h4", "h3", 1.0),
            power_tree.TreeNode("h5", "h4", 1.0),
        ]
        with self.assertRaisesRegex(power_tree.PowerTreeValidationError, "Hop limit"):
            power_tree.solve_power_tree(five_hops)

        # 17 nodes (1 root + 4*4) -> rejected
        seventeen = [power_tree.TreeNode("core", None, 6.0)]
        for b in range(4):
            parent = "core"
            for d in range(4):
                nid = f"b{b}_{d}"
                seventeen.append(power_tree.TreeNode(nid, parent, 0.5))
                parent = nid
        self.assertEqual(len(seventeen), 17)
        with self.assertRaisesRegex(power_tree.PowerTreeValidationError, "Node count 17"):
            power_tree.solve_power_tree(seventeen)

    def test_cycles_and_islands_rejected(self) -> None:
        # Pure cycle (no root)
        pure_cycle = [
            power_tree.TreeNode("a", "b", 1.0),
            power_tree.TreeNode("b", "a", 1.0),
        ]
        with self.assertRaisesRegex(power_tree.PowerTreeValidationError, "no root"):
            power_tree.solve_power_tree(pure_cycle)

        # Self-loop
        self_loop = [
            power_tree.TreeNode("core", None, 6.0),
            power_tree.TreeNode("a", "a", 1.0),
        ]
        with self.assertRaisesRegex(power_tree.PowerTreeValidationError, "Cycle"):
            power_tree.solve_power_tree(self_loop)

        # Disconnected cycle island alongside valid root
        cycle_island = [
            power_tree.TreeNode("core", None, 6.0),
            power_tree.TreeNode("ok1", "core", 1.0),
            power_tree.TreeNode("x", "y", 1.0),
            power_tree.TreeNode("y", "x", 1.0),
        ]
        with self.assertRaisesRegex(power_tree.PowerTreeValidationError, "unreachable"):
            power_tree.solve_power_tree(cycle_island)

        # Multiple roots (two disconnected trees / islands)
        two_roots = [
            power_tree.TreeNode("core1", None, 6.0),
            power_tree.TreeNode("core2", None, 6.0),
        ]
        with self.assertRaisesRegex(power_tree.PowerTreeValidationError, "multiple roots"):
            power_tree.solve_power_tree(two_roots)

        # Unknown parent (broken island)
        unknown_parent = [
            power_tree.TreeNode("core", None, 6.0),
            power_tree.TreeNode("orphan", "ghost", 1.0),
        ]
        with self.assertRaisesRegex(power_tree.PowerTreeValidationError, "unknown parent"):
            power_tree.solve_power_tree(unknown_parent)

    def test_non_finite_and_invalid_numeric_inputs_rejected(self) -> None:
        for bad_val in (math.nan, math.inf, -math.inf, -1.0, True):
            with self.subTest(bad_power=bad_val):
                nodes = [
                    power_tree.TreeNode("core", None, 6.0),
                    power_tree.TreeNode("n1", "core", bad_val),  # type: ignore[arg-type]
                ]
                with self.assertRaises(power_tree.PowerTreeValidationError):
                    power_tree.solve_power_tree(nodes)

        for bad_cfg in (
            power_tree.PowerModelConfig(v_root_v=math.nan),
            power_tree.PowerModelConfig(v_drop_fixed_v=math.inf),
            power_tree.PowerModelConfig(r_hop_ohm=-0.1),
            power_tree.PowerModelConfig(max_edge_current_a=0.0),
            power_tree.PowerModelConfig(root_margin_ratio=1.0),
            power_tree.PowerModelConfig(root_source_w=math.inf),
        ):
            with self.subTest(bad_cfg=bad_cfg):
                with self.assertRaises(power_tree.PowerTreeValidationError):
                    power_tree.solve_power_tree(power_tree.build_split_2x2x5w(), bad_cfg)

    def test_voltage_collapse_returns_non_converged_failure(self) -> None:
        # Beyond max transferable power of 1 hop: (20 - 0.68)^2 / (4 * 0.27) ~= 345.6 W
        nodes = [
            power_tree.TreeNode("core", None, 6.0),
            power_tree.TreeNode("heavy", "core", 500.0),
        ]
        res = power_tree.solve_power_tree(nodes)
        self.assertFalse(res.converged)
        self.assertFalse(res.ok)
        self.assertTrue(any("collapsed" in v for v in res.violations))

    def test_cli_examples_and_json_input(self) -> None:
        # Strict mode on 4x5W chain exits 2 (1A violation)
        out = io.StringIO()
        with redirect_stdout(out):
            rc = power_tree.main(["--example", "chain_4x5w", "--strict", "--json"])
        self.assertEqual(rc, 2)
        data = json.loads(out.getvalue())
        self.assertFalse(data["ok"])
        self.assertAlmostEqual(data["max_edge_current_a"], 1.131968, places=5)

        # Strict mode on 2x2x5W exits 0
        out2 = io.StringIO()
        with redirect_stdout(out2):
            rc2 = power_tree.main(["--example", "split_2x2x5w", "--strict", "--json"])
        self.assertEqual(rc2, 0)
        data2 = json.loads(out2.getvalue())
        self.assertTrue(data2["ok"])

        # JSON input file with invalid topology exits 1
        with tempfile.TemporaryDirectory() as tmp:
            bad_json = Path(tmp) / "cycle.json"
            bad_json.write_text(
                json.dumps({"nodes": [{"id": "a", "parent": "b", "power_w": 1.0}, {"id": "b", "parent": "a", "power_w": 1.0}]}),
                encoding="utf-8",
            )
            err = io.StringIO()
            with redirect_stderr(err):
                rc3 = power_tree.main(["--input", str(bad_json)])
            self.assertEqual(rc3, 1)
            self.assertIn("ERROR:", err.getvalue())


class TestG1PowerTree(unittest.TestCase):
    def test_one_child_closed_form_and_rail_accounting(self) -> None:
        for voltage in (20.0, 18.25):
            with self.subTest(voltage=voltage):
                result = power_tree.solve_power_tree(
                    power_tree.build_single(), power_tree.PowerModelConfig.g1(v_root_v=voltage)
                )
                self.assertTrue(result.ok)
                # Solve R*I^2 - (Vroot - Vf)*I + Pmain = 0 independently.
                leaf_main = 5.0 / 0.8
                v = voltage - 1.05
                current = 2 * leaf_main / (v + math.sqrt(v*v - 4*0.50*leaf_main))
                self.assertAlmostEqual(result.max_edge_current_a, current, places=10)
                self.assertAlmostEqual(result.nodes["east"].voltage_v, leaf_main / current)
                self.assertAlmostEqual(result.nodes["east"].main_input_w, leaf_main)
                self.assertEqual(result.nodes["east"].aux_reserved_w, 0.0)
                self.assertEqual(result.edges[0].aux_current_a, 0.4)
                self.assertAlmostEqual(result.edges[0].aux_rx_v, 4.364)
                self.assertAlmostEqual(result.nodes["core"].sys5_total_w, 6 + 5.016*0.4)
                self.assertAlmostEqual(result.core_power_w, (6 + 5.016*0.4) / 0.8)
                self.assertAlmostEqual(result.root_total_power_w, result.core_power_w + voltage * current)
                self.assertAlmostEqual(result.root_total_current_a, result.core_power_w / voltage + current)
                self.assertEqual(result.root_budget_w, 36.0)

    def test_reserve_survives_zero_main_and_is_regenerated(self) -> None:
        result = power_tree.solve_power_tree(
            power_tree.build_chain_4x5w(module_power_w=0), power_tree.PowerModelConfig.g1()
        )
        self.assertEqual(result.edges[-1].current_a, 0.0)
        self.assertGreater(result.edges[-2].current_a, 0.0)
        self.assertAlmostEqual(result.nodes["n3"].main_input_w, 5.016 * 0.4 / 0.8)
        self.assertEqual(result.nodes["n4"].main_input_w, 0.0)
        self.assertAlmostEqual(sum(n.aux_reserved_w for n in result.nodes.values()), 4*5.016*0.4)
        for edge in result.edges:
            self.assertAlmostEqual(edge.aux_rx_v, 4.364)

    def test_two_by_two_has_only_three_powered_seams(self) -> None:
        result = power_tree.solve_power_tree(
            power_tree.build_grid_2x2(), power_tree.PowerModelConfig.g1()
        )
        self.assertEqual(len(result.edges), 3)
        self.assertEqual(result.nodes["south"].branch_count, 0)
        self.assertTrue(result.total_budget_ok)
        self.assertAlmostEqual(result.root_total_power_w, 35.846312, places=5)
        self.assertEqual([f.code for f in result.failures], ["main_edge_current"])
        failure = result.failures[0]
        self.assertEqual((failure.parent, failure.node, failure.limit, failure.unit), ("core", "east", 0.70, "A"))
        self.assertAlmostEqual(failure.actual, 0.833779, places=5)
        low = power_tree.solve_power_tree(
            power_tree.build_grid_2x2(), power_tree.PowerModelConfig.g1(v_root_v=18.25)
        )
        self.assertEqual({f.code for f in low.failures}, {"main_edge_current", "main_voltage", "root_power"})
        self.assertAlmostEqual(low.root_total_power_w, 36.135206, places=5)
        self.assertAlmostEqual(low.min_voltage_v, 15.484734, places=5)
        self.assertEqual(low.min_voltage_node, "corner")

    def test_chain_split_and_star_do_not_share_a_single_limit(self) -> None:
        cfg = power_tree.PowerModelConfig.g1()
        chain = power_tree.solve_power_tree(power_tree.build_chain_4x5w(), cfg)
        self.assertAlmostEqual(chain.max_edge_current_a, 2.118029, places=5)
        self.assertAlmostEqual(chain.min_voltage_v, 13.148030, places=5)
        self.assertAlmostEqual(chain.root_total_power_w, 52.368573, places=5)
        self.assertEqual(
            {f.code for f in chain.failures},
            {"main_edge_current", "root_current", "root_power", "main_voltage"},
        )
        # High transit current does not flow through the 1.5 A local fuse.
        self.assertGreater(chain.edges[0].current_a, 1.5)
        self.assertLess(chain.nodes["n1"].load_current_a, 1.5)
        split = power_tree.solve_power_tree(power_tree.build_split_2x2x5w(), cfg)
        self.assertEqual({f.code for f in split.failures}, {"main_edge_current", "root_power"})
        self.assertAlmostEqual(split.root_total_power_w, 45.867164, places=5)
        star = power_tree.solve_power_tree(power_tree.build_star(), cfg)
        self.assertTrue(star.edge_limit_ok)
        self.assertAlmostEqual(star.nodes["core"].sys5_current_a, 6 / 5.016 + 4*0.4)
        self.assertEqual({f.code for f in star.failures}, {"sys5_current", "root_power"})

    def test_relay_current_balance_and_low_line(self) -> None:
        for voltage, expected_ok in ((20.0, True), (18.25, False)):
            result = power_tree.solve_power_tree(
                power_tree.build_branch(), power_tree.PowerModelConfig.g1(v_root_v=voltage)
            )
            self.assertEqual(result.ok, expected_ok)
            relay = result.nodes["east"]
            self.assertAlmostEqual(relay.main_input_w, (2 + 2*5.016*0.4) / 0.8)
            currents = {edge.child: edge.current_a for edge in result.edges}
            self.assertAlmostEqual(currents["east"], relay.load_current_a + currents["north"] + currents["south"])
            if not expected_ok:
                self.assertEqual({f.code for f in result.failures}, {"main_edge_current", "main_voltage"})

    def test_all_examples_conserve_power_on_both_rails(self) -> None:
        for name, build in power_tree.EXAMPLES.items():
            with self.subTest(name=name):
                result = power_tree.solve_power_tree(build(), power_tree.PowerModelConfig.g1())
                self.assertTrue(result.converged)
                self.assertAlmostEqual(
                    result.root_output_power_w, result.downstream_load_w + result.distribution_loss_w
                )
                data = power_tree.result_to_dict(result)
                self.assertAlmostEqual(
                    data["local_sys5_load_w"] + data["aux_reserved_w"] + data["buck_loss_w"]
                    + data["distribution_loss_w"], data["root_total_power_w"], places=5,
                )
                self.assertAlmostEqual(data["aux_reserved_w"], 5.016 * 0.4 * (result.node_count - 1))

    def test_independent_local_fuse_sys5_aux_and_source_limits(self) -> None:
        cfg = power_tree.PowerModelConfig.g1()
        for watts, expected in (
            (5.016 * 2.4, set()), (12.1, {"sys5_current"}), (24.01, {"sys5_current", "local_fuse_current"})
        ):
            result = power_tree.solve_power_tree([power_tree.TreeNode("core", None, watts)], cfg)
            self.assertEqual({f.code for f in result.failures}, expected)
        aux = power_tree.solve_power_tree(
            power_tree.build_single(),
            power_tree.PowerModelConfig.g1(rails=power_tree.G1Rails(aux_r_ohm=1.5)),
        )
        self.assertEqual([f.code for f in aux.failures], ["aux_voltage"])
        self.assertFalse(aux.ok)
        self.assertAlmostEqual(aux.edges[0].aux_rx_v, 3.926)
        source = power_tree.solve_power_tree(
            power_tree.build_single(), power_tree.PowerModelConfig.g1(root_source_w=15)
        )
        self.assertEqual(source.root_budget_w, 12.0)
        self.assertEqual([f.code for f in source.failures], ["root_power"])
        low = power_tree.solve_power_tree(
            power_tree.build_star(), power_tree.PowerModelConfig.g1(v_root_v=18.25, root_budget_w=48)
        )
        self.assertLess(low.root_total_power_w, 48)
        self.assertFalse(low.total_budget_ok)
        self.assertIn("root_current", {f.code for f in low.failures})

    def test_grid_conflicts_and_partial_directions(self) -> None:
        node = power_tree.TreeNode
        for port, reverse in (("E", "W"), ("N", "S"), ("W", "E"), ("S", "N")):
            with self.assertRaisesRegex(power_tree.PowerTreeValidationError, "faces its parent"):
                power_tree.solve_power_tree([
                    node("root", None, 2), node("a", "root", 1, port), node("b", "a", 1, reverse)
                ])
        with self.assertRaisesRegex(power_tree.PowerTreeValidationError, "Grid collision"):
            power_tree.solve_power_tree([
                *power_tree.build_grid_2x2(), node("overlap", "south", 1, "E"),
            ])
        # Unknown root->a must backtrack if the first choice conflicts with b.
        partial = [node("root", None, 2), node("a", "root", 1), node("b", "root", 1, "N")]
        self.assertTrue(power_tree.solve_power_tree(partial).ok)
        self.assertIsNone(power_tree.solve_power_tree(partial).nodes["a"].port)
        # Force a to the south, then try to reuse its north port for a child.
        with self.assertRaisesRegex(power_tree.PowerTreeValidationError, "collision-free"):
            power_tree.solve_power_tree([
                *partial, node("c", "root", 1, "E"), node("d", "root", 1, "W"), node("e", "a", 1, "N"),
            ])

    def test_cli_json_g1_examples_low_line_and_failures(self) -> None:
        for options, rc in (
            (["--example", "single"], 0),
            (["--example", "all", "--v-root", "18.25"], 2),
        ):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(power_tree.main(["--g1", "--strict", "--json", *options]), rc)
            data = json.loads(out.getvalue())
            single = data if rc == 0 else data["single"]
            self.assertEqual(single["preset"], "g1")
            self.assertIn("local_sys5", single["power_w_basis"])
            self.assertEqual(single["failures"], [])
            if rc:
                self.assertEqual(set(data), set(power_tree.EXAMPLES))
                self.assertEqual(single["v_root_v"], 18.25)
                self.assertEqual(data["grid_2x2"]["failures"][-1]["code"], "main_voltage")
                self.assertAlmostEqual(data["chain_4x5w"]["root_total_power_w"], 54.920197, places=5)

    def test_json_preset_and_overrides_validation(self) -> None:
        payload = {"preset": "g1", "nodes": [{"id": "core", "power_w": 6}]}
        nodes, cfg = power_tree.parse_topology_payload({
            **payload, "config": {"v_root_v": 18.25, "rails": {"buck_efficiency": 0.9}},
        })
        result = power_tree.solve_power_tree(nodes, cfg)
        self.assertEqual(cfg.rails.aux_per_child_a, 0.4)
        self.assertAlmostEqual(result.root_total_power_w, 6 / 0.9)
        self.assertEqual(result.v_root_v, 18.25)
        for invalid in ({"buck_efficiency": 0}, {"buck_efficiency": 1.1}, {"sys5_v": math.nan},
                        {"aux_per_child_a": -1}, {"unknown": 1}, None):
            with self.subTest(invalid=invalid), self.assertRaises(power_tree.PowerTreeValidationError):
                power_tree.solve_power_tree(*power_tree.parse_topology_payload({
                    **payload, "config": {"rails": invalid},
                }))

    def test_json_invalid_grid_and_numeric_collapse(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "topology.json"
            for port, watts, rc, code in (("W", 2, 1, "parent_port_conflict"), ("E", 500, 2, "voltage_collapse")):
                path.write_text(json.dumps({"nodes": [
                    {"id": "core", "power_w": 6},
                    {"id": "a", "parent": "core", "port": "E", "power_w": 2},
                    {"id": "b", "parent": "a", "port": port, "power_w": watts},
                ]}), encoding="utf-8")
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(power_tree.main(["--g1", "--input", str(path), "--json", "--strict"]), rc)
                data = json.loads(out.getvalue())
                self.assertFalse(data["ok"])
                self.assertEqual(data["failures"][0]["code"], code)
                json.dumps(data, allow_nan=False)
                if rc == 2:
                    self.assertIsNone(data["root_total_power_w"])


if __name__ == "__main__":
    unittest.main()
