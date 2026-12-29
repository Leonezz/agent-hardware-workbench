#!/usr/bin/env python3
"""Offline G1 power-tree selection for a fixed-orientation square grid.

    python3 hardware/budget/plan_grid.py --example asymmetric
    python3 hardware/budget/plan_grid.py --input layout.json
    python3 hardware/budget/plan_grid.py --input - < layout.json

Example input
    {"root":"core","nodes":[{"id":"core","x":0,"y":0,"power_w":6},
                            {"id":"east","x":1,"y":0,"power_w":5}]}
One cell per module, +x east, +y south. Watts are local SYS5 output demand
including root AON and local conversion losses below SYS5, excluding non-root
AON and all outgoing AUX. The solver reserves AUX at each transmitting board.

Exit 0 means a tree passed both steady-state screens, 1 means invalid layout
or input, 2 means no tree passed after exhaustive search, and 3 means the
search ended early without a pass. No result authorizes power, hot attachment
or reparenting.
"""

from __future__ import annotations

import argparse
from collections import deque
from dataclasses import asdict, dataclass
from itertools import product
import json
import math
from pathlib import Path
import sys
from typing import Any, Iterator

if __package__:
    from . import power_tree as pt
else:
    import power_tree as pt

CONFIGS = tuple(pt.PowerModelConfig.g1(v_root_v=v) for v in (20.0, 18.25))
G1 = CONFIGS[0]
MAX_TREES = 10000
EXAMPLES = {
    "single": [("core", 0, 0, 6), ("east", 1, 0, 5)],
    "grid_2x2": [("core", 0, 0, 6), ("east", 1, 0, 5), ("south", 0, 1, 5), ("corner", 1, 1, 5)],
    "asymmetric": [("core", 0, 0, 6), ("east", 1, 0, 5), ("south", 0, 1, 0.5), ("corner", 1, 1, 0.5)],
}


def example(name: str) -> dict[str, Any]:
    return {"root": "core", "nodes": [
        {"id": nid, "x": x, "y": y, "power_w": w} for nid, x, y, w in EXAMPLES[name]
    ]}


@dataclass(frozen=True)
class Grid:
    root: str
    positions: dict[str, tuple[int, int]]
    loads: dict[str, float]
    ports: dict[str, dict[str, str]]  # node -> neighbor -> local port
    distance: dict[str, int]  # in N/E/S/W breadth-first order


def parse_grid(payload: Any) -> Grid:
    if not isinstance(payload, dict) or set(payload) != {"root", "nodes"}:
        raise ValueError("Expected exactly 'root' and 'nodes'. The G1 preset is fixed.")
    root, rows = payload["root"], payload["nodes"]
    if not isinstance(root, str) or not root.strip():
        raise ValueError("Specify a single root id")
    if not isinstance(rows, list) or not 1 <= len(rows) <= G1.max_nodes:
        raise ValueError(f"Expected 1..{G1.max_nodes} nodes including the root")
    positions, loads, occupied = {}, {}, {}
    for i, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != {"id", "x", "y", "power_w"}:
            raise ValueError(f"nodes[{i}] requires exactly id, x, y, power_w")
        nid, x, y, w = row["id"], row["x"], row["y"], row["power_w"]
        if not isinstance(nid, str) or not nid.strip() or not nid.isprintable() or nid != nid.strip():
            raise ValueError(f"Invalid id at nodes[{i}]")
        if nid in positions:
            raise ValueError(f"Duplicate id {nid!r}")
        if type(x) is not int or type(y) is not int:
            raise ValueError(f"Expected integer x and y at {nid!r}")
        if (x, y) in occupied:
            raise ValueError(f"Grid collision between {nid!r} and {occupied[x, y]!r}")
        if type(w) not in (int, float) or w < 0 or w > sys.float_info.max or not math.isfinite(w):
            raise ValueError(f"Expected finite non-negative SYS5 power_w at {nid!r}")
        positions[nid], loads[nid], occupied[x, y] = (x, y), float(w), nid
    if root not in positions:
        raise ValueError(f"Unknown root {root!r}")
    ports = {
        nid: {occupied[x + dx, y + dy]: port for port, (dx, dy) in pt.DIRECTIONS.items()
              if (x + dx, y + dy) in occupied}
        for nid, (x, y) in positions.items()
    }
    distance = {root: 0}
    queue = deque([root])
    while queue:
        parent = queue.popleft()
        for child in ports[parent]:
            if child not in distance:
                distance[child] = distance[parent] + 1
                queue.append(child)
    if distance.keys() != positions.keys():
        raise ValueError(f"Disconnected from {root!r}: {sorted(positions.keys() - distance.keys())}")
    far = [nid for nid, d in distance.items() if d > G1.max_hops]
    if far:
        raise ValueError(f"Beyond {G1.max_hops} hops from {root!r}: {far}")
    return Grid(root, positions, loads, ports, distance)


