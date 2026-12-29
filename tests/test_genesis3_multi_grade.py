"""Grader checks use seeds outside the held roster."""

import numpy as np
import pytest

from scripts.genesis3_multi_grade import (
    PLAN,
    baseline,
    cases,
    counts,
    decide,
    run,
    summarize,
)


@pytest.mark.parametrize("family", PLAN["families"])
def test_same_reference_distinct_interventions_and_graphs(family):
    rows = list(cases(family, np.random.default_rng(82)))
    assert [len(row[-1]) for row in rows] == [0, 1, 2, 1, 2, 2]
    first_fit, first_cal, normal, first_graphs, _ = rows[0]
    assert first_fit.shape == (512, 8) and first_cal.shape == (39, 24, 8)
    assert len(first_graphs) == 1 + (family == "near_reverse")
    for fit, cal, obs, graphs, truth in rows[1:]:
        assert fit is first_fit and cal is first_cal and graphs == first_graphs
        assert not np.shares_memory(obs, normal)
        changed = set(np.flatnonzero((obs != normal).any(axis=0)))
        assert truth <= changed
        assert all(child in changed for parent, child in graphs[0] if parent in truth)


def test_rank_ties_and_graph_intersection():
    panel = np.ones((2, 40, 3))
    panel[:, -1, 0] = 3
    panel[1, -1, 1] = 4
    assert decide(panel) == ({0}, {1})
    panel[0, :2, 2] = 4
    assert decide(panel) == (set(), set())


def test_conditional_baselines_distinguish_transmitted_shift():
    rng = np.random.default_rng(831)
    a = rng.normal(size=(512 + 40 * 24, 2))
    a[:, 1] += 2 * a[:, 0]
    a[-24:] += [5, 10]
    inputs = a[:512], a[512:-24].reshape(39, 24, 2), a[-24:], (((0, 1),),)
    assert baseline(*inputs, "marginal")[0] == {0, 1}
    for method in ("conditional", "likelihood"):
        assert baseline(*inputs, method)[0] == {0}


def test_ambiguity_never_rescues_a_miss_or_excludes_a_denominator():
    rows = np.array([counts({1, 3}, {1, 4}, {3}), counts(set(), set(), set())])
    out = summarize(rows)
    assert out["exact"] == out["micro_f1"] == out["family_error"] == 0.5
    assert out["ambiguous_trials"] == 1 and out["n"] == 2
    assert summarize(rows[1:])["micro_f1"] is None


def test_every_method_scores_every_arm_and_two_fault_case(monkeypatch):
    monkeypatch.setitem(PLAN, "seed", 911)
    monkeypatch.setitem(PLAN, "replicates", 1)
    result = run()
    for method, costs in result["costs"].items():
        scores = result["scores"]
        assert costs["calls"] == scores["all"][method]["n"] == 36
        assert scores["two"][method]["n"] == 18
        assert scores["two"][method]["tp"] + scores["two"][method]["fn"] == 36
        assert scores["null"][method]["tp"] == scores["null"][method]["fn"] == 0
        assert all(
            scores[key][method]["n"] == 6 for key in PLAN["families"] + PLAN["arms"]
        )
    for method, metrics in result["paired_95"]["two"].items():
        for metric, endpoints in metrics.items():
            group = result["scores"]["two"]
            assert endpoints == pytest.approx(
                [group["candidate"][metric] - group[method][metric]] * 2
            )
