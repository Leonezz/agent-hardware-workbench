#!/usr/bin/env python3
"""Steady-state screening of one active power tree on the square module grid.

Default legacy mode reproduces the initial estimate: power_w is a MAIN-side constant load,
0.68 V + 0.27 ohm * I_branch per hop, 1 A per edge, 48 W root budget.

With --g1, power_w is LOCAL SYS5 output demand in watts, including downstream
converter losses on that board. Include root AON in the root figure, exclude
non-root AON (supplied by the parent's AUX), and exclude all outgoing AUX.
Each active child reserves a continuous 400 mA on its parent's regenerated
SYS5. MAIN transit bypasses the local fuse and converter. The input voltage
is the loaded root bus after protection, excluding the pre-eFuse PD front end.
The linear drops and limits are engineering estimates, not startup, thermal,
contact, low-line tolerance or protection qualification. A failed voltage
screen invalidates the assumed regulated operating point downstream.
"""

from __future__ import annotations

import argparse
from collections import deque
from dataclasses import asdict, dataclass, replace
import json
import math
from pathlib import Path
import sys
from typing import Any, Iterable, Sequence

DIRECTIONS = {"N": (0, -1), "E": (1, 0), "S": (0, 1), "W": (-1, 0)}
VALID_PORTS = frozenset(DIRECTIONS)
OPPOSITE = {"N": "S", "E": "W", "S": "N", "W": "E"}


class PowerTreeValidationError(ValueError):
    """Raised when topology or numerical parameters violate structural/input invariants."""

    def __init__(self, message: str, *, code: str = "invalid_input") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class G1Rails:
    """See hardware/design/{power,core}.py and firmware/device/src/power.rs."""

    sys5_v: float = 5.016
    sys5_limit_a: float = 2.4
    buck_efficiency: float = 0.80
    local_fuse_a: float = 1.5   # nominal, local converter input only
    root_limit_a: float = 2.41  # estimated minimum trip, independent of W budget
    aux_per_child_a: float = 0.400
    aux_min_v: float = 4.0
    # PMEG4010CEJ estimate at 0.5 A, TPS2553 0.135, two shunts 0.040,
    # contacts/return 0.100 and routed supply traces 0.130 ohm.
    # Receive voltage at the APWR input to the receiving eFuse. Does not
    # include its drop or the following AON_IN route to the local converter.
    aux_drop_fixed_v: float = 0.49
    aux_r_ohm: float = 0.405

    @property
    def aux_rx_v(self) -> float:
        return self.sys5_v - self.aux_drop_fixed_v - self.aux_r_ohm * self.aux_per_child_a


@dataclass(frozen=True)
class PowerModelConfig:
    v_root_v: float = 20.0
    v_drop_fixed_v: float = 0.68
    r_hop_ohm: float = 0.27
    root_source_w: float = 60.0
    root_margin_ratio: float = 0.20
    root_budget_w: float | None = None
    max_edge_current_a: float = 1.0
    max_hops: int = 4
    max_nodes: int = 16
    max_root_branches: int = 4
    max_relay_branches: int = 3
    min_node_voltage_v: float | None = None
    tolerance_v: float = 1e-12
    max_iterations: int = 1000
    rails: G1Rails | None = None

    @classmethod
    def g1(cls, **overrides: Any) -> PowerModelConfig:
        # Two PMEG6030ELP typical drops at 25 C / 1 A. R includes high side
        # .165, P-FET .015, shunts .040, assumed .100 for contacts/return,
        # plus .180 for the two boards' positive-side tracks. The trace
        # allowances cover the longest discrete path in the G1 copper screen
        # with margin. These are not measured contact or thermal limits.
        config = cls(
            v_drop_fixed_v=1.05, r_hop_ohm=0.50, root_budget_w=36.0,
            max_edge_current_a=0.70, min_node_voltage_v=16.0, rails=G1Rails(),
        )
        return replace(config, **overrides)

    @property
    def effective_root_budget_w(self) -> float:
        source_budget = self.root_source_w * (1.0 - self.root_margin_ratio)
        if self.root_budget_w is None:
            return source_budget
        if self.rails is None:
            return self.root_budget_w
        return min(self.root_budget_w, source_budget)


@dataclass(frozen=True)
class TreeNode:
    node_id: str
    parent: str | None
    power_w: float
    port: str | None = None


@dataclass(frozen=True)
class NodeResult:
    node_id: str
    parent: str | None
    port: str | None
    hop: int
    power_w: float
    voltage_v: float
    load_current_a: float
    branch_count: int
    main_input_w: float = 0.0
    sys5_total_w: float | None = None
    sys5_current_a: float | None = None
    aux_reserved_w: float = 0.0


@dataclass(frozen=True)
class EdgeResult:
    parent: str
    child: str
    port: str | None
    hop: int
    current_a: float
    voltage_drop_v: float
    power_loss_w: float
    within_current_limit: bool
    aux_current_a: float | None = None
    aux_rx_v: float | None = None


@dataclass(frozen=True)
class Failure:
    code: str
    message: str
    node: str | None = None
    parent: str | None = None
    actual: float | None = None
    limit: float | None = None
    unit: str | None = None


