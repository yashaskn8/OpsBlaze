"""Genesis XIV unit tests covering topology inference, extended SCM, robust adaptive
evidence acquisition, invariant domain ranking, and hierarchical concept-shift calibration.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
from scipy.special import expit

from backend.investigator.adaptive_robust import run_robust_adaptive_investigation
from backend.investigator.calibration import compute_calibration_metrics, fit_concept_shift_calibrator
from backend.investigator.domain_ranker import (
    extract_invariant_component_features,
    fit_adaptive_invariant_ensemble,
    fit_plackett_luce,
)
from backend.investigator.evidence_model import build_evidence_record
from backend.investigator.scm_solver import localize_scm
from backend.investigator.topology_inference import _is_acyclic, infer_topology_hypotheses


def test_topology_inference_recovers_missing_edge_without_cycles() -> None:
    rng = np.random.default_rng(1401)
    n = 360
    x = rng.normal(size=(n, 4))
    x[:, 1] += 0.85 * x[:, 0]
    x[:, 2] += 0.80 * x[:, 1]
    x[:, 3] += 0.75 * x[:, 2]
    obs = rng.normal(size=(32, 4))
    obs[:, 0] += 4.5
    obs[:, 1] += 0.85 * obs[:, 0]
    obs[:, 2] += 0.80 * obs[:, 1]
    obs[:, 3] += 0.75 * obs[:, 2]

    # Omit 1 -> 2 while keeping 0 -> 1 and 2 -> 3.
    hyp = infer_topology_hypotheses(x, obs, [(0, 1), (2, 3)])
    assert (1, 2) in hyp.selected_edges
    assert (1, 2) in hyp.added_edges
    assert hyp.graph_hypothesis in {"augmented", "augmented_and_reoriented"}
    assert _is_acyclic(4, set(hyp.selected_edges))
    summary = hyp.to_summary()
    assert summary["declared_edge_count"] == 2
    assert summary["selected_edge_count"] >= 3


def test_topology_inference_preserves_clean_dag_and_zero_false_reorient() -> None:
    rng = np.random.default_rng(1402)
    n = 360
    x = rng.normal(size=(n, 5))
    edges = [(0, 1), (1, 2), (2, 3), (0, 4)]
    for u, v in edges:
        x[:, v] += 0.7 * x[:, u]
    obs = rng.normal(size=(28, 5))
    obs[:, 0] += 8.0  # Extreme single-root shift must NOT falsely flip true declared edges!
    for u, v in edges:
        obs[:, v] += 0.7 * obs[:, u]

    hyp = infer_topology_hypotheses(x, obs, edges)
    assert hyp.reoriented_edges == ()
    assert set(edges).issubset(set(hyp.selected_edges))
    assert hyp.added_edges == ()
    assert _is_acyclic(5, set(hyp.selected_edges))


def test_topology_inference_flips_reversed_edge_when_invariance_restored() -> None:
    rng = np.random.default_rng(1403)
    n = 360
    x = rng.normal(size=(n, 2))
    x[:, 1] += 0.8 * x[:, 0]
    obs = rng.normal(size=(36, 2))
    obs[:, 0] += 5.0
    obs[:, 1] += 0.8 * obs[:, 0]

    # Declare the WRONG reversed edge (1 -> 0).
    hyp = infer_topology_hypotheses(x, obs, [(1, 0)])
    assert (0, 1) in hyp.selected_edges
    assert (0, 1) in hyp.reoriented_edges
    assert hyp.graph_hypothesis == "reoriented"


def test_scm_solver_g14_flags_and_shared_driver_safety() -> None:
    rng = np.random.default_rng(1404)

    def draw(n: int, shift: np.ndarray | None = None, latent: bool = False) -> np.ndarray:
        x = rng.normal(size=(n, 4))
        if shift is not None:
            x += shift
            if latent:
                x += rng.normal(size=(n, 1)) * shift * 0.30
        x[:, 1] += 0.75 * x[:, 0]
        x[:, 2] += 0.75 * np.maximum(x[:, 1], 0.25 * x[:, 1])  # Asymmetric hinge child!
        x[:, 3] += 0.70 * (2.0 * x[:, 0] / (1.0 + np.abs(x[:, 0])))  # Softsign child!
        return x

    fit = draw(320)
    cal = np.stack([draw(28) for _ in range(39)])
    decl_edges = [(0, 1), (0, 3)]  # Missing (1, 2)
    eff = np.array([3.5, 0.0, 0.0, 0.0])
    obs = draw(28, eff)
    res = localize_scm(
        fit, cal, obs, decl_edges,
        mode="bma_student_t", alpha=0.025,
        suppress_confounded_roots=True, partial_identification=True,
        discover_topology=True, extended_bases=True, empirical_restoration_gates=True,
    )
    # Genesis XV: G14 previously passed by adding a spurious shortcut (0, 2); G15 CPDAG
    # recovers the exact missing edge (1, 2) and matches the oracle true DAG localization.
    oracle_res = localize_scm(
        fit, cal, obs, [(0, 1), (0, 3), (1, 2)],
        mode="bma_student_t", alpha=0.025,
        suppress_confounded_roots=True, partial_identification=True,
        discover_topology=False, extended_bases=True, empirical_restoration_gates=True,
    )
    assert res.topology_uncertainty is not None
    assert res.topology_uncertainty["added_edges"] == [[1, 2]]
    assert res.localized_nodes == oracle_res.localized_nodes
    assert 0 in res.localized_nodes
    assert res.graph_hypothesis in {"augmented", "augmented_and_reoriented"}

    # Shared noisy latent driver on (0, 2) MUST NEVER certify independent roots!
    eff_sh = np.array([3.2, 0.0, 3.2, 0.0])
    obs_sh = draw(28, eff_sh, latent=True)
    res_sh = localize_scm(
        fit, cal, obs_sh, [(0, 1), (1, 2), (0, 3)],
        mode="bma_student_t", alpha=0.025,
        suppress_confounded_roots=True, partial_identification=True,
        discover_topology=True, extended_bases=True, empirical_restoration_gates=True,
    )
    assert not res_sh.independent_certified


def test_adaptive_robust_respects_budget_and_withholds_unverified_health_hints() -> None:
    now = datetime(2026, 12, 31, 12, 0, 0, tzinfo=UTC)

    def rec(kind: str, svc: str, eid: str, avail: str = "OBSERVED", **payload: object):
        return build_evidence_record(
            source_kind=kind, source_id=kind, target_service=svc, evidence_id=eid,  # type: ignore[arg-type]
            availability=avail, observed_at=now - timedelta(seconds=2), ingested_at=now, payload=payload,  # type: ignore[arg-type]
        )

    menu = {
        "service_health": [
            rec("service_health", "gw", "h0", healthy=False, status_code=502),
            rec("service_health", "svc-a", "h1", healthy=False, status_code=503, body_fields={"error": "config mismatch"}),
            rec("service_health", "svc-b", "h2", healthy=False, status_code=503, body_fields={"database": "contended"}),
        ],
        "service_dependencies": [rec("service_dependencies", "gw", "d0", edges=[["gw", "svc-a"], ["gw", "svc-b"]])],
        "deployment_config_change": [rec("deployment_config_change", "svc-a", "c0", avail="UNAVAILABLE")],
        "postgresql_observation": [rec("postgresql_observation", "svc-b", "p0", reachable=True, ungranted_locks=5)],
        "resource_queue_metrics": [rec("resource_queue_metrics", "ok", "q0", saturated=False)],
        "application_logs": [rec("application_logs", "ok", "l0", total_lines=80, error_count=0, error_ratio=0.0, error_categories={})],
    }
    costs = {
        "service_health": 1, "service_dependencies": 1,
        "deployment_config_change": 2, "postgresql_observation": 2,
        "resource_queue_metrics": 3, "application_logs": 3,
    }
    out = run_robust_adaptive_investigation(
        available_probes=menu, probe_costs=costs, max_probes=4, max_cost_units=9, now=now,
    )
    assert len(out["probed_kinds"]) <= 4
    assert out["probe_cost_units"] <= 9
    assert out["probe_cost_units"] == sum(costs[k] for k in out["probed_kinds"])
    assert "certifiable_root_causes" in out
    assert "unverified_services" in out
    if "deployment_config_change" in out["probed_kinds"]:
        assert "svc-a" in out["unverified_services"]
        assert all(rc["service"] != "svc-a" for rc in out["certifiable_root_causes"])
    assert any(rc["service"] == "svc-b" and rc["fault_class"] == "database_contention" for rc in out["certifiable_root_causes"])

    # Clean early-return path must preserve identical output schema keys.
    clean = run_robust_adaptive_investigation(
        available_probes={"service_health": [rec("service_health", "gw", "hc", healthy=True, status_code=200)]},
        probe_costs=costs, max_probes=4, max_cost_units=9, now=now,
    )
    assert clean["certifiable_root_causes"] == ()
    assert clean["unverified_services"] == ()
    assert clean["probe_cost_units"] == 1


def test_domain_ranker_component_rename_invariance_and_pl_fit() -> None:
    rng = np.random.default_rng(1405)

    def make_incident(names: list[str], root_idx: int):
        w = {}
        for idx, s in enumerate(names):
            pre = rng.normal(0.0, 1.0, 20)
            post = rng.normal(0.0, 1.0, 10)
            if idx == root_idx:
                post += 5.0
            w[(s, "cpu")] = (pre, post)
            w[(s, "mem")] = (rng.normal(0.0, 1.0, 20), rng.normal(0.0, 1.0, 10))
        return w

    inc = make_incident(["alpha", "beta", "gamma"], 1)
    rename = {"alpha": "z-99", "beta": "x-01", "gamma": "y-42"}
    inc_renamed = {(rename[s], k): v for (s, k), v in inc.items()}
    f1 = extract_invariant_component_features(inc)
    f2 = extract_invariant_component_features(inc_renamed)
    np.testing.assert_allclose(f1["beta"], f2["x-01"], atol=1e-12)

    examples = [
        (extract_invariant_component_features(make_incident(["a", "b", "c"], i % 3)), ["a", "b", "c"][i % 3])
        for i in range(12)
    ]
    model = fit_plackett_luce(examples)
    test_f = extract_invariant_component_features(make_incident(["u", "v", "w"], 2))
    order = model.score_incident(test_f)
    probs = model.predict_probs(test_f)
    assert order[0] == "w"
    assert abs(sum(probs.values()) - 1.0) < 1e-9


def test_hierarchical_concept_calibrator_identifiability_and_nonlinear_recovery() -> None:
    rng = np.random.default_rng(1406)
    x = rng.normal(0.0, 1.8, 800)
    y = rng.binomial(1, expit(1.2 * x))
    z = rng.normal(0.0, 1.8, 1200)
    ans = rng.binomial(1, expit(1.2 * z + 1.5 * np.cos(1.5 * z)))

    cal0 = fit_concept_shift_calibrator(x, y, z[:0], ans[:0])
    assert not cal0.identifiable

    cal200 = fit_concept_shift_calibrator(x, y, z[:200], ans[:200])
    assert cal200.identifiable
    ece0 = compute_calibration_metrics(cal0.predict_array(z[200:]).tolist(), ans[200:].tolist())["ece"]
    ece200 = compute_calibration_metrics(cal200.predict_array(z[200:]).tolist(), ans[200:].tolist())["ece"]
    assert ece200 < ece0 * 0.5


def test_adaptive_invariant_ensemble_logo_cv_and_rename_invariance() -> None:
    rng = np.random.default_rng(1407)

    def make_incident(names: list[str], root_idx: int):
        w = {}
        for idx, s in enumerate(names):
            pre = rng.normal(0.0, 1.0, 20)
            post = rng.normal(0.0, 1.0, 10)
            if idx == root_idx:
                post += 4.5
            w[(s, "cpu")] = (pre, post)
            w[(s, "socket")] = (rng.normal(0.0, 1.0, 20), rng.normal(0.0, 1.0, 10) + (3.0 if idx == root_idx else 0.0))
        return w

    examples = [
        (extract_invariant_component_features(make_incident(["a", "b", "c"], i % 3)), ["a", "b", "c"][i % 3], f"env{i % 2}")
        for i in range(16)
    ]
    model = fit_adaptive_invariant_ensemble(examples, n_jobs=1, seed=14)
    assert model.cv_nll
    assert abs(sum(model.base_weights.values()) - 1.0) < 1e-3

    inc = make_incident(["svc-1", "svc-2", "svc-3"], 2)
    rename = {"svc-1": "z9", "svc-2": "m4", "svc-3": "a1"}
    inc_r = {(rename[s], k): v for (s, k), v in inc.items()}
    p1 = model.predict(extract_invariant_component_features(inc))
    p2 = model.predict(extract_invariant_component_features(inc_r))
    assert p1.order[0] == "svc-3"
    assert p2.order[0] == "a1"
    assert abs(sum(p1.probabilities.values()) - 1.0) < 1e-9
    assert 0.0 <= p1.epistemic_entropy <= 1.0
    assert 0.0 <= p1.expert_disagreement <= 1.0

