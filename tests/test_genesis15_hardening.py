"""Genesis XV adversarial hardening, red-team regression, and algorithm verification tests."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np
import pytest

from backend.investigator import adaptive_robust as ar
from backend.investigator import causal_engine as ce
from backend.investigator.domain_ranker import (
    extract_invariant_component_features,
    fit_adaptive_invariant_ensemble,
    fit_evidence_conditioned_moe,
)
from backend.investigator.evidence_model import OperationalEvidenceRecord, build_evidence_record
from backend.investigator.multimodal_fusion import (
    TraceSpanInterval,
    fuse_multimodal_evidence,
    interval_union_self_durations,
)
from backend.investigator.topology_inference import infer_topology_hypotheses

NOW = datetime(2026, 12, 31, 12, 0, 0, tzinfo=timezone.utc)


def _rec(kind: str, svc: str, eid: str, *, availability: str = "OBSERVED", age_s: int = 2, **payload: Any) -> OperationalEvidenceRecord:
    return build_evidence_record(
        source_kind=kind,  # type: ignore[arg-type]
        source_id=kind,
        target_service=svc,
        evidence_id=eid,
        availability=availability,  # type: ignore[arg-type]
        observed_at=NOW - timedelta(seconds=age_s),
        ingested_at=NOW,
        payload=payload,
    )


class _GuardedProbeDict(dict):
    """Fails immediately if any evidence key is accessed before budget validation rejects."""

    def __getitem__(self, key: Any) -> Any:
        raise AssertionError(f"evidence key {key!r} accessed before budget validation!")

    def get(self, key: Any, default: Any = None) -> Any:
        raise AssertionError(f"evidence key {key!r} read via .get() before budget validation!")


@pytest.mark.parametrize(
    "bad_costs",
    [
        {"service_health": -1},
        {"service_health": 0},
        {"service_health": 1.5},
        {"service_health": True},
        {"service_health": False},
        {"service_health": math.nan},
        {"service_health": math.inf},
        {"": 1},
        "not-a-dict",
        {123: 1},
    ],
)
def test_invalid_probe_costs_rejected_before_reading_evidence(bad_costs: Any) -> None:
    guarded = _GuardedProbeDict(service_health=[])
    with pytest.raises(ValueError):
        ar.run_robust_adaptive_investigation(
            available_probes=guarded,
            probe_costs=bad_costs,
            max_probes=4,
            max_cost_units=9,
            now=NOW,
        )
    with pytest.raises(ValueError):
        ce.run_bayesian_investigation(
            available_probes=guarded,
            probe_costs=bad_costs,
            max_probes=4,
            max_cost_units=9,
            now=NOW,
        )


@pytest.mark.parametrize(
    "mp,mc",
    [
        (-1, 9),
        (True, 9),
        (2.5, 9),
        (4, -3),
        (4, False),
        (4, math.inf),
        (4, 4.0),
    ],
)
def test_invalid_probe_budgets_rejected_before_reading_evidence(mp: Any, mc: Any) -> None:
    guarded = _GuardedProbeDict(service_health=[])
    with pytest.raises(ValueError):
        ar.run_robust_adaptive_investigation(
            available_probes=guarded,
            max_probes=mp,
            max_cost_units=mc,
            now=NOW,
        )


def test_non_dict_available_probes_rejected() -> None:
    with pytest.raises(ValueError):
        ar.run_robust_adaptive_investigation(available_probes=[], now=NOW)  # type: ignore[arg-type]


@pytest.mark.parametrize("n_services", [5, 10, 25, 50, 100])
def test_large_incident_scalable_planner_zero_silent_truncation(n_services: int) -> None:
    names = [f"svc-{i:03d}" for i in range(n_services)]
    menu: dict[Any, list[OperationalEvidenceRecord]] = {
        "service_health": [
            _rec("service_health", s, f"h-{i}", healthy=False, status_code=503, body_fields={"queue_depth": 500})
            for i, s in enumerate(names)
        ],
        "service_dependencies": [
            _rec("service_dependencies", names[0], "d-0", edges=[])
        ],
        "resource_queue_metrics": [
            _rec("resource_queue_metrics", s, f"q-{i}", saturated=True, queue_depth=500, cpu_pct=96.0)
            for i, s in enumerate(names)
        ],
        "postgresql_observation": [
            _rec("postgresql_observation", names[0], "p-0", reachable=True, contended=False)
        ],
        "deployment_config_change": [
            _rec("deployment_config_change", names[0], "c-0", config_mismatch=False)
        ],
        "application_logs": [
            _rec("application_logs", names[0], "l-0", total_lines=50, error_count=0, error_ratio=0.0, error_categories={})
        ],
        "timeseries_metrics": [
            _rec("timeseries_metrics", names[0], "t-0", anomalous=False)
        ],
        "distributed_traces": [
            _rec("distributed_traces", names[0], "tr-0", error_rate=0.0)
        ],
    }
    costs = {k: 1 for k in menu}
    out = ar.run_robust_adaptive_investigation(
        available_probes=menu,
        probe_costs=costs,
        max_probes=4,
        max_cost_units=4,
        now=NOW,
    )
    assert out["planning_mode"] == "scalable_belief_aggregate"
    assert out["omitted_targets"] == 0
    assert out["evaluated_targets"] == n_services
    assert out["probe_cost_units"] <= 4
    assert len(out["probed_kinds"]) <= 4
    assert out["certification_status"] == "CERTIFIED_DIRECT"


def test_certification_boundary_rejects_health_only_stale_unknown_wrong_owner_and_contradicted() -> None:
    class _StubHyp:
        def __init__(self, service: str, fault_class: str, contradictory_evidence_ids: tuple[str, ...] = ()) -> None:
            self.service = service
            self.fault_class = fault_class
            self.contradictory_evidence_ids = contradictory_evidence_ids

    class _StubRep:
        def __init__(self, decision: str, root_causes: list[dict[str, Any]], hyps: list[Any] = [], reasons: list[str] = []) -> None:
            self.decision = decision
            self.root_causes = root_causes
            self.hypotheses = hyps
            self.abstention_reasons = reasons

    recs = [
        _rec("service_health", "svc-a", "h-a", healthy=False, status_code=503),
        _rec("resource_queue_metrics", "svc-b", "q-b", saturated=True),
        _rec("resource_queue_metrics", "svc-stale", "q-stale", age_s=36000, saturated=True),
        _rec("resource_queue_metrics", "svc-ok", "q-ok", saturated=True),
        _rec("resource_queue_metrics", "svc-contra", "q-contra", saturated=True),
    ]
    rep = _StubRep(
        "RECOMMEND_RECOVERY",
        [
            {"service": "svc-a", "fault_class": "fc1", "supporting_evidence_ids": ["h-a"]},           # health-only
            {"service": "svc-a", "fault_class": "fc2", "supporting_evidence_ids": ["unknown-id"]},    # unknown
            {"service": "svc-a", "fault_class": "fc3", "supporting_evidence_ids": ["q-b"]},           # wrong owner
            {"service": "svc-stale", "fault_class": "fc4", "supporting_evidence_ids": ["q-stale"]},   # stale
            {"service": "svc-contra", "fault_class": "fc5", "supporting_evidence_ids": ["q-contra"]}, # contradicted
            {"service": "svc-ok", "fault_class": "fc6", "supporting_evidence_ids": ["q-ok"]},         # valid!
        ],
        hyps=[_StubHyp("svc-contra", "fc5", ("q-contra",))],
    )
    cert, _unavail, status = ar._certify_root_causes(rep, recs, NOW)
    assert [(c["service"], c["fault_class"]) for c in cert] == [("svc-ok", "fc6")]
    assert status == "PARTIALLY_CERTIFIED_DIRECT"

    rep_conf = _StubRep("RECOMMEND_RECOVERY", [{"service": "svc-ok", "fault_class": "fc6", "supporting_evidence_ids": ["q-ok"]}], reasons=["CONFLICTING_DIRECT_MEASUREMENTS"])
    cert2, _, status2 = ar._certify_root_causes(rep_conf, recs, NOW)
    assert cert2 == ()
    assert status2 == "ABSTAINED"

    rep_tent = _StubRep("RECOMMEND_RECOVERY", [{"service": "svc-a", "fault_class": "fc1", "supporting_evidence_ids": ["h-a"]}])
    cert3, _, status3 = ar._certify_root_causes(rep_tent, recs, NOW)
    assert cert3 == ()
    assert status3 == "TENTATIVE_UNCORROBORATED"


def test_bayesian_shared_posterior_ignores_unavailable_responses() -> None:
    beliefs = {
        "a": {"postgresql_observation": 0.6, "resource_queue_metrics": 0.4},
        "b": {"postgresql_observation": 0.6, "resource_queue_metrics": 0.4},
    }
    # If all peers return UNAVAILABLE, posterior must remain strictly identical.
    p0 = ar._bayesian_update_shared_prior(0.14, {"a", "b"}, set(), {"a", "b"}, "postgresql_observation", beliefs)
    assert p0 == 0.14
    # If both observed peers resolve on the same probe, posterior rises; partial hit drops it.
    p_up = ar._bayesian_update_shared_prior(0.14, {"a", "b"}, {"a", "b"}, set(), "postgresql_observation", beliefs)
    p_dn = ar._bayesian_update_shared_prior(0.14, {"a", "b"}, {"a"}, set(), "postgresql_observation", beliefs)
    assert p_up > 0.14
    assert p_dn < 0.14


def test_ensemble_alignment_validation_and_tiebreak_consistency() -> None:
    rng = np.random.default_rng(7)
    inv_ex = []
    rel_ex = []
    ids = []
    for i in range(24):
        grp = f"g{i % 3}"
        y = "s0"
        fm = {f"s{j}": rng.normal(1.5 if j == 0 else 0.0, 0.4, 6) for j in range(4)}
        rf = {f"s{j}": rng.normal(1.0 if j == 0 else 0.0, 0.4, 4) for j in range(4)}
        inv_ex.append((fm, y, grp))
        rel_ex.append((rf, y, grp))
        ids.append(f"inc-{i}")

    # Mismatched labels / duplicate IDs / dim mismatch must raise ValueError.
    with pytest.raises(ValueError):
        fit_adaptive_invariant_ensemble(inv_ex, incident_ids=[ids[0]] * len(ids))
    bad_rel = [(rf, "s1", g) if idx == 0 else (rf, y, g) for idx, (rf, y, g) in enumerate(rel_ex)]
    with pytest.raises(ValueError):
        fit_adaptive_invariant_ensemble(inv_ex, rel_examples=bad_rel, incident_ids=ids, rel_incident_ids=ids)
    # Reversed order with explicit IDs succeeds identically!
    ens = fit_adaptive_invariant_ensemble(
        inv_ex, rel_examples=list(reversed(rel_ex)),
        incident_ids=ids, rel_incident_ids=list(reversed(ids)),
        use_self_trace_tiebreak=True, n_jobs=1, seed=7,
    )
    assert ens.cv_shared_eligible_count == ens.cv_total_count
    assert ens.expert_cv_coverage is not None and set(ens.expert_cv_coverage) == {"et_inv", "rf_inv", "pl_inv", "et_concat"}

    # Force a near-tie and verify self-trace tiebreak mutates & normalizes probabilities AND predict == predict_batch.
    fm_t = {f"s{j}": np.zeros(6) for j in range(4)}
    rf_t = {f"s{j}": np.zeros(4) for j in range(4)}
    stl = {"s0": 0.0, "s1": 0.0, "s2": 0.0, "s3": 10.0}
    p_one = ens.predict(fm_t, rel_features=rf_t, self_trace_latency=stl)
    p_bat = ens.predict_batch([fm_t], rel_list=[rf_t], self_trace_list=[stl])[0]
    assert p_one == p_bat
    assert p_one.probabilities_calibrated is False
    assert math.isclose(sum(p_one.probabilities.values()), 1.0, abs_tol=1e-9)
    assert p_one.order == sorted(p_one.probabilities, key=lambda s: (-p_one.probabilities[s], s))


def test_invariant_features_without_semantic_families_drops_name_fingerprints() -> None:
    rng = np.random.default_rng(11)
    pre = rng.normal(10.0, 1.0, 30)
    post = rng.normal(15.0, 1.0, 15)
    w_bank = {("svc0", "db_lock_wait_ms"): (pre, post), ("svc1", "db_lock_wait_ms"): (pre, pre)}
    w_tel = {("svc0", "packet_drop_pct"): (pre, post), ("svc1", "packet_drop_pct"): (pre, pre)}
    f_b_no = extract_invariant_component_features(w_bank, include_semantic_families=False)
    f_t_no = extract_invariant_component_features(w_tel, include_semantic_families=False)
    assert f_b_no["svc0"].shape == f_t_no["svc0"].shape
    assert np.allclose(f_b_no["svc0"], f_t_no["svc0"])
    assert f_b_no["svc0"].shape[0] < extract_invariant_component_features(w_bank, include_semantic_families=True)["svc0"].shape[0]


def test_evidence_conditioned_moe_returns_valid_normalized_predictions() -> None:
    rng = np.random.default_rng(19)
    examples = []
    ids = []
    for i in range(36):
        grp = f"env-{i % 3}"
        fm = {f"s{j}": rng.normal(2.0 if j == 0 else 0.0, 0.5, 8) for j in range(4)}
        examples.append((fm, "s0", grp))
        ids.append(f"m-{i}")
    moe = fit_evidence_conditioned_moe(examples, incident_ids=ids, include_linear=True, n_jobs=1, seed=19)
    pred = moe.predict(examples[0][0])
    assert pred.probabilities_calibrated is False
    assert math.isclose(sum(pred.probabilities.values()), 1.0, abs_tol=1e-9)
    assert pred.order[0] == "s0"
    assert pred == moe.predict_batch([examples[0][0]])[0]


def test_interval_union_rescues_parallel_overlapping_children_and_clips_skew() -> None:
    # Parent runs [0, 100]; two parallel children [10, 70] and [20, 80] sum to 120 > 100!
    # Naive subtraction gives 0; exact interval union covers [10, 80] = 70 -> self_dur = 30!
    spans = [
        TraceSpanInterval("t1", "p", None, "gw", 0.0, 100.0, True),
        TraceSpanInterval("t1", "c1", "p", "svc-a", 10.0, 60.0, False),
        TraceSpanInterval("t1", "c2", "p", "svc-b", 20.0, 60.0, False),
        TraceSpanInterval("t1", "c3", "p", "svc-c", 90.0, 40.0, True),  # skewed past parent end 100
        TraceSpanInterval("t1", "c1", "p", "svc-a", 10.0, 60.0, False),  # duplicate
    ]
    sd, comp = interval_union_self_durations(spans)
    assert math.isclose(sd[("t1", "p")], 20.0)  # union([10,70],[20,80],[90,100]) = 70 + 10 = 80 -> 20
    assert comp["duplicate_spans_ignored"] == 1
    assert comp["clock_skew_clipped_links"] == 1
    assert comp["naive_sum_zeroed_parents"] == 1
    assert comp["interval_union_rescued_parents"] == 1
    assert comp["leaf_error_spans"] == 1  # only c3 is leaf error; p has failing child c3


def test_multimodal_fusion_ignores_missing_modalities() -> None:
    order, scores, meta = fuse_multimodal_evidence(
        ["a", "b", "c"],
        metric_scores={"a": 8.0, "b": 1.0, "c": 0.5},
        trace_self_lat_z={"b": 50.0},
        trace_completeness=0.0,
        log_coverage=0.0,
    )
    assert order[0] == "a"
    assert meta["modalities_used"] == ["metrics"]
    assert scores["a"] > scores["b"]


def test_pc_stable_cpdag_distinguishes_lag_reversed_and_normal_confounder() -> None:
    rng = np.random.default_rng(2026)
    n = 360
    # 1. Reversed chain 0 -> 1 -> 2 -> 3 with declared reversed edges
    x = rng.normal(size=(n, 4))
    for u, v in ((0, 1), (1, 2), (2, 3)):
        x[:, v] += 0.75 * x[:, u]
    obs = rng.normal(size=(32, 4))
    obs[:, 0] += 3.5
    for u, v in ((0, 1), (1, 2), (2, 3)):
        obs[:, v] += 0.75 * obs[:, u]
    topo = infer_topology_hypotheses(x, obs, [(1, 0), (2, 1), (3, 2)], orientation_split=True)
    assert topo.orientation_split_used is True
    assert topo.orientation_used_obs is True
    assert len(topo.competing_graphs) >= 1
    assert topo.edge_score_note == "heuristic_bic_and_fisher_z_not_calibrated_posterior"
    assert (0, 1) in topo.selected_edges or (1, 2) in topo.selected_edges

    # 2. Lag-1 edge discovered purely from normal history (no obs required!)
    y = rng.normal(size=(n, 3))
    for t in range(1, n):
        y[t, 0] += 0.45 * y[t - 1, 0]
        y[t, 1] += 0.45 * y[t - 1, 1] + 0.65 * y[t - 1, 0]
    topo_lag = infer_topology_hypotheses(y, None, [])
    assert (0, 1) in topo_lag.lagged_edges
    assert topo_lag.orientation_used_obs is False

    # 3. Normal-history latent confounder between 0 and 1 triggers MP excess signal
    u_lat = rng.normal(size=(n, 1))
    z = rng.normal(size=(n, 5)) * 0.4
    z[:, 0] += 1.5 * u_lat[:, 0]
    z[:, 1] += 1.5 * u_lat[:, 0]
    z[:, 2] += 1.5 * u_lat[:, 0]
    topo_lat = infer_topology_hypotheses(z, None, [])
    assert topo_lat.normal_latent_eigen_excess > 0.0 or len(topo_lat.cpdag_undirected) >= 1