@dataclass(frozen=True)
class PowerTreeResult:
    converged: bool
    iterations: int
    root_id: str
    node_count: int
    max_hop: int
    v_root_v: float
    min_voltage_v: float | None
    min_voltage_node: str | None
    max_edge_current_a: float
    max_edge: tuple[str, str] | None
    core_power_w: float
    downstream_load_w: float
    distribution_loss_w: float
    root_output_power_w: float
    root_total_power_w: float
    root_budget_w: float
    edge_limit_ok: bool
    total_budget_ok: bool
    min_voltage_ok: bool
    ok: bool
    violations: tuple[str, ...]
    nodes: dict[str, NodeResult]
    edges: tuple[EdgeResult, ...]
    config: PowerModelConfig = PowerModelConfig()
    failures: tuple[Failure, ...] = ()

    @property
    def root_total_current_a(self) -> float:
        return self.root_total_power_w / self.v_root_v


def _require_finite_number(value: Any, name: str, *, allow_zero: bool = True) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PowerTreeValidationError(f"{name} must be a finite real number, got {value!r}")
    try:
        num = float(value)
    except OverflowError as exc:
        raise PowerTreeValidationError(f"{name} is out of range") from exc
    if not math.isfinite(num):
        raise PowerTreeValidationError(f"{name} must be finite, got {value!r}")
    if allow_zero:
        if num < 0.0:
            raise PowerTreeValidationError(f"{name} must be >= 0, got {num}")
    else:
        if num <= 0.0:
            raise PowerTreeValidationError(f"{name} must be > 0, got {num}")
    return num


