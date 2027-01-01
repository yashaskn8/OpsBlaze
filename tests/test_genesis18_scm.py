"""Coverage bounds, ambiguous roots, and complete structural comparisons."""

from dataclasses import replace
from itertools import product

import numpy as np
import pytest

from backend.investigator import scm_solver as solver
from backend.investigator import topology_inference as topology


def test_chain_does_not_gain_a_collider_and_cap_is_witnessed():
    # Four undirected chain links give five admissible DAGs, not sixteen.
    chain = {(i, i + 1) for i in range(4)}
    graphs, truncated = topology._dag_extensions(5, set(), chain, chain, 5)
    assert not truncated and len(graphs) == 5
    short, truncated = topology._dag_extensions(5, set(), chain, chain, 4)
    assert truncated and short == graphs[:4]
    for graph in graphs:
        assert topology._is_acyclic(5, set(graph))
        assert len({v for _, v in graph}) == 4


def test_enumeration_handles_independent_orientation_combinations():
    pairs = {(0, 1), (2, 3), (4, 5)}
    graphs, truncated = topology._dag_extensions(6, set(), pairs, pairs, 8)
    expected = {
        tuple(sorted(edge[::step] for edge, step in zip(sorted(pairs), flips, strict=True)))
        for flips in product((-1, 1), repeat=3)
    }
    assert not truncated and set(graphs) == expected


def _result(monkeypatch, *, truncated=False, shift=4.0):
    rng = np.random.default_rng(1881)
    fit = rng.normal(size=(320, 3))
    fit[:, 1] += 0.9 * fit[:, 0]
    data = rng.normal(size=(40, 30, 3))
    data[-1, :, 0] += shift
    data[:, :, 1] += 0.9 * data[:, :, 0]
    hyp = topology.infer_topology_hypotheses(fit, None, [(0, 1)])
    graphs = (((0, 1),),) if truncated else (((0, 1),), ((1, 0),))
    fixed = replace(
        hyp, selected_edges=graphs[0], competing_graphs=graphs,
        graph_generation_truncated=truncated, cpdag_undirected=((0, 1),),
    )
    monkeypatch.setattr(topology, "infer_topology_hypotheses", lambda *a, **kw: fixed)
    return solver.localize_scm(
        fit, data[:-1], data[-1], [(0, 1)], mode="bma_student_t", alpha=0.025,
        suppress_confounded_roots=True, partial_identification=True, discover_topology=True,
    )


def test_unexamined_orientation_cannot_certify(monkeypatch):
    result = _result(monkeypatch, truncated=True)
    info = result.topology_uncertainty
    assert info["generated_complete"] and not info["invariance_complete"]
    assert result.localized_nodes == (0,) and result.selected == ()
    assert not result.independent_certified and not info["root_set_invariance_proven"]
    assert result.required_discriminating_evidence


def test_disagreement_removes_selected_roots(monkeypatch):
    result = _result(monkeypatch)
    info = result.topology_uncertainty
    assert info["invariance_complete"] and not info["graph_invariant_localized"]
    assert result.localized_nodes == (0,) and result.selected == ()
    assert result.root_count_estimate == 0


def test_null_also_checks_competitors(monkeypatch):
    result = _result(monkeypatch, shift=0)
    assert result.topology_uncertainty["generated_graphs_explored"] == 1


def test_invalid_competition_budget():
    for limit in (False, 0, -1, 9, 1.5):
        with pytest.raises(ValueError):
            topology.infer_topology_hypotheses(np.ones((40, 4)), None, [], max_competing_graphs=limit)


def test_fixed_covered_arrow_is_an_excluded_equivalent_orientation():
    pair = ((0, 1),)
    hyp = topology.TopologyHypothesis(
        pair, pair, (), (), (), (), {}, "declared", cpdag_directed=pair, competing_graphs=(pair,),
    )
    info = hyp.to_summary()
    assert info["admissible_graph_count_lower"] == info["admissible_graph_count_upper"] == 1
    assert not info["full_equivalence_class_coverage"]
    collider = ((0, 1), (2, 1))
    hyp = replace(hyp, cpdag_directed=collider, selected_edges=collider, competing_graphs=(collider,))
    assert hyp.to_summary()["full_equivalence_class_coverage"]


def test_even_length_medians_match_reference():
    rng = np.random.default_rng(1823)
    rows = rng.normal(size=(40, 24))
    np.testing.assert_allclose(solver._fast_median_axis1(rows), np.median(rows, axis=1))
    for x in rows:
        expected = np.median(x), 1.4826 * np.median(np.abs(x - np.median(x)))
        np.testing.assert_allclose(solver._fast_med_mad(x), expected)
        np.testing.assert_allclose(topology._fast_med_mad_t(x), expected)


def test_history_reuse_never_carries_incident_scores_across_calls():
    rng = np.random.default_rng(1885)
    fit = rng.normal(size=(240, 3))
    fit[:, 1] += fit[:, 0]
    cal = rng.normal(size=(39, 28, 3))
    cal[:, :, 1] += cal[:, :, 0]
    model = solver.fit_scm_models(fit, [])
    opts = {
        "mode": "bma_student_t", "partial_identification": True, "suppress_confounded_roots": True,
        "discover_topology": True,
    }
    for history, shift in ((fit, [4, 4, 0]), (fit, [0, 0, 4]), (fit[::-1], [0, 0, 0])):
        obs = cal[0] + shift
        cached = solver.localize_scm(history, cal, obs, [], fitted=model, **opts)
        direct = solver.localize_scm(history, cal, obs, [], **opts)
        assert cached.localized_nodes == direct.localized_nodes
        assert cached.selected == direct.selected
        np.testing.assert_allclose(cached.scores, direct.scores)
    assert 0 < len(model.normal_parent_models) <= 64


def test_unqualified_fit_and_orientation_are_explicit_opt_ins():
    rng = np.random.default_rng(1840)
    fit = rng.normal(size=(320, 4))
    fit[:, 1] += 0.9 * fit[:, 0]
    supplied = [(0, 1)]
    default = solver.fit_scm_models(fit, supplied, extended_bases=True)
    research = solver.fit_scm_models(fit, supplied, extended_bases=True, experimental_structure=True)
    assert {model.basis for model, _ in default.ensemble_models[1]} == {
        "linear", "tanh", "softsign", "hinge", "lag",
    }
    assert not default.experimental_structure and research.experimental_structure
    assert len(research.ensemble_models[1]) < 5
    cal = rng.normal(size=(39, 22, 4))
    with pytest.raises(ValueError, match="experimental"):
        solver.localize_scm(fit, cal, cal[0], supplied, fitted=research)
    assert topology.infer_topology_hypotheses(fit, None, [(1, 0)]).selected_edges == ((1, 0),)


def test_model_fitting_failure_never_counts_as_empirical_invariance(monkeypatch):
    def fail(*args, **kwargs):
        raise np.linalg.LinAlgError("singular competitor")

    monkeypatch.setattr(solver, "_refit_changed_nodes", fail)
    result = _result(monkeypatch)
    assert not result.topology_uncertainty["generated_complete"]
    assert not result.topology_uncertainty["graph_invariant_localized"]
    assert not result.topology_uncertainty["root_set_invariance_proven"]
    assert not result.selected
