"""Offline calibrated source-basis contrasts for finite persistent DAG worlds.

A source-bearing paired contrast changes information relative to restoration:
its known exogenous source vector excites paths even without local faults.
No physical acquisition, live intervention, prediction of deployment validity,
or causal certification. All physical contracts require external qualification.
"""
from dataclasses import asdict, dataclass
from fractions import Fraction
from functools import lru_cache
import hashlib
from itertools import product
import json
import math

from .genesis26_graph_evidence import (
    Plan, Response, _ancestors, _consistent_mask, _int, _name, _range,
    _scope, plan_hash, project_graph_evidence,
)
from .genesis28_regime_support import _topological


@dataclass(frozen=True, slots=True)
class BasisProbe:
    id: str
    source: str
    amplitude: int
    endpoint: str
    block: str
    loading: int
    error: int
    cost: int = 1
    cuts: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class BasisPlan:
    restoration: Plan
    gains: tuple[int, ...]
    strengths: tuple[int, ...]
    probes: tuple[BasisProbe, ...]


@dataclass(frozen=True, slots=True)
class Decision:
    status: str
    supports: tuple = ()
    graph_ids: tuple = ()
    pairs: tuple = ()
    next_read: str | None = None
    branch_policy: tuple[tuple[int | None, str | None], ...] = ()
    worst_labels: int | None = None
    cost: int | None = None
    assignments: int = 0
    causal_certified: bool = False


class _Limit(Exception):
    pass