def _require_int(value: Any, name: str, *, min_value: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PowerTreeValidationError(f"{name} must be an integer, got {value!r}")
    if value < min_value:
        raise PowerTreeValidationError(f"{name} must be >= {min_value}, got {value}")
    return value


def validate_config(config: PowerModelConfig) -> None:
    """Validate all electrical and structural limits in PowerModelConfig."""
    _require_finite_number(config.v_root_v, "v_root_v", allow_zero=False)
    _require_finite_number(config.v_drop_fixed_v, "v_drop_fixed_v", allow_zero=True)
    _require_finite_number(config.r_hop_ohm, "r_hop_ohm", allow_zero=True)
    _require_finite_number(config.root_source_w, "root_source_w", allow_zero=False)
    margin = _require_finite_number(config.root_margin_ratio, "root_margin_ratio", allow_zero=True)
    if margin >= 1.0:
        raise PowerTreeValidationError(
            f"root_margin_ratio must be in [0, 1), got {config.root_margin_ratio}"
        )
    if config.root_budget_w is not None:
        _require_finite_number(config.root_budget_w, "root_budget_w", allow_zero=False)
    _require_finite_number(config.max_edge_current_a, "max_edge_current_a", allow_zero=False)
    if config.min_node_voltage_v is not None:
        _require_finite_number(config.min_node_voltage_v, "min_node_voltage_v", allow_zero=False)
    _require_finite_number(config.tolerance_v, "tolerance_v", allow_zero=False)

    _require_int(config.max_hops, "max_hops", min_value=0)
    _require_int(config.max_nodes, "max_nodes", min_value=1)
    _require_int(config.max_root_branches, "max_root_branches", min_value=0)
    _require_int(config.max_relay_branches, "max_relay_branches", min_value=0)
    _require_int(config.max_iterations, "max_iterations", min_value=1)
    if config.rails is not None:
        if not isinstance(config.rails, G1Rails):
            raise PowerTreeValidationError("rails must be a G1Rails configuration")
        for field, value in asdict(config.rails).items():
            _require_finite_number(
                value, f"rails.{field}", allow_zero=field in ("aux_drop_fixed_v", "aux_r_ohm")
            )
        if config.rails.buck_efficiency > 1.0:
            raise PowerTreeValidationError("rails.buck_efficiency must be in (0, 1]")
        _require_finite_number(
            config.rails.aux_per_child_a * config.rails.sys5_v, "AUX source power"
        )
        if not math.isfinite(config.rails.aux_rx_v):
            raise PowerTreeValidationError("AUX receive voltage is out of range")


def _validate_grid(nodes: dict[str, TreeNode], order: list[str]) -> None:
    """A missing port is free to choose, never permission to occupy the same cell.

    Only powered edges are in the input. Extra physically touching sides need
    not carry power (e.g. the fourth seam of a 2x2 square). Search at most the
    declared tree size, normally 16 modules. Keep inferred ports out of reports.
    """
    root = order[0]
    positions = {root: (0, 0)}
    occupied = {(0, 0): root}
    fully_directed = all(nodes[nid].port for nid in order[1:])

    def place(index: int) -> bool:
        if index == len(order):
            return True
        node = nodes[order[index]]
        assert node.parent is not None
        x, y = positions[node.parent]
        for port in (node.port,) if node.port else DIRECTIONS:
            dx, dy = DIRECTIONS[port]
            xy = (x + dx, y + dy)
            if xy in occupied:
                if fully_directed:
                    raise PowerTreeValidationError(
                        f"Grid collision at {xy}: {node.node_id!r} overlaps {occupied[xy]!r}",
                        code="grid_collision",
                    )
                continue
            positions[node.node_id] = xy
            occupied[xy] = node.node_id
            if place(index + 1):
                return True
            del occupied[xy]
            del positions[node.node_id]
        return False

    if not place(1):
        raise PowerTreeValidationError(
            "No collision-free placement on the four-sided grid", code="grid_collision"
        )


def validate_tree(
    nodes: Sequence[TreeNode],
    config: PowerModelConfig,
) -> tuple[str, dict[str, TreeNode], dict[str, list[str]], dict[str, int], list[str]]:
    """Validate single-root tree structure, branching, hops, node count, cycles, and islands.

    Returns (root_id, nodes_by_id, children_map, hops, bfs_order).
    """
    validate_config(config)
    if not nodes:
        raise PowerTreeValidationError("Topology must contain at least one node (root)")

    nodes_by_id: dict[str, TreeNode] = {}
    roots: list[str] = []

    for node in nodes:
        if not isinstance(node.node_id, str) or not node.node_id.strip():
            raise PowerTreeValidationError(f"Invalid node_id: {node.node_id!r}")
        if node.node_id in nodes_by_id:
            raise PowerTreeValidationError(f"Duplicate node_id: {node.node_id!r}")
        _require_finite_number(node.power_w, f"node {node.node_id!r} power_w", allow_zero=True)
        if node.parent is not None:
            if not isinstance(node.parent, str) or not node.parent.strip():
                raise PowerTreeValidationError(
                    f"Node {node.node_id!r} has invalid parent: {node.parent!r}"
                )
            if node.parent == node.node_id:
                raise PowerTreeValidationError(
                    f"Cycle detected: node {node.node_id!r} cannot be its own parent"
                )
        else:
            roots.append(node.node_id)

        if node.port is not None:
            if node.parent is None:
                raise PowerTreeValidationError(
                    f"Root node {node.node_id!r} must not specify a parent port ({node.port!r})"
                )
            if not isinstance(node.port, str) or node.port not in VALID_PORTS:
                raise PowerTreeValidationError(
                    f"Node {node.node_id!r} has invalid port {node.port!r}; expected one of {sorted(VALID_PORTS)}"
                )

        nodes_by_id[node.node_id] = node

    if len(nodes_by_id) > config.max_nodes:
        raise PowerTreeValidationError(
            f"Node count {len(nodes_by_id)} exceeds maximum {config.max_nodes} (including root)"
        )

    if len(roots) == 0:
        raise PowerTreeValidationError(
            "Invalid topology: no root node (parent=None) found; graph contains a cycle or broken root"
        )
    if len(roots) > 1:
        raise PowerTreeValidationError(
            f"Invalid topology: multiple roots / disconnected islands detected: {roots}"
        )

    root_id = roots[0]
    children_map: dict[str, list[str]] = {nid: [] for nid in nodes_by_id}
    used_ports: dict[str, set[str]] = {nid: set() for nid in nodes_by_id}

    for node in nodes:
        if node.parent is None:
            continue
        if node.parent not in nodes_by_id:
            raise PowerTreeValidationError(
                f"Island / broken parent reference: node {node.node_id!r} references unknown parent {node.parent!r}"
            )
        if node.port is not None:
            incoming = nodes_by_id[node.parent].port
            if incoming is not None and node.port == OPPOSITE[incoming]:
                raise PowerTreeValidationError(
                    f"Port {node.port!r} on {node.parent!r} already faces its parent",
                    code="parent_port_conflict",
                )
            if node.port in used_ports[node.parent]:
                raise PowerTreeValidationError(
                    f"Duplicate port {node.port!r} on parent {node.parent!r}",
                    code="duplicate_port",
                )
            used_ports[node.parent].add(node.port)
        children_map[node.parent].append(node.node_id)

    # Check branching limits: root <= 4 sides, non-root <= 3 child sides (1 side used by parent).
    for nid, children in children_map.items():
        limit = min(config.max_root_branches, 4) if nid == root_id else min(config.max_relay_branches, 3)
        if len(children) > limit:
            role = "root" if nid == root_id else "non-root"
            raise PowerTreeValidationError(
                f"Branching limit exceeded on {role} node {nid!r}: "
                f"{len(children)} child branches > max {limit}"
            )

    # BFS from root to compute hops and detect cycles / unreachable islands.
    hops: dict[str, int] = {root_id: 0}
    bfs_order: list[str] = []
    queue: deque[str] = deque([root_id])

    while queue:
        current = queue.popleft()
        bfs_order.append(current)
        next_hop = hops[current] + 1
        for child_id in children_map[current]:
            if child_id in hops:
                raise PowerTreeValidationError(f"Cycle detected involving node {child_id!r}")
            hops[child_id] = next_hop
            queue.append(child_id)

    if len(bfs_order) != len(nodes_by_id):
        unreachable = sorted(set(nodes_by_id) - set(hops))
        raise PowerTreeValidationError(
            f"Cycle or disconnected island detected; nodes unreachable from root {root_id!r}: {unreachable}"
        )

    for nid, hop in hops.items():
        if hop > config.max_hops:
            raise PowerTreeValidationError(
                f"Hop limit exceeded: node {nid!r} is at hop {hop} > max {config.max_hops}"
            )

    _validate_grid(nodes_by_id, bfs_order)
    return root_id, nodes_by_id, children_map, hops, bfs_order


def solve_power_tree(
    nodes: Sequence[TreeNode],
    config: PowerModelConfig | None = None,
) -> PowerTreeResult:
    """Solve steady-state voltages, branch currents, losses, and screening checks on a tree."""
    cfg = config if config is not None else PowerModelConfig()
    root_id, nodes_by_id, children_map, hops, bfs_order = validate_tree(nodes, cfg)
    post_order = list(reversed(bfs_order))
    rails = cfg.rails
    # Reserve AUX on the transmitting converter. No AUX passthrough, no
    # second subtraction for line loss, no non-root AON on local MAIN.
    aux_w = rails.sys5_v * rails.aux_per_child_a if rails else 0.0
    reserve = {nid: aux_w * len(children_map[nid]) for nid in bfs_order}
    local_w = {nid: nodes_by_id[nid].power_w + reserve[nid] for nid in bfs_order}
    efficiency = rails.buck_efficiency if rails else 1.0
    main_w = {nid: local_w[nid] / efficiency for nid in bfs_order}
    core_power_w = main_w[root_id]
    downstream_load_w = sum(main_w[nid] for nid in bfs_order[1:])
    _require_finite_number(core_power_w + downstream_load_w, "total MAIN input demand")
    _require_finite_number(core_power_w / cfg.v_root_v, "root local current")

    voltages: dict[str, float] = {nid: cfg.v_root_v for nid in bfs_order}
    load_currents: dict[str, float] = {nid: 0.0 for nid in bfs_order}
    edge_currents: dict[str, float] = {nid: 0.0 for nid in bfs_order}

    converged = False
    collapse_reason: str | None = None
    iterations = 0

    for iteration in range(1, cfg.max_iterations + 1):
        iterations = iteration

        # Bottom-up current accumulation: I_edge[u] = P[u]/V[u] + sum(I_edge[child])
        for nid in post_order:
            if nid == root_id:
                continue
            v_node = voltages[nid]
            if not math.isfinite(v_node) or v_node <= 0.0:
                collapse_reason = f"voltage collapsed at node {nid!r} ({v_node!r} V)"
                break
            i_load = main_w[nid] / v_node
            i_branch = i_load + sum(edge_currents[cid] for cid in children_map[nid])
            if not (math.isfinite(i_load) and math.isfinite(i_branch)):
                collapse_reason = f"non-finite current encountered at node {nid!r}"
                break
            load_currents[nid] = i_load
            edge_currents[nid] = i_branch

        if collapse_reason is not None:
            break

        # Top-down voltage update: V[child] = V[parent] - (v_drop_fixed + r_hop * I_edge[child])
        new_voltages: dict[str, float] = {root_id: cfg.v_root_v}
        max_delta = 0.0
        for nid in bfs_order:
            if nid == root_id:
                continue
            parent_id = nodes_by_id[nid].parent
            assert parent_id is not None
            dv = cfg.v_drop_fixed_v + cfg.r_hop_ohm * edge_currents[nid]
            v_next = new_voltages[parent_id] - dv
            if not math.isfinite(v_next) or v_next <= 0.0:
                collapse_reason = (
                    f"voltage collapsed along {parent_id}->{nid}: "
                    f"V_parent={new_voltages[parent_id]:.4f} V, dV={dv:.4f} V"
                )
                break
            new_voltages[nid] = v_next
            delta = abs(v_next - voltages[nid])
            if delta > max_delta:
                max_delta = delta

        if collapse_reason is not None:
            break

        voltages = new_voltages
        if max_delta <= cfg.tolerance_v:
            converged = True
            break

    # Final bottom-up pass at converged voltages so I = P/V and power balance hold cleanly.
    if converged:
        for nid in post_order:
            if nid == root_id:
                continue
            load_currents[nid] = main_w[nid] / voltages[nid]
            edge_currents[nid] = load_currents[nid] + sum(
                edge_currents[cid] for cid in children_map[nid]
            )

    root_budget_w = cfg.effective_root_budget_w
    load_currents[root_id] = core_power_w / cfg.v_root_v

    if not converged:
        reason = collapse_reason or (
            f"did not converge within {cfg.max_iterations} iterations (tol={cfg.tolerance_v:g} V)"
        )
        return PowerTreeResult(
            converged=False,
            iterations=iterations,
            root_id=root_id,
            node_count=len(nodes_by_id),
            max_hop=max(hops.values()),
            v_root_v=cfg.v_root_v,
            min_voltage_v=None,
            min_voltage_node=None,
            max_edge_current_a=0.0,
            max_edge=None,
            core_power_w=core_power_w,
            downstream_load_w=downstream_load_w,
            distribution_loss_w=float("nan"),
            root_output_power_w=float("nan"),
            root_total_power_w=float("nan"),
            root_budget_w=root_budget_w,
            edge_limit_ok=False,
            total_budget_ok=False,
            min_voltage_ok=False,
            ok=False,
            violations=(f"solver failed: {reason}",),
            nodes={},
            edges=(),
            config=cfg,
            failures=(Failure(
                "voltage_collapse" if collapse_reason else "not_converged",
                f"solver failed: {reason}",
            ),),
        )

    node_results: dict[str, NodeResult] = {}
    edge_results: list[EdgeResult] = []
    failures: list[Failure] = []

    for nid in bfs_order:
        node = nodes_by_id[nid]
        sys5_current = local_w[nid] / rails.sys5_v if rails else None
        if rails and sys5_current is not None:
            _require_finite_number(sys5_current, f"{nid} SYS5 current")
            if sys5_current > rails.sys5_limit_a + 1e-12:
                failures.append(Failure(
                    "sys5_current",
                    f"node {nid!r} SYS5 load {sys5_current:.4f} A including outgoing AUX "
                    f"exceeds {rails.sys5_limit_a:.4f} A",
                    nid, actual=sys5_current, limit=rails.sys5_limit_a, unit="A",
                ))
            if load_currents[nid] > rails.local_fuse_a + 1e-12:
                failures.append(Failure(
                    "local_fuse_current",
                    f"node {nid!r} local MAIN input {load_currents[nid]:.4f} A exceeds "
                    f"nominal fuse limit {rails.local_fuse_a:.4f} A",
                    nid, actual=load_currents[nid], limit=rails.local_fuse_a, unit="A",
                ))
        node_results[nid] = NodeResult(
            node_id=nid,
            parent=node.parent,
            port=node.port,
            hop=hops[nid],
            power_w=node.power_w,
            voltage_v=voltages[nid],
            load_current_a=load_currents[nid],
            branch_count=len(children_map[nid]),
            main_input_w=main_w[nid],
            sys5_total_w=local_w[nid] if rails else None,
            sys5_current_a=sys5_current,
            aux_reserved_w=reserve[nid],
        )
        if node.parent is not None:
            i_edge = edge_currents[nid]
            dv = voltages[node.parent] - voltages[nid]
            p_loss = i_edge * dv
            within_i = i_edge <= cfg.max_edge_current_a + 1e-12
            if not within_i:
                failures.append(Failure(
                    "main_edge_current",
                    f"edge {node.parent}->{nid} current {i_edge:.4f} A exceeds "
                    f"per-edge limit {cfg.max_edge_current_a:.4f} A",
                    nid, node.parent, i_edge, cfg.max_edge_current_a, "A",
                ))
            if rails and rails.aux_rx_v < rails.aux_min_v - 1e-12:
                failures.append(Failure(
                    "aux_voltage",
                    f"edge {node.parent}->{nid} AUX receive {rails.aux_rx_v:.4f} V below "
                    f"{rails.aux_min_v:.4f} V",
                    nid, node.parent, rails.aux_rx_v, rails.aux_min_v, "V",
                ))
            edge_results.append(
                EdgeResult(
                    parent=node.parent,
                    child=nid,
                    port=node.port,
                    hop=hops[nid],
                    current_a=i_edge,
                    voltage_drop_v=dv,
                    power_loss_w=p_loss,
                    within_current_limit=within_i,
                    aux_current_a=rails.aux_per_child_a if rails else None,
                    aux_rx_v=rails.aux_rx_v if rails else None,
                )
            )

    distribution_loss_w = sum(e.power_loss_w for e in edge_results)
    root_output_current_a = sum(edge_currents[cid] for cid in children_map[root_id])
    root_output_power_w = cfg.v_root_v * root_output_current_a
    root_total_power_w = core_power_w + root_output_power_w
    _require_finite_number(root_total_power_w, "total root power")
    root_current = _require_finite_number(root_total_power_w / cfg.v_root_v, "total root current")

    total_budget_ok = root_total_power_w <= root_budget_w + 1e-12
    if not total_budget_ok:
        failures.append(Failure(
            "root_power",
            f"root total power {root_total_power_w:.4f} W "
            f"(Core {core_power_w:.2f} W + loads {downstream_load_w:.2f} W + loss {distribution_loss_w:.4f} W) "
            f"exceeds root budget {root_budget_w:.4f} W",
            root_id, actual=root_total_power_w, limit=root_budget_w, unit="W",
        ))
    if rails and root_current > rails.root_limit_a + 1e-12:
        total_budget_ok = False
        failures.append(Failure(
            "root_current",
            f"root current {root_current:.4f} A exceeds estimated minimum trip "
            f"{rails.root_limit_a:.4f} A",
            root_id, actual=root_current, limit=rails.root_limit_a, unit="A",
        ))

    min_v_node = min(bfs_order, key=lambda nid: voltages[nid])
    min_v = voltages[min_v_node]
    min_voltage_ok = True
    if cfg.min_node_voltage_v is not None and min_v < cfg.min_node_voltage_v - 1e-12:
        min_voltage_ok = False
        failures.append(Failure(
            "main_voltage",
            f"minimum node voltage {min_v:.4f} V at {min_v_node!r} is below "
            f"threshold {cfg.min_node_voltage_v:.4f} V",
            min_v_node, actual=min_v, limit=cfg.min_node_voltage_v, unit="V",
        ))

    if edge_results:
        worst_edge = max(edge_results, key=lambda e: e.current_a)
        max_edge_i = worst_edge.current_a
        max_edge_pair: tuple[str, str] | None = (worst_edge.parent, worst_edge.child)
    else:
        max_edge_i = 0.0
        max_edge_pair = None

    edge_limit_ok = all(e.within_current_limit for e in edge_results)
    ok = not failures

    return PowerTreeResult(
        converged=True,
        iterations=iterations,
        root_id=root_id,
        node_count=len(nodes_by_id),
        max_hop=max(hops.values()),
        v_root_v=cfg.v_root_v,
        min_voltage_v=min_v,
        min_voltage_node=min_v_node,
        max_edge_current_a=max_edge_i,
        max_edge=max_edge_pair,
        core_power_w=core_power_w,
        downstream_load_w=downstream_load_w,
        distribution_loss_w=distribution_loss_w,
        root_output_power_w=root_output_power_w,
        root_total_power_w=root_total_power_w,
        root_budget_w=root_budget_w,
        edge_limit_ok=edge_limit_ok,
        total_budget_ok=total_budget_ok,
        min_voltage_ok=min_voltage_ok,
        ok=ok,
        violations=tuple(f.message for f in failures),
        nodes=node_results,
        edges=tuple(edge_results),
        config=cfg,
        failures=tuple(failures),
    )


def build_chain_4x5w(core_power_w: float = 6.0, module_power_w: float = 5.0) -> list[TreeNode]:
    """Doc 12 example 1: single 4-hop chain of four 5 W modules."""
    return [
        TreeNode("core", None, core_power_w),
        TreeNode("n1", "core", module_power_w, port="E"),
        TreeNode("n2", "n1", module_power_w, port="E"),
        TreeNode("n3", "n2", module_power_w, port="E"),
        TreeNode("n4", "n3", module_power_w, port="E"),
    ]


def build_split_2x2x5w(core_power_w: float = 6.0, module_power_w: float = 5.0) -> list[TreeNode]:
    """Doc 12 example 2: two 2-hop branches of two 5 W modules each."""
    return [
        TreeNode("core", None, core_power_w),
        TreeNode("a1", "core", module_power_w, port="E"),
        TreeNode("a2", "a1", module_power_w, port="E"),
        TreeNode("b1", "core", module_power_w, port="S"),
        TreeNode("b2", "b1", module_power_w, port="S"),
    ]


def build_single(core_power_w: float = 6.0, module_power_w: float = 5.0) -> list[TreeNode]:
    return [TreeNode("core", None, core_power_w), TreeNode("east", "core", module_power_w, "E")]


def build_grid_2x2(core_power_w: float = 6.0, module_power_w: float = 5.0) -> list[TreeNode]:
    """Four modules total. The south-to-corner seam is electrically off."""
    return [
        *build_single(core_power_w, module_power_w),
        TreeNode("south", "core", module_power_w, "S"),
        TreeNode("corner", "east", module_power_w, "S"),
    ]


def build_star(core_power_w: float = 6.0, module_power_w: float = 5.0) -> list[TreeNode]:
    return [
        TreeNode("core", None, core_power_w),
        *(TreeNode(port, "core", module_power_w, port) for port in DIRECTIONS),
    ]


def build_branch(core_power_w: float = 6.0, module_power_w: float = 2.0) -> list[TreeNode]:
    """One low-power relay with two low-power children."""
    return [
        *build_single(core_power_w, module_power_w),
        TreeNode("north", "east", module_power_w, "N"),
        TreeNode("south", "east", module_power_w, "S"),
    ]


EXAMPLES = {
    "single": build_single,
    "grid_2x2": build_grid_2x2,
    "chain_4x5w": build_chain_4x5w,
    "split_2x2x5w": build_split_2x2x5w,
    "star": build_star,
    "branch": build_branch,
}
LEGACY_TITLES = {
    "chain_4x5w": "4x5W 单链 (第12篇示例1)",
    "split_2x2x5w": "2x2x5W 双支路 (第12篇示例2)",
}


def parse_topology_payload(
    payload: dict[str, Any], *, g1: bool = False
) -> tuple[list[TreeNode], PowerModelConfig]:
    """Parse a JSON dict into (nodes, PowerModelConfig)."""
    if not isinstance(payload, dict):
        raise PowerTreeValidationError("Topology JSON root must be an object")
    raw_nodes = payload.get("nodes")
    if not isinstance(raw_nodes, list):
        raise PowerTreeValidationError("Topology JSON must contain a 'nodes' list")

    nodes: list[TreeNode] = []
    for idx, item in enumerate(raw_nodes):
        if not isinstance(item, dict):
            raise PowerTreeValidationError(f"nodes[{idx}] must be an object")
        if "id" not in item or "power_w" not in item:
            raise PowerTreeValidationError(f"nodes[{idx}] must define 'id' and 'power_w'")
        nodes.append(
            TreeNode(
                node_id=item["id"],
                parent=item.get("parent"),
                power_w=item["power_w"],
                port=item.get("port"),
            )
        )

    preset = payload.get("preset", "g1" if g1 else "legacy")
    if preset not in ("g1", "legacy") or (g1 and preset != "g1"):
        raise PowerTreeValidationError("Expected preset 'g1' or 'legacy', consistent with --g1")
    config = PowerModelConfig.g1() if preset == "g1" else PowerModelConfig()
    raw_cfg = payload.get("config", {})
    if not isinstance(raw_cfg, dict):
        raise PowerTreeValidationError("'config' must be an object when provided")
    allowed_cfg_fields = set(PowerModelConfig.__dataclass_fields__.keys())
    unknown = set(raw_cfg.keys()) - allowed_cfg_fields
    if unknown:
        raise PowerTreeValidationError(f"Unknown config fields: {sorted(unknown)}")
    overrides = raw_cfg.copy()
    if "rails" in overrides:
        raw_rails = overrides["rails"]
        if not config.rails or not isinstance(raw_rails, dict):
            raise PowerTreeValidationError("config.rails requires a G1 preset and a JSON object")
        unknown = set(raw_rails) - set(G1Rails.__dataclass_fields__)
        if unknown:
            raise PowerTreeValidationError(f"Unknown G1 rails fields: {sorted(unknown)}")
        overrides["rails"] = replace(config.rails, **raw_rails)
    return nodes, replace(config, **overrides)


def load_topology_json(path: Path, *, g1: bool = False) -> tuple[list[TreeNode], PowerModelConfig]:
    """Load topology JSON from a file path (or '-' for stdin)."""
    if str(path) == "-":
        raw_text = sys.stdin.read()
    else:
        raw_text = Path(path).read_text(encoding="utf-8")
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise PowerTreeValidationError(f"Invalid JSON topology: {exc}") from exc
    return parse_topology_payload(payload, g1=g1)


def result_to_dict(result: PowerTreeResult) -> dict[str, Any]:
    """Convert PowerTreeResult to a JSON-serializable dict."""
    cfg = result.config
    rails = cfg.rails
    config = asdict(cfg)
    if not rails:
        del config["rails"]
    local_sys5 = sum(n.power_w for n in result.nodes.values())
    aux_reserved = sum(n.aux_reserved_w for n in result.nodes.values())
    buck_loss = result.core_power_w + result.downstream_load_w - local_sys5 - aux_reserved
    return {
        "preset": "g1" if rails else "legacy",
        "config": config,
        "power_w_basis": (
            "local_sys5_including_root_aon_excluding_outgoing_aux_and_nonroot_aon"
            if rails else "local_main_input"
        ),
        "ok": result.ok,
        "converged": result.converged,
        "iterations": result.iterations,
        "root_id": result.root_id,
        "node_count": result.node_count,
        "max_hop": result.max_hop,
        "v_root_v": result.v_root_v,
        "min_voltage_v": round(result.min_voltage_v, 6) if result.min_voltage_v is not None else None,
        "min_voltage_node": result.min_voltage_node,
        "max_edge_current_a": round(result.max_edge_current_a, 6),
        "max_edge": list(result.max_edge) if result.max_edge is not None else None,
        "core_power_w": round(result.core_power_w, 6),
        "downstream_load_w": round(result.downstream_load_w, 6),
        "distribution_loss_w": (
            round(result.distribution_loss_w, 6) if math.isfinite(result.distribution_loss_w) else None
        ),
        "root_output_power_w": (
            round(result.root_output_power_w, 6) if math.isfinite(result.root_output_power_w) else None
        ),
        "root_total_power_w": (
            round(result.root_total_power_w, 6) if math.isfinite(result.root_total_power_w) else None
        ),
        "root_budget_w": round(result.root_budget_w, 6),
        "root_total_current_a": round(result.root_total_current_a, 6) if result.converged else None,
        **({
            "local_sys5_load_w": round(local_sys5, 6) if result.converged else None,
            "aux_reserved_w": round(aux_reserved, 6) if result.converged else None,
            "buck_loss_w": round(buck_loss, 6) if result.converged else None,
        } if rails else {}),
        "edge_limit_ok": result.edge_limit_ok,
        "total_budget_ok": result.total_budget_ok,
        "min_voltage_ok": result.min_voltage_ok,
        "violations": list(result.violations),
        "failures": [asdict(f) for f in result.failures],
        "nodes": [
            {
                "id": nr.node_id,
                "parent": nr.parent,
                "port": nr.port,
                "hop": nr.hop,
                "power_w": round(nr.power_w, 6),
                "voltage_v": round(nr.voltage_v, 6),
                "load_current_a": round(nr.load_current_a, 6),
                "branch_count": nr.branch_count,
                **({
                    "main_input_w": round(nr.main_input_w, 6),
                    "sys5_total_w": round(nr.sys5_total_w, 6),
                    "sys5_current_a": round(nr.sys5_current_a, 6),
                    "aux_reserved_w": round(nr.aux_reserved_w, 6),
                } if nr.sys5_total_w is not None and nr.sys5_current_a is not None else {}),
            }
            for nr in result.nodes.values()
        ],
        "edges": [
            {
                "parent": er.parent,
                "child": er.child,
                "port": er.port,
                "hop": er.hop,
                "current_a": round(er.current_a, 6),
                "voltage_drop_v": round(er.voltage_drop_v, 6),
                "power_loss_w": round(er.power_loss_w, 6),
                "within_current_limit": er.within_current_limit,
                **({
                    "aux_current_a": round(er.aux_current_a, 6),
                    "aux_rx_v": round(er.aux_rx_v, 6),
                } if er.aux_current_a is not None and er.aux_rx_v is not None else {}),
            }
            for er in result.edges
        ],
    }


def format_report(title: str, result: PowerTreeResult) -> str:
    """Format a readable engineering summary for a solved power tree."""
    status = "PASS" if result.ok else "FAIL"
    lines = [
        f"=== {title} [{status}] ===",
        f"节点数: {result.node_count} (含根 {result.root_id}) | 最大跳数: {result.max_hop} | 收敛: {result.converged} ({result.iterations} 次迭代)",
    ]
    cfg = result.config
    rails = cfg.rails
    if rails:
        lines.extend([
            "G1 · 本地瓦数按 SYS5 输出侧计，根含自身 AON；非根 AON 由父板供，各板外送 AUX 另计。",
            f"每子口持续预留 {rails.aux_per_child_a:.3f} A，AUX 接收端估计 {rails.aux_rx_v:.3f} V；"
            f"本地 SYS5 上限 {rails.sys5_limit_a:g} A，降压效率 {rails.buck_efficiency:.0%}。"
            "稳态估算，超限时不代表实际工作点。",
        ])
    else:
        lines.append("Legacy · 本地瓦数按 MAIN 输入侧计，不含 G1 双轨模型。")
    if result.converged and result.min_voltage_v is not None:
        max_edge_label = (
            f"{result.max_edge[0]}->{result.max_edge[1]}" if result.max_edge else "无"
        )
        lines.extend(
            [
                f"最大边电流: {result.max_edge_current_a:.4f} A ({max_edge_label}) | 最低节点电压: {result.min_voltage_v:.4f} V ({result.min_voltage_node})",
                f"根总功率: {result.root_total_power_w:.4f} W / 预算 {result.root_budget_w:.2f} W "
                f"(根本地 MAIN {result.core_power_w:.2f} W + 下游 MAIN {result.downstream_load_w:.2f} W + 线损 {result.distribution_loss_w:.4f} W)",
                "",
                f"MAIN 边(父->子) | 端口 | 跳 | 电流(A) | 压降(V) | 损耗(W) | {cfg.max_edge_current_a:g} A 筛查",
                "---|---|---|---|---|---|---",
            ]
        )
        for edge in result.edges:
            port_txt = edge.port or "-"
            flag = "OK" if edge.within_current_limit else "OVER"
            lines.append(
                f"{edge.parent}->{edge.child} | {port_txt} | {edge.hop} | "
                f"{edge.current_a:.4f} | {edge.voltage_drop_v:.4f} | {edge.power_loss_w:.4f} | {flag}"
            )
        lines.extend(
            [
                "",
                "节点 | 跳 | 本地(W) | MAIN(V) | 本地 MAIN(A) | 子口数"
                + (" | 外送 AUX(W) | 总 SYS5(A)" if rails else ""),
                "---|---|---|---|---|---" + ("|---|---" if rails else ""),
            ]
        )
        for nr in result.nodes.values():
            lines.append(
                f"{nr.node_id} | {nr.hop} | {nr.power_w:.2f} | "
                f"{nr.voltage_v:.4f} | {nr.load_current_a:.4f} | {nr.branch_count}"
                + (f" | {nr.aux_reserved_w:.4f} | {nr.sys5_current_a:.4f}" if rails else "")
            )
    if result.violations:
        lines.append("")
        lines.append("超限/失败项:")
        for item in result.violations:
            lines.append(f"  - {item}")
    return "\n".join(lines)


def _apply_cli_overrides(config: PowerModelConfig, args: argparse.Namespace) -> PowerModelConfig:
    override_map = {
        "v_root_v": args.v_root,
        "v_drop_fixed_v": args.v_drop_fixed,
        "r_hop_ohm": args.r_hop,
        "root_source_w": args.root_source_w,
        "root_margin_ratio": args.root_margin,
        "root_budget_w": args.root_budget_w,
        "max_edge_current_a": args.max_edge_a,
        "min_node_voltage_v": args.min_node_v,
    }
    return replace(config, **{k: v for k, v in override_map.items() if v is not None})


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Screen single-root module power trees. Defaults to the legacy doc 12 model.",
        epilog=(
            "G1 power_w is local SYS5 output in W including root AON. Exclude non-root AON "
            "and all outgoing AUX (automatically reserved on each parent). "
            "Examples use Core 6 W and modules 5 W, except branch (modules 2 W). "
            "Use --g1 --v-root 18.25 --example all --json for the low-line screen."
        ),
    )
    parser.add_argument(
        "--g1", action="store_true",
        help="G1 MAIN + regenerated SYS5/AUX, 36 W, 0.70 A/edge, 16 V minimum.",
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--example",
        choices=("both", "all", *EXAMPLES),
        help="Default: both doc 12 cases in legacy mode, all six cases with --g1.",
    )
    source.add_argument(
        "--input",
        type=Path,
        help="Path to a JSON topology file (or '-' for stdin).",
    )
    parser.add_argument("--v-root", type=float, default=None, help="Root bus voltage in V (default: 20.0).")
    parser.add_argument("--v-drop-fixed", type=float, default=None, help="Fixed MAIN hop drop in V (legacy 0.68, G1 1.05).")
    parser.add_argument("--r-hop", type=float, default=None, help="MAIN ohm per hop (legacy 0.27, G1 0.50).")
    parser.add_argument("--root-source-w", type=float, default=None, help="Nominal root source power in W (default: 60.0).")
    parser.add_argument("--root-margin", type=float, default=None, help="Root reserve margin ratio (default: 0.20).")
    parser.add_argument("--root-budget-w", type=float, default=None, help="Root W cap. G1 also enforces source*(1-margin).")
    parser.add_argument("--max-edge-a", type=float, default=None, help="MAIN per-edge limit in A (legacy 1.0, G1 0.70).")
    parser.add_argument("--min-node-v", type=float, default=None, help="Optional minimum node voltage threshold in V.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Return exit code 2 when any electrical screening check fails.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        cases: list[tuple[str, PowerTreeResult]] = []
        if args.input is not None:
            nodes, base_cfg = load_topology_json(args.input, g1=args.g1)
            cfg = _apply_cli_overrides(base_cfg, args)
            cases.append((str(args.input), solve_power_tree(nodes, cfg)))
        else:
            base_cfg = PowerModelConfig.g1() if args.g1 else PowerModelConfig()
            cfg = _apply_cli_overrides(base_cfg, args)
            example = args.example or ("all" if args.g1 else "both")
            if example == "both":
                names = list(LEGACY_TITLES)
            elif example == "all":
                names = list(EXAMPLES)
            else:
                names = [example]
            for name in names:
                title = name if args.g1 or example == "all" else LEGACY_TITLES.get(name, name)
                cases.append((title, solve_power_tree(EXAMPLES[name](), cfg)))
    except (OSError, UnicodeError, PowerTreeValidationError) as exc:
        if args.json:
            code = exc.code if isinstance(exc, PowerTreeValidationError) else "input_read_error"
            print(json.dumps({"ok": False, "failures": [asdict(Failure(code, str(exc)))]}, ensure_ascii=False))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.json:
        if len(cases) == 1:
            print(json.dumps(result_to_dict(cases[0][1]), ensure_ascii=False, indent=2, allow_nan=False))
        else:
            payload = {name: result_to_dict(res) for name, res in cases}
            print(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False))
    else:
        print("\n\n".join(format_report(name, res) for name, res in cases))

    if args.strict and any(not res.ok for _, res in cases):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