def trees(grid: Grid) -> Iterator[tuple[pt.TreeNode, ...]]:
    """Every tree has unique depths. Each parent is one level closer to root.

    The grid is bipartite, so any detour adds an even number of hops. Only
    cells at distance 1 or 2 have a second possible depth under G1 (at most
    12 such cells). Trying all depth vectors also covers non-shortest trees.
    """
    root = pt.TreeNode(grid.root, None, grid.loads[grid.root])
    children = [nid for nid in grid.distance if nid != grid.root]
    ranges = [range(grid.distance[nid], G1.max_hops + 1, 2) for nid in children]
    for depths in product(*ranges):
        depth = dict(zip(children, depths))
        depth[grid.root] = 0
        options = [
            [pt.TreeNode(child, parent, grid.loads[child], grid.ports[parent][child])
             for parent in grid.ports[child] if depth[parent] + 1 == depth[child]]
            for child in children
        ]
        for parents in product(*options):
            yield (root, *parents)


def _rank(checks: tuple[pt.PowerTreeResult, ...]) -> tuple:
    # Rank full-precision solver results only. Prefer a converged diagnostic
    # with the smallest worst fractional violation if no tree passes.
    failures = [f for r in checks for f in r.failures]
    worst = max((abs(f.actual - f.limit) / f.limit for f in failures
                 if f.actual is not None and f.limit), default=0.0)
    return (
        not all(r.ok for r in checks), sum(not r.converged for r in checks), worst, len(failures),
        -min((r.min_voltage_v for r in checks if r.converged), default=0.0),
        max(r.max_edge_current_a for r in checks),
        max((r.root_total_power_w for r in checks if r.converged), default=0.0),
    )


def _check(r: pt.PowerTreeResult) -> dict[str, Any]:
    cfg, rails = r.config, r.config.rails
    assert rails and cfg.min_node_voltage_v is not None
    out = {
        "v_root_v": r.v_root_v, "ok": r.ok, "converged": r.converged,
        "failures": [asdict(f) for f in r.failures],
    }
    if not r.converged:
        return out  # No physical operating point to report.
    return {
        **out,
        "root_total_power_w": round(r.root_total_power_w, 6),
        "root_power_margin_w": round(r.root_budget_w - r.root_total_power_w, 6),
        "root_total_current_a": round(r.root_total_current_a, 6),
        "root_current_margin_a": round(rails.root_limit_a - r.root_total_current_a, 6),
        "min_voltage_v": round(r.min_voltage_v, 6),
        "min_voltage_node": r.min_voltage_node,
        "max_edge_current_a": round(r.max_edge_current_a, 6),
        "distribution_loss_w": round(r.distribution_loss_w, 6),
        "main_edges": [{
            "parent": e.parent, "child": e.child,
            "current_a": round(e.current_a, 6),
            "current_margin_a": round(cfg.max_edge_current_a - e.current_a, 6),
            "parent_v": round(r.nodes[e.parent].voltage_v, 6),
            "child_v": round(r.nodes[e.child].voltage_v, 6),
            "child_voltage_margin_v": round(r.nodes[e.child].voltage_v - cfg.min_node_voltage_v, 6),
        } for e in r.edges],
        "local": [{
            "id": n.node_id,
            "aux_reserved_w": round(n.aux_reserved_w, 6),
            "sys5_current_a": round(n.sys5_current_a, 6),
            "sys5_margin_a": round(rails.sys5_limit_a - n.sys5_current_a, 6),
            "local_main_a": round(n.load_current_a, 6),
            "local_fuse_margin_a": round(rails.local_fuse_a - n.load_current_a, 6),
        } for n in r.nodes.values()],
    }


def _candidate(grid: Grid, tree: tuple[pt.TreeNode, ...],
               checks: tuple[pt.PowerTreeResult, ...]) -> dict[str, Any]:
    parents = {n.node_id: n.parent for n in tree}
    rails = G1.rails
    assert rails
    edges, standby = [], []
    queue = deque([grid.root])
    while queue:
        a = queue.popleft()
        for b, port in grid.ports[a].items():
            if parents[b] == a:
                queue.append(b)
                edges.append({
                    "parent": a, "parent_port": port, "child": b, "child_port": pt.OPPOSITE[port],
                    "aux_reserved_a": rails.aux_per_child_a,
                    "aux_rx_v": round(rails.aux_rx_v, 6),
                    "aux_rx_margin_v": round(rails.aux_rx_v - rails.aux_min_v, 6),
                })
            elif parents[a] != b and grid.distance[a] < grid.distance[b]:
                # Adjacent cells have different distance parity; emit each spare seam once.
                standby.append({"a": a, "a_port": port, "b": b, "b_port": pt.OPPOSITE[port],
                                "aux": "off", "main": "off"})
    return {"max_hop": checks[0].max_hop, "tree_edges": edges, "standby_edges": standby,
            "checks": [_check(r) for r in checks]}


