"""Non-invasive sham-excitation falsification guard for source-basis contrasts.

Preserves `genesis32_source_basis.py` unchanged (its SHA-256 is pinned in
historical receipts). Given the same observed responses, checks whether the
zero-excitation null model (every `BasisProbe` treated as amplitude=0, keeping
all restoration designs, gains, strengths, and nuisance bounds identical) is
ALSO consistent with every observed readout.

An active response panel that does not falsify zero excitation cannot prove
that the declared exogenous stimulus actually occurred. This does NOT certify
causality or authenticate physical actuators; it only exposes sham-compatible
panels that would otherwise collapse to false singleton graphs.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import product

from scripts.genesis26_graph_evidence import (
    Response,
    _ancestors,
    _consistent_mask,
    _range,
    _scope,
    plan_hash,
    project_graph_evidence,
)
from scripts.genesis28_regime_support import _topological
from scripts.genesis32_source_basis import BasisPlan, Decision, basis_hash, evaluate_basis


@dataclass(frozen=True, slots=True)
class GuardedBasisDecision:
    decision: Decision
    observed_basis_probes: int
    sham_null_consistent: bool | None
    sham_falsified: bool | None
    status: str
    guarded_graph_ids: tuple
    guarded_supports: tuple
    guarded_pairs: tuple
    causal_certified: bool = False


def _sham_null_consistent(
    plan: BasisPlan,
    responses: tuple[Response, ...],
    *,
    now: int,
    consumed_challenges: frozenset,
    authenticated_inputs: bool,
    grounded_family: bool,
    grounded_restoration: bool,
    grounded_bounds: bool,
    assignment_limit: int = 100_000,
    work_limit: int = 2_000_000,
) -> tuple[bool | None, str]:
    """Return True if zero-excitation null explains all responses, False if falsified, None if incomplete."""
    p = plan.restoration
    probe_map = {d.id: d for d in plan.probes}
    measured_probes = [r for r in responses if r.read_id in probe_map]
    if not measured_probes:
        return None, "no_basis_probes_observed"

    base = project_graph_evidence(
        plan=p,
        pinned_plan_hash=plan_hash(p),
        responses=tuple(r for r in responses if r.read_id not in probe_map),
        now=now,
        consumed_challenges=consumed_challenges,
        authenticated_inputs=authenticated_inputs,
        grounded_family=grounded_family,
        grounded_restoration=grounded_restoration,
        grounded_bounds=grounded_bounds,
        budget=0,
        work_limit=work_limit,
    )
    if not base.status.startswith("model_conditional"):
        return False, "base_restoration_inconsistent"

    upper = sum(
        len(plan.gains) ** len(p.graphs[g])
        * sum(len(plan.strengths) ** len(s) for s in base.supports)
        for g in base.compatible_graphs
    )
    if upper > assignment_limit:
        return None, "sham_check_assignments_incomplete"

    windows = {key: (a, z) for key, a, z in p.blocks}
    blocks = {key: i for i, key in enumerate(windows)}
    designs = {d.id: d for d in (*p.designs, *plan.probes)}
    measured = {r.read_id: (r.lower, r.upper) for r in responses}
    full = (1 << (2 * p.nuisance_bound + 1)) - 1
    work = 0

    def propagate(order, parents, gains, inputs):
        out = {}
        for v in order:
            out[v] = inputs.get(v, 0) + sum(gains[i] * out[u] for u, i in parents[v])
        return out

    for g in base.compatible_graphs:
        graph = p.graphs[g]
        order, parents = _topological(p.nodes, graph)
        ancestors = _ancestors(p.nodes, graph)
        for gains in product(plan.gains, repeat=len(graph)):
            transfer = {x: propagate(order, parents, gains, {x: 1}) for x in p.nodes}
            for s in base.supports:
                for amounts in product(plan.strengths, repeat=len(s)):
                    work += 1
                    if work > work_limit:
                        return None, "sham_check_work_incomplete"
                    shifts = dict(zip(s, amounts, strict=True))
                    predicted = {}
                    ok = True
                    for d in p.designs:
                        signal = sum(
                            shifts[x] * transfer[x][d.endpoint]
                            for x in d.restored
                            if x in shifts
                        )
                        lo, hi = _range(
                            d, bool(set(s).intersection(d.restored, ancestors[d.endpoint]))
                        )
                        if not lo <= signal <= hi:
                            ok = False
                            break
                        predicted[d.id] = signal
                    if not ok:
                        continue
                    # Zero-excitation null: omit d.amplitude * transfer[d.source][d.endpoint].
                    for d in plan.probes:
                        predicted[d.id] = sum(a * transfer[x][d.endpoint] for x, a in shifts.items())
                    masks = [full] * len(blocks)
                    for key, band in measured.items():
                        d = designs[key]
                        i = blocks[d.block]
                        z = predicted[key]
                        masks[i] = _consistent_mask(d, band, (z, z), p.nuisance_bound, masks[i])
                        if not masks[i]:
                            ok = False
                            break
                    if ok:
                        return True, "sham_null_consistent"
    return False, "sham_null_falsified"


def evaluate_basis_guarded(
    *,
    plan: BasisPlan,
    pinned_hash: str,
    responses: tuple[Response, ...],
    now: int,
    consumed_challenges: frozenset,
    authenticated_inputs: bool,
    grounded_family: bool,
    grounded_restoration: bool,
    grounded_bounds: bool,
    grounded_persistence: bool,
    grounded_source_contrast: bool,
    budget: int = 0,
    reads: int = 2,
    target: str = "joint",
    menu: str = "combined",
    assignment_limit: int = 100_000,
    world_limit: int = 10_000,
    work_limit: int = 2_000_000,
) -> GuardedBasisDecision:
    """Wrap `evaluate_basis` with explicit zero-excitation null falsification."""
    decision = evaluate_basis(
        plan=plan,
        pinned_hash=pinned_hash,
        responses=responses,
        now=now,
        consumed_challenges=consumed_challenges,
        authenticated_inputs=authenticated_inputs,
        grounded_family=grounded_family,
        grounded_restoration=grounded_restoration,
        grounded_bounds=grounded_bounds,
        grounded_persistence=grounded_persistence,
        grounded_source_contrast=grounded_source_contrast,
        budget=budget,
        reads=reads,
        target=target,
        menu=menu,
        assignment_limit=assignment_limit,
        world_limit=world_limit,
        work_limit=work_limit,
    )
    probe_ids = {d.id for d in plan.probes}
    n_probes = sum(1 for r in responses if r.read_id in probe_ids)
    if decision.status != "model_conditional" or n_probes == 0:
        return GuardedBasisDecision(
            decision=decision,
            observed_basis_probes=n_probes,
            sham_null_consistent=None,
            sham_falsified=None,
            status=decision.status,
            guarded_graph_ids=decision.graph_ids,
            guarded_supports=decision.supports,
            guarded_pairs=decision.pairs,
            causal_certified=False,
        )
    # Re-verify pinned hash and response scope via evaluate_basis above.
    if basis_hash(plan) != pinned_hash or any(r.scope != _scope(plan.restoration) for r in responses):
        return GuardedBasisDecision(
            decision=decision,
            observed_basis_probes=n_probes,
            sham_null_consistent=None,
            sham_falsified=None,
            status="unbound_basis_profile",
            guarded_graph_ids=(),
            guarded_supports=(),
            guarded_pairs=(),
            causal_certified=False,
        )
    null_ok, check_status = _sham_null_consistent(
        plan,
        responses,
        now=now,
        consumed_challenges=consumed_challenges,
        authenticated_inputs=authenticated_inputs,
        grounded_family=grounded_family,
        grounded_restoration=grounded_restoration,
        grounded_bounds=grounded_bounds,
        assignment_limit=assignment_limit,
        work_limit=work_limit,
    )
    if null_ok is True:
        # Null (zero excitation) also fits every observed readout. Refuse to
        # collapse to an apparently unique graph/support from unverified stimulus.
        return GuardedBasisDecision(
            decision=decision,
            observed_basis_probes=n_probes,
            sham_null_consistent=True,
            sham_falsified=False,
            status="sham_excitation_unfalsified",
            guarded_graph_ids=(),
            guarded_supports=(),
            guarded_pairs=(),
            causal_certified=False,
        )
    if null_ok is None:
        return GuardedBasisDecision(
            decision=decision,
            observed_basis_probes=n_probes,
            sham_null_consistent=None,
            sham_falsified=None,
            status=check_status,
            guarded_graph_ids=(),
            guarded_supports=(),
            guarded_pairs=(),
            causal_certified=False,
        )
    return GuardedBasisDecision(
        decision=decision,
        observed_basis_probes=n_probes,
        sham_null_consistent=False,
        sham_falsified=True,
        status=decision.status,
        guarded_graph_ids=decision.graph_ids,
        guarded_supports=decision.supports,
        guarded_pairs=decision.pairs,
        causal_certified=False,
    )