def basis_hash(plan):
    if type(plan) is not BasisPlan:
        raise ValueError("invalid source-basis profile")
    p = plan.restoration
    plan_hash(p)
    for grid in (plan.gains, plan.strengths):
        if (type(grid) is not tuple or not 1 <= len(grid) <= 6
                or any(not _int(x, -8, 8) or x == 0 for x in grid)
                or len(set(grid)) != len(grid)):
            raise ValueError("invalid externally calibrated structural grid")
    if type(plan.probes) is not tuple or not 1 <= len(plan.probes) <= 48:
        raise ValueError("invalid calibrated probe menu")
    ids = {d.id for d in p.designs}
    blocks = {key for key, _, _ in p.blocks}
    for d in plan.probes:
        if (type(d) is not BasisProbe or not _name(d.id) or d.id in ids
                or d.source not in p.nodes or d.endpoint not in p.nodes
                or d.block not in blocks or not _int(d.amplitude, -8, 8)
                or d.amplitude == 0 or not _int(d.loading, -16, 16)
                or not _int(d.error, 0, 10**6) or not _int(d.cost, 1, 100)
                or type(d.cuts) is not tuple or len(d.cuts) > 64
                or not all(_int(c, -10**8, 10**8) for c in d.cuts)
                or tuple(sorted(set(d.cuts))) != d.cuts):
            raise ValueError("invalid known exogenous contrast")
        ids.add(d.id)
    return hashlib.sha256(json.dumps(asdict(plan), sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def _bits(mask):
    while mask:
        bit = mask & -mask
        yield bit.bit_length() - 1
        mask ^= bit


def evaluate_basis(*, plan, pinned_hash, responses, now, consumed_challenges,
                   authenticated_inputs, grounded_family, grounded_restoration, grounded_bounds,
                   grounded_persistence, grounded_source_contrast, budget=0, reads=2,
                   target="joint", menu="combined", assignment_limit=100_000,
                   world_limit=10_000, work_limit=2_000_000):
    """Projection and exact two-step minimax on one or both admitted menus.

    In a paired source probe, the known independently calibrated single-node
    excitation is added to all active local contrasts. All readings share the
    same structural gains and active shift magnitudes; nuisance is common to
    readings within each specified block. Exact integer error bounds may
    overlap. The restoration-only menu is the equal scalar-read-budget arm;
    source probes explicitly also require an extra synthetic excitation action.
    A one-step call followed by a new one-step call is the greedy comparator.
    """
    def reject(status):
        return Decision(status)
    if grounded_persistence is not True or grounded_source_contrast is not True:
        return reject("unsupported_external_basis_contract")
    if (target not in ("graph", "support", "joint") or menu not in ("restoration", "combined")
            or not _int(budget, 0, 100) or not _int(reads, 0, 2)
            or not _int(assignment_limit, 1, 100_000) or not _int(world_limit, 1, 10_000)
            or not _int(work_limit, 1, 2_000_000)):
        return reject("invalid_basis_limits")
    try:
        if basis_hash(plan) != pinned_hash:
            return reject("unbound_basis_profile")
    except (ValueError, TypeError):
        return reject("invalid_basis_profile")
    p = plan.restoration
    if len(p.nodes) > 8 or any(len(g) > 10 for g in p.graphs):
        return reject("outside_bounded_linear_profile")
    designs = {d.id: d for d in (*p.designs, *plan.probes)}
    windows = {key: (a, z) for key, a, z in p.blocks}
    blocks = {key: i for i, key in enumerate(windows)}
    if type(responses) is not tuple or len(responses) > len(designs):
        return reject("invalid_basis_readout_panel")
    measured = {}
    receipts = set()
    for r in responses:
        if (type(r) is not Response or r.scope != _scope(p) or r.basis != p.basis
                or not _name(r.receipt_id) or r.receipt_id in receipts
                or not _name(r.read_id) or r.read_id not in designs or r.read_id in measured
                or not _int(r.lower, -10**9, 10**9) or not _int(r.upper, -10**9, 10**9)
                or r.lower > r.upper or not _int(r.captured)
                or not windows[designs[r.read_id].block][0] <= r.captured <= windows[designs[r.read_id].block][1]):
            return reject("scope_receipt_or_time_mismatch")
        receipts.add(r.receipt_id)
        measured[r.read_id] = (r.lower, r.upper)
    base = project_graph_evidence(plan=p, pinned_plan_hash=plan_hash(p),
              responses=tuple(r for r in responses if type(designs[r.read_id]) is not BasisProbe), now=now,
              consumed_challenges=consumed_challenges, authenticated_inputs=authenticated_inputs,
              grounded_family=grounded_family, grounded_restoration=grounded_restoration,
              grounded_bounds=grounded_bounds, budget=0, work_limit=work_limit)
    if not base.status.startswith("model_conditional"):
        return reject(base.status)
    keys = tuple(sorted(d.id for d in designs.values() if d.id not in measured and d.cuts
                  and d.cost <= budget and (menu == "combined" or type(d) is not BasisProbe)))
    upper = sum(len(plan.gains)**len(p.graphs[g])*sum(len(plan.strengths)**len(s) for s in base.supports)
                for g in base.compatible_graphs)
    if upper > assignment_limit:
        return reject("basis_assignments_incomplete")
    full = (1 << (2*p.nuisance_bound + 1)) - 1
    survivors = []
    examined = 0
    work = 0

    def charge(n=1):
        nonlocal work
        work += n
        if work > work_limit:
            raise _Limit

    def propagate(order, parents, gains, inputs):
        result = {}
        for v in order:
            result[v] = inputs.get(v, 0) + sum(gains[i]*result[u] for u, i in parents[v])
        return result

    try:
        for g in base.compatible_graphs:
            graph = p.graphs[g]
            order, parents = _topological(p.nodes, graph)
            ancestors = _ancestors(p.nodes, graph)
            for gains in product(plan.gains, repeat=len(graph)):
                # A source excitation is independent of the hidden support.
                transfer = {x: propagate(order, parents, gains, {x: 1}) for x in p.nodes}
                for s in base.supports:
                    for amounts in product(plan.strengths, repeat=len(s)):
                        examined += 1
                        charge()
                        shifts = dict(zip(s, amounts, strict=True))
                        predicted = {}
                        for d in p.designs:
                            signal = sum(shifts[x]*transfer[x][d.endpoint] for x in d.restored if x in shifts)
                            lo, hi = _range(d, bool(set(s).intersection(d.restored, ancestors[d.endpoint])))
                            charge()
                            if not lo <= signal <= hi:
                                break
                            predicted[d.id] = signal
                        else:
                            for d in plan.probes:
                                predicted[d.id] = (sum(a*transfer[x][d.endpoint] for x, a in shifts.items())
                                                   + d.amplitude*transfer[d.source][d.endpoint])
                                charge()
                            masks = [full]*len(blocks)
                            for key, band in measured.items():
                                d = designs[key]
                                i = blocks[d.block]
                                charge(masks[i].bit_count())
                                z = predicted[key]
                                masks[i] = _consistent_mask(d, band, (z, z), p.nuisance_bound, masks[i])
                                if not masks[i]:
                                    break
                            else:
                                survivors.append((g, s, predicted, tuple(masks)))
    except _Limit:
        return reject("basis_projection_incomplete")
    if not survivors:
        return reject("basis_model_contradicted")
    pairs = tuple(sorted({(g, s) for g, s, _, _ in survivors}))
    graphs = tuple(sorted({g for g, _ in pairs}))
    supports = tuple(sorted({s for _, s in pairs}))
    labels = graphs if target == "graph" else supports if target == "support" else pairs

    def result(status, key=None, policy=(), worst=None, cost=None):
        return Decision(status, supports, graphs, pairs, key, policy, worst, cost, examined, False)

    if len(labels) == 1 or not reads or not keys:
        return result("model_conditional", worst=len(labels), cost=0)
    signatures = set()
    n_worlds = 0
    try:
        for g, s, predicted, masks in survivors:
            label = g if target == "graph" else s if target == "support" else (g, s)
            for nuisance in product(*[tuple(_bits(mask)) for mask in masks]):
                n_worlds += 1
                charge()
                if n_worlds > world_limit:
                    raise _Limit
                signature = []
                for key in keys:
                    d = designs[key]
                    z = predicted[key]
                    point = 1 << nuisance[blocks[d.block]]
                    ends = (-math.inf, *d.cuts, math.inf)
                    mask = 0
                    for i, (lo, hi) in enumerate(zip(ends[:-1], ends[1:], strict=True)):
                        charge()
                        if _consistent_mask(d, (lo+1, hi), (z,z), p.nuisance_bound, point):
                            mask |= 1 << i
                    signature.append(mask)
                signatures.add((label, tuple(signature)))
        worlds = tuple(sorted(signatures))
        universe = (1 << len(worlds)) - 1
        label_masks = {}
        for i, (label, _) in enumerate(worlds):
            label_masks[label] = label_masks.get(label, 0) | (1 << i)
        bins = []
        for j, key in enumerate(keys):
            d = designs[key]
            masks = [0]*(len(d.cuts)+1)
            for i, (_, signature) in enumerate(worlds):
                for k in _bits(signature[j]):
                    masks[k] |= 1 << i
                    charge()
            bins.append(tuple((mask, d.cuts[k] if k < len(d.cuts) else None)
                              for k, mask in enumerate(masks) if mask))

        @lru_cache(maxsize=16_384)
        def solve(state, available, left, money):
            charge()
            n = sum(bool(state & mask) for mask in label_masks.values())
            best = (n, Fraction(n), 0, "", ())
            if not left or n == 1:
                return best
            for j in available:
                d = designs[keys[j]]
                if d.cost > money:
                    continue
                parts = tuple((mask & state, end) for mask, end in bins[j] if mask & state)
                charge(len(bins[j]))
                if all(child == state for child, _ in parts):
                    continue
                rest = tuple(k for k in available if k != j)
                children = tuple((end, solve(x, rest, left-1, money-d.cost)) for x, end in parts)
                option = (max(v[0] for _, v in children),
                          sum((v[1] for _,v in children), Fraction()) / len(children),
                          d.cost + max(v[2] for _,v in children), keys[j],
                          tuple((end, v[3] or None) for end,v in children))
                if option[:4] < best[:4]:
                    best = option
            return best
        chosen = solve(universe, tuple(range(len(keys))), reads, budget)
    except _Limit:
        return result("planning_incomplete")
    return result("model_conditional", chosen[3] or None, chosen[4], chosen[0], chosen[2])
