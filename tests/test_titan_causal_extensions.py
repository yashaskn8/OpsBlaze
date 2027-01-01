"""Regression tests for Titan Final Assurance causal & backend extensions."""

from __future__ import annotations

import random

import numpy as np
import pytest

from scripts.genesis26_graph_evidence import Response
from scripts.genesis29_resolution_acquisition import plan as g29_plan
from scripts.genesis32_source_basis import BasisProbe, basis_hash
from scripts.genesis32_source_basis_lab import calc, evaluate, profile
from scripts.target_recovery_causal_resource import plan as eff_plan
from scripts.target_recovery_causal_temporal import joint_sparse_hypotheses as ref_temporal
from scripts.target_recovery_temporal_check import GROUPS, sample
from scripts.titan_causal_basis_guard import evaluate_basis_guarded
from scripts.titan_resource_pareto import plan_for_objectives
from scripts.titan_temporal_fast import joint_sparse_hypotheses as fast_temporal
from tests.test_target_recovery_causal_resource import _profile


def test_fast_temporal_matches_reference_exact_graphs_and_scores():
    rng = np.random.default_rng(20270117)
    for group in GROUPS:
        kw, _ = sample(rng, group)
        ref = ref_temporal(**kw)
        fast = fast_temporal(**kw)
        assert fast.status == ref.status
        assert fast.edge_lags == ref.edge_lags
        if ref.scores and fast.scores:
            assert abs(fast.scores[-1][0] - ref.scores[-1][0]) < 1e-8


def test_sham_excitation_guard_withholds_unfalsified_zero_excitation_singletons():
    rng = random.Random(32944)
    p = profile(False)
    m = p.restoration
    designs = {d.id: d for d in (*m.designs, *p.probes)}
    wrong_raw = wrong_guarded = caught = 0
    for _ in range(12):
        g = rng.randrange(len(m.graphs))
        s = tuple(sorted(rng.sample(m.candidates, rng.choice((0, 1, 1, 2)))))
        shifts = {x: rng.choice(p.strengths) for x in s}
        nuisance = rng.randint(-1, 1)
        bank = {}
        for d in designs.values():
            inputs = (
                {x: a for x, a in shifts.items() if x in d.restored}
                if not isinstance(d, BasisProbe)
                else dict(shifts)
            )
            value = calc(m.graphs[g], inputs, d.endpoint) + d.loading * nuisance + rng.randint(-d.error, d.error)
            lo = max((x + 1 for x in d.cuts if x < value), default=-100)
            hi = min((x for x in d.cuts if value <= x), default=100)
            bank[d.id] = Response((m.tenant, m.experiment, m.epoch, m.challenge), m.basis, d.id, "r-" + d.id, 105, lo, hi)
        rows = [bank["pre"]]
        q = evaluate(p, rows, "graph", "combined")
        if q.next_read:
            first = bank[q.next_read]
            rows.append(first)
            k = next((x for x in designs[q.next_read].cuts if first.lower <= x), None)
            second = dict(q.branch_policy).get(k)
            if second:
                rows.append(bank[second])
        gd = evaluate_basis_guarded(
            plan=p,
            pinned_hash=basis_hash(p),
            responses=tuple(rows),
            now=120,
            consumed_challenges=frozenset(),
            authenticated_inputs=True,
            grounded_family=True,
            grounded_restoration=True,
            grounded_bounds=True,
            grounded_persistence=True,
            grounded_source_contrast=True,
            budget=0,
            reads=0,
            target="graph",
            menu="combined",
        )
        assert gd.causal_certified is False
        wrong_raw += int(len(gd.decision.graph_ids) == 1 and gd.decision.graph_ids != (g,))
        wrong_guarded += int(len(gd.guarded_graph_ids) == 1 and gd.guarded_graph_ids != (g,))
        caught += int(gd.status == "sham_excitation_unfalsified")
    assert wrong_raw > 0
    assert wrong_guarded == 0
    assert caught == 12


def test_resource_pareto_matches_g29_and_dominates_effect_only_pruning():
    kw = _profile()
    full_g29 = g29_plan(**kw)["optimal"]
    eff_only = eff_plan(**kw)["optimal"]
    p_all = plan_for_objectives(**kw, objectives=("effect", "exposure", "origin"))["optimal"]
    p_eff = plan_for_objectives(**kw, objectives=("effect",))["optimal"]
    assert p_all["profile_read_sum"] == full_g29["profile_read_sum"]
    assert p_all["resolved_origin_profiles"] == full_g29["resolved_origin_profiles"]
    assert p_all["resolved_exposure_profiles"] == full_g29["resolved_exposure_profiles"]
    assert p_eff["resolved_effect_profiles"] == eff_only["resolved_effect_profiles"]
    assert p_eff["profile_read_sum"] <= eff_only["profile_read_sum"]
    with pytest.raises(ValueError, match="objectives"):
        plan_for_objectives(**kw, objectives=())
    with pytest.raises(ValueError, match="objectives"):
        plan_for_objectives(**kw, objectives=("effect", "effect"))
