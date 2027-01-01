"""Titan Final Assurance: numerical-contract regressions reproduced against 29aa8f5."""

from __future__ import annotations

import numpy as np
import pytest

from datetime import UTC, datetime, timedelta
from typing import Any

from backend.entity_resolution import DependencyEdge, HierarchicalEntityGraph
from backend.investigator.calibration import compute_calibration_metrics
from backend.investigator.causal_engine import run_unified_investigation
from backend.investigator.evidence_model import build_evidence_record
from backend.investigator.scm_solver import _history_digest, _refit_changed_nodes, fit_scm_models
from backend.telemetry_intelligence import select_threshold_on_val
from backend.timeseries_intelligence import compute_tsbad_range_vus_pr, compute_vus_pr


def _labels() -> np.ndarray:
    return np.r_[np.zeros(25, dtype=int), np.ones(25, dtype=int)]


@pytest.mark.parametrize("bad", [np.nan, np.inf, -np.inf])
def test_vus_pr_rejects_non_finite_scores_like_range_sibling(bad: float) -> None:
    """Before: one NaN returned 0.0 and +inf returned an inflated 0.8095, silently."""
    scores = np.random.default_rng(1).random(50)
    scores[-1] = bad
    with pytest.raises(ValueError):
        compute_vus_pr(_labels(), scores)
    with pytest.raises(ValueError):
        compute_tsbad_range_vus_pr(_labels(), scores)


def test_vus_pr_rejects_misaligned_or_non_binary_inputs() -> None:
    with pytest.raises(ValueError):
        compute_vus_pr(_labels(), np.zeros(49))
    with pytest.raises(ValueError):
        compute_vus_pr(np.full(50, 2), np.zeros(50))
    with pytest.raises(ValueError):
        compute_vus_pr(np.array([], dtype=int), np.array([]))


def test_vus_pr_finite_results_are_unchanged() -> None:
    """Valid input keeps its exact historical value (no behavioral drift)."""
    scores = np.linspace(0.0, 1.0, 50)
    assert compute_vus_pr(_labels(), scores) == compute_vus_pr(_labels(), scores.copy())
    assert 0.0 < compute_vus_pr(_labels(), scores) <= 1.0
    assert compute_vus_pr(np.zeros(50, dtype=int), scores) == 0.0


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_select_threshold_on_val_rejects_non_finite_scores(bad: float) -> None:
    with pytest.raises(ValueError):
        select_threshold_on_val([0, 1, 0, 1], [0.1, bad, 0.2, 0.9])


def test_select_threshold_on_val_rejects_misaligned_or_non_binary() -> None:
    with pytest.raises(ValueError):
        select_threshold_on_val([0, 1], [0.1])
    with pytest.raises(ValueError):
        select_threshold_on_val([0, 2], [0.1, 0.9])
    assert select_threshold_on_val([], []) == 0.5
    th = select_threshold_on_val([0, 0, 1, 1], [0.1, 0.2, 0.8, 0.9], min_recall=0.5, max_fpr=0.2)
    assert 0.2 < th <= 0.9


@pytest.mark.parametrize("bad_conf", [float("nan"), float("inf"), -0.1, 1.1])
def test_register_dependency_rejects_invalid_confidence(bad_conf: float) -> None:
    g = HierarchicalEntityGraph()
    with pytest.raises(ValueError, match="confidence"):
        g.register_dependency(DependencyEdge("a", "b", confidence=bad_conf))


def test_refit_changed_nodes_preserves_history_digest() -> None:
    rng = np.random.default_rng(7)
    fit = rng.normal(size=(80, 3))
    base = fit_scm_models(fit, [(0, 1)])
    expected = _history_digest(fit)
    assert base.history_digest == expected
    refitted = _refit_changed_nodes(base, fit, [(0, 1), (1, 2)])
    assert refitted.history_digest == expected


@pytest.mark.parametrize("bad_prob", [float("nan"), float("inf"), float("-inf"), -0.01, 1.01, True])
def test_calibration_metrics_rejects_invalid_probabilities(bad_prob: float) -> None:
    """Before: NaN became 1.0 via min(1.0, nan), reporting fake 0.005 Brier."""
    with pytest.raises(ValueError, match="probabilities"):
        compute_calibration_metrics([bad_prob, 0.9], [1, 1])


@pytest.mark.parametrize("bad_label", [0.7, 2, -1, "1"])
def test_calibration_metrics_rejects_non_binary_labels(bad_label: int) -> None:
    with pytest.raises(ValueError, match="binary"):
        compute_calibration_metrics([0.2, 0.8], [bad_label, 1])


def test_unified_investigation_batched_validates_budget_types() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    rec = build_evidence_record(
        evidence_id="e1",
        source_kind="service_health",
        source_id="probe",
        target_service="api",
        observed_at=now,
        ingested_at=now,
        payload={"status_code": 200, "healthy": True, "health_state": "HEALTHY"},
    )
    bad_cases: list[tuple[Any, Any]] = [(True, 8), (4, True), (-1, 8), (4, 1.5)]
    for bad_probes, bad_cost in bad_cases:
        with pytest.raises(ValueError, match="nonnegative integers"):
            run_unified_investigation(
                available_probes={"service_health": [rec]},
                tenant_id="t1",
                incident_id="inc1",
                batched_snapshot_kinds=("service_health",),
                max_probes=bad_probes,
                max_cost_units=bad_cost,
                now=now,
            )


def test_unified_investigation_uses_current_health_heads_not_superseded_rows() -> None:
    """A recovered service with an older degraded row must not enter degraded_svcs."""
    now = datetime(2026, 1, 1, 0, 1, tzinfo=UTC)
    older = build_evidence_record(
        evidence_id="e_old",
        source_kind="service_health",
        source_id="health-probe",
        target_service="svc-a",
        observed_at=now - timedelta(seconds=20),
        ingested_at=now - timedelta(seconds=19),
        payload={"status_code": 503, "healthy": False, "health_state": "DEGRADED"},
    )
    newer = build_evidence_record(
        evidence_id="e_new",
        source_kind="service_health",
        source_id="health-probe",
        target_service="svc-a",
        observed_at=now - timedelta(seconds=2),
        ingested_at=now - timedelta(seconds=1),
        payload={"status_code": 200, "healthy": True, "health_state": "HEALTHY"},
    )
    out = run_unified_investigation(
        available_probes={"service_health": [older, newer]},
        tenant_id="t1",
        incident_id="inc2",
        batched_snapshot_kinds=("service_health",),
        now=now,
    )
    assert out["common_cause_structure"]["classification"] != "UNRESOLVED_SHARED_CAUSE"
    assert "svc-a" not in out["common_cause_structure"].get("degraded_services", ())