def plan_grid(payload: Any, max_trees: int = MAX_TREES) -> dict[str, Any]:
    if type(max_trees) is not int or max_trees < 1:
        raise ValueError("max_trees must be a positive integer")
    grid = parse_grid(payload)
    best = None
    tested = passed = 0
    complete = True
    for tree in trees(grid):
        # Look ahead one tree to distinguish an exact fit from truncation.
        if tested == max_trees:
            complete = False
            break
        checks = tuple(pt.solve_power_tree(tree, cfg) for cfg in CONFIGS)
        tested += 1
        passed += all(r.ok for r in checks)
        rank = _rank(checks)
        if best is None or rank < best[0]:
            best = rank, tree, checks
    # Every connected grid within the hop limit has at least its BFS tree.
    assert best is not None and G1.rails
    selected = _candidate(grid, best[1], best[2])
    status = "feasible" if passed else ("no_passing_tree" if complete else "search_exhausted")
    result = {
        "status": status, "ok": bool(passed), "preset": "g1",
        "power_authorized": False, "hot_reparent_allowed": False,
        "scope": "Offline steady state only. Power off and discharge before any layout or parent change. "
                 "Startup, inrush, protection, contacts and thermal limits are unverified.",
        "power_w_basis": "local_sys5_including_root_aon_excluding_outgoing_aux_and_nonroot_aon",
        "root": grid.root,
        "nodes": [{"id": nid, "x": grid.positions[nid][0], "y": grid.positions[nid][1],
                   "power_w": grid.loads[nid]} for nid in grid.distance],
        "limits": {
            "required_root_v": [cfg.v_root_v for cfg in CONFIGS],
            "root_budget_w": G1.effective_root_budget_w, "root_limit_a": G1.rails.root_limit_a,
            "main_per_edge_a": G1.max_edge_current_a, "min_main_v": G1.min_node_voltage_v,
            "min_aux_rx_v": G1.rails.aux_min_v, "sys5_limit_a": G1.rails.sys5_limit_a,
            "local_fuse_a": G1.rails.local_fuse_a,
        },
        "search": {"max_trees": max_trees, "tested": tested, "passed": passed, "complete": complete},
        "plan": None,
    }
    if passed:
        result["selection_reason"] = (
            f"{passed} of {tested} tested trees passed both voltages. "
            "Maximize minimum MAIN voltage, then minimize peak MAIN edge current "
            "and root watts. Keep the first exact tie."
        )
        selected["cold_start_review"] = {
            "edge_order_by_child": [e["child"] for e in selected["tree_edges"]],
            "per_edge": ["parent ready, single probe token, presence and dry checks, listen",
                         "reserved AUX, verify HELLO and unique latched parent",
                         "separate MAIN negotiation and measured power-good before next edge"],
            "on_mismatch": "stop and isolate without automatic failover",
        }
        result["plan"] = selected
    else:
        result["selection_reason"] = (
            "Diagnostic only. Prefer convergence at both voltages, then smallest worst fractional "
            "violation and fewest failures among tested trees."
        )
        result["diagnostic"] = selected
    return result


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"Duplicate JSON field {key!r}")
        obj[key] = value
    return obj


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--example", choices=EXAMPLES)
    source.add_argument("--input", type=Path, help="JSON file or '-' for stdin")
    parser.add_argument("--max-trees", type=int, default=MAX_TREES, help=f"Search limit (default {MAX_TREES})")
    args = parser.parse_args(argv)
    try:
        if args.input is None:
            payload = example(args.example)
        else:
            raw = sys.stdin.read() if str(args.input) == "-" else args.input.read_text(encoding="utf-8")
            payload = json.loads(raw, object_pairs_hook=_unique_fields)
        report = plan_grid(payload, args.max_trees)
    except (OSError, ValueError, RecursionError) as exc:
        report = {"status": "invalid_input", "ok": False, "power_authorized": False,
                  "hot_reparent_allowed": False, "plan": None, "error": str(exc)}
    print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))
    return {"feasible": 0, "invalid_input": 1, "no_passing_tree": 2, "search_exhausted": 3}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
