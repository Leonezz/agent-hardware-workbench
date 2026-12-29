"""Regression tests for the offline grid planner. Run python3 -m unittest discover -s hardware/budget."""

from __future__ import annotations

from contextlib import redirect_stdout
import io
from itertools import combinations, permutations
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import plan_grid as planner, power_tree as pt
else:
    import plan_grid as planner
    import power_tree as pt


def layout(points, root="0"):
    return {"root": root, "nodes": [
        {"id": str(i), "x": x, "y": y, "power_w": 0} for i, (x, y) in enumerate(points)
    ]}


class TestGridPlanner(unittest.TestCase):
    def verify_replay(self, report):
        """Reconstruct solver input using only the public report and the G1 preset."""
        self.assertFalse(report["power_authorized"])
        self.assertFalse(report["hot_reparent_allowed"])
        root = report["root"]
        selected = report["plan"] or report["diagnostic"]
        cells = {n["id"]: (n["x"], n["y"]) for n in report["nodes"]}
        loads = {n["id"]: n["power_w"] for n in report["nodes"]}
        tree = [pt.TreeNode(root, None, loads[root])]
        seen = {root}
        seams = set()
        for e in selected["tree_edges"]:
            a, b = e["parent"], e["child"]
            self.assertIn(a, seen)
            self.assertNotIn(b, seen)
            seen.add(b)
            x, y = cells[a]
            dx, dy = pt.DIRECTIONS[e["parent_port"]]
            self.assertEqual(cells[b], (x + dx, y + dy))
            self.assertEqual(pt.OPPOSITE[e["parent_port"]], e["child_port"])
            tree.append(pt.TreeNode(b, a, loads[b], e["parent_port"]))
            seams.add(frozenset((a, b)))
        self.assertEqual(seen, set(cells))
        for e in selected["standby_edges"]:
            self.assertEqual((e["aux"], e["main"]), ("off", "off"))
            self.assertEqual(pt.OPPOSITE[e["a_port"]], e["b_port"])
            pair = frozenset((e["a"], e["b"]))
            self.assertNotIn(pair, seams)
            seams.add(pair)
        self.assertEqual(seams, {frozenset((a, b)) for a, b in combinations(cells, 2)
                                 if math.dist(cells[a], cells[b]) == 1})
        self.assertEqual([r["v_root_v"] for r in selected["checks"]], [20.0, 18.25])
        for check in selected["checks"]:
            cfg = pt.PowerModelConfig.g1(v_root_v=check["v_root_v"])
            r = pt.solve_power_tree(tree, cfg)
            self.assertEqual(check["ok"], r.ok)
            self.assertEqual(check["converged"], r.converged)
            self.assertEqual([f["code"] for f in check["failures"]], [f.code for f in r.failures])
            if not r.converged:
                self.assertNotIn("root_total_power_w", check)
                continue
            self.assertAlmostEqual(check["root_total_power_w"], r.root_total_power_w, places=6)
            self.assertAlmostEqual(check["root_power_margin_w"], 36 - r.root_total_power_w, places=6)
            self.assertAlmostEqual(check["root_current_margin_a"], 2.41 - r.root_total_current_a, places=6)
            self.assertAlmostEqual(check["min_voltage_v"], r.min_voltage_v, places=6)
            by_child = {e.child: e for e in r.edges}
            self.assertEqual(len(check["main_edges"]), len(tree) - 1)
            for edge in check["main_edges"]:
                e = by_child[edge["child"]]
                self.assertAlmostEqual(edge["current_a"], e.current_a, places=6)
                self.assertAlmostEqual(edge["current_margin_a"], 0.7 - e.current_a, places=6)
                self.assertAlmostEqual(edge["child_voltage_margin_v"], r.nodes[e.child].voltage_v - 16, places=6)
            for local in check["local"]:
                node = r.nodes[local["id"]]
                self.assertAlmostEqual(local["sys5_margin_a"], 2.4 - node.sys5_current_a, places=6)
                self.assertAlmostEqual(local["local_fuse_margin_a"], 1.5 - node.load_current_a, places=6)

    def test_single_child_and_root_alone(self):
        report = planner.plan_grid(planner.example("single"), max_trees=1)
        self.assertTrue(report["ok"])
        self.assertTrue(report["search"]["complete"])
        self.verify_replay(report)
        edge, = report["plan"]["tree_edges"]
        self.assertEqual((edge["parent_port"], edge["child_port"]), ("E", "W"))
        self.assertEqual((edge["aux_reserved_a"], edge["aux_rx_v"], edge["aux_rx_margin_v"]),
                         (0.4, 4.364, 0.364))
        single = planner.plan_grid(layout([(-2, 5)]))
        self.assertTrue(single["ok"])
        self.assertEqual(single["plan"]["cold_start_review"]["edge_order_by_child"], [])
        self.verify_replay(single)

    def test_three_5w_children_fail_all_four_trees(self):
        with patch.object(pt, "solve_power_tree", wraps=pt.solve_power_tree) as solver:
            report = planner.plan_grid(planner.example("grid_2x2"), max_trees=4)
        self.assertEqual([c.args[1] for c in solver.call_args_list], [
            pt.PowerModelConfig.g1(v_root_v=v) for _ in range(4) for v in (20, 18.25)
        ])
        self.assertEqual(report["status"], "no_passing_tree")
        self.assertEqual(report["search"], {"max_trees": 4, "tested": 4, "passed": 0, "complete": True})
        self.assertIsNone(report["plan"])
        self.assertNotIn("cold_start_review", report["diagnostic"])
        nominal, low = report["diagnostic"]["checks"]
        self.assertEqual(nominal["max_edge_current_a"], 0.833779)
        self.assertEqual(low["min_voltage_v"], 15.484734)
        self.assertEqual(low["root_total_power_w"], 36.135206)
        self.assertEqual({f["code"] for f in low["failures"]},
                         {"main_edge_current", "root_power", "main_voltage"})
        self.verify_replay(report)

    def test_nominal_only_tree_is_rejected_and_parent_changes_at_design_time(self):
        payload = planner.example("asymmetric")
        first = planner.plan_grid(payload, max_trees=1)
        self.assertEqual(first["status"], "search_exhausted")
        self.assertFalse(first["search"]["complete"])
        self.assertIsNone(first["plan"])
        nominal, low = first["diagnostic"]["checks"]
        self.assertTrue(nominal["ok"])
        self.assertFalse(low["ok"])
        self.assertEqual(low["min_voltage_v"], 15.851789)
        self.assertEqual(first["diagnostic"]["tree_edges"][-1]["parent"], "east")
        partial = planner.plan_grid(payload, max_trees=2)
        self.assertTrue(partial["ok"])
        self.assertFalse(partial["search"]["complete"])
        report = planner.plan_grid(payload)
        self.assertEqual(report["search"]["passed"], 1)
        self.assertTrue(report["search"]["complete"])
        plan = report["plan"]
        self.assertEqual(plan["cold_start_review"]["edge_order_by_child"], ["east", "south", "corner"])
        last = plan["tree_edges"][-1]
        self.assertEqual((last["parent"], last["parent_port"], last["child_port"]), ("south", "E", "W"))
        self.assertEqual(plan["standby_edges"], [{"a": "east", "a_port": "S", "b": "corner",
                                                  "b_port": "N", "aux": "off", "main": "off"}])
        self.assertEqual(plan["checks"][1]["min_voltage_v"], 16.019317)
        self.verify_replay(report)

    def test_rank_passing_trees_and_resolve_ties_independently_of_input_order(self):
        payload = planner.example("asymmetric")
        payload["nodes"][1]["power_w"] = 0.5
        baseline = planner.plan_grid(payload)
        self.assertEqual(baseline["search"]["passed"], 2)
        for rows in permutations(payload["nodes"]):
            report = planner.plan_grid({"root": "core", "nodes": list(rows)})
            self.assertEqual(json.dumps(report), json.dumps(baseline))
        payload["nodes"][2]["power_w"] = 0.25
        first = planner.plan_grid(payload, max_trees=1)
        best = planner.plan_grid(payload)
        self.assertTrue(first["ok"])
        self.assertEqual(best["search"]["passed"], 2)
        self.assertEqual(first["plan"]["tree_edges"][-1]["parent"], "east")
        self.assertEqual(best["plan"]["tree_edges"][-1]["parent"], "south")
        self.assertGreater(best["plan"]["checks"][1]["min_voltage_v"],
                           first["plan"]["checks"][1]["min_voltage_v"])

    def test_enumeration_matches_independent_edge_subsets_of_three_by_three(self):
        points = [(x, y) for y in range(3) for x in range(3)]
        seams = [(i, j) for i, j in combinations(range(9), 2) if math.dist(points[i], points[j]) == 1]
        for root in (0, 4):
            expected = set()
            for subset in combinations(seams, 8):
                distance = {root: 0}
                for d in range(1, 5):
                    for a, b in subset:
                        if distance.get(a) == d - 1:
                            distance.setdefault(b, d)
                        if distance.get(b) == d - 1:
                            distance.setdefault(a, d)
                if len(distance) == 9:
                    expected.add(frozenset(subset))
            grid = planner.parse_grid(layout(points, str(root)))
            actual = [frozenset(tuple(sorted((int(n.node_id), int(n.parent)))) for n in tree[1:])
                      for tree in planner.trees(grid)]
            self.assertEqual(len(actual), len(expected))
            self.assertEqual(set(actual), expected)

    def test_node_and_hop_boundaries_include_the_root(self):
        cross = [(0, 0)] + [(i*dx, i*dy) for dx, dy in pt.DIRECTIONS.values() for i in range(1, 5)]
        accepted = planner.plan_grid(layout(cross[:-1]))
        self.assertEqual(accepted["diagnostic"]["max_hop"], 4)
        self.assertEqual(accepted["search"]["tested"], 1)
        self.verify_replay(accepted)
        with self.assertRaisesRegex(ValueError, "16"):
            planner.plan_grid(layout(cross))
        with self.assertRaisesRegex(ValueError, "4 hops"):
            planner.plan_grid(layout([(i, 0) for i in range(6)]))
        with self.assertRaisesRegex(ValueError, "Disconnected"):
            planner.plan_grid(layout([(0, 0), (1, 1)]))

    def test_reject_ambiguous_invalid_or_overridden_layouts(self):
        good = planner.example("single")
        bad = [None, [], {}, {**good, "root": ["core"]}, {**good, "root": "missing"},
               {**good, "nodes": []}, {**good, "nodes": [None]}, {**good, "config": {"v_root_v": 20}},
               {**good, "preset": "legacy"}, layout([(0, 0), (0, 0)])]
        for field, values in {"id": ["core", "", " ", " east", 0, None], "x": [True, 1.0, "1"],
                              "y": [0.5, None], "power_w": [True, -1, "5", None, math.nan, math.inf, 10**400],
                              "parent": ["east"], "root": [True]}.items():
            for value in values:
                payload = planner.example("single")
                payload["nodes"][1][field] = value
                bad.append(payload)
        for payload in bad:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                planner.plan_grid(payload)
        for budget in (0, -1, True, 1.5):
            with self.assertRaises(ValueError):
                planner.plan_grid(good, budget)

    def test_collapse_has_no_fictitious_main_readings(self):
        payload = planner.example("single")
        payload["nodes"][1]["power_w"] = 500
        result = planner.plan_grid(payload)
        self.assertEqual(result["status"], "no_passing_tree")
        for check in result["diagnostic"]["checks"]:
            self.assertEqual(check["failures"][0]["code"], "voltage_collapse")
            self.assertNotIn("main_edges", check)
        json.dumps(result, allow_nan=False)
        self.verify_replay(result)

    def test_cli_file_stdin_examples_and_bad_json(self):
        good = json.dumps(planner.example("single"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "grid.json"
            path.write_text(good, encoding="utf-8")
            for args, stdin, code, status in (
                (["--input", str(path)], "", 0, "feasible"),
                (["--input", "-"], good, 0, "feasible"),
                (["--input", "-"], good.replace('"root":', '"root":"east","root":'), 1, "invalid_input"),
                (["--input", "-"], "{", 1, "invalid_input"),
                (["--example", "grid_2x2"], "", 2, "no_passing_tree"),
                (["--example", "asymmetric", "--max-trees", "1"], "", 3, "search_exhausted"),
            ):
                out = io.StringIO()
                with self.subTest(args=args), patch("sys.stdin", io.StringIO(stdin)), redirect_stdout(out):
                    self.assertEqual(planner.main(args), code)
                    data = json.loads(out.getvalue())
                    self.assertEqual(data["status"], status)
                    self.assertFalse(data["power_authorized"])
                    self.assertFalse(data["hot_reparent_allowed"])


if __name__ == "__main__":
    unittest.main()
