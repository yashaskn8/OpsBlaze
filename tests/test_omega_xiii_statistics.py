import json
from pathlib import Path

import pytest

from backend.qualification_statistics import clustered_negative_controls


def test_clustered_controls_cannot_claim_iid_deployment_bound():
    report = clustered_negative_controls(
        {"calls": 2986}, not_scored={"labels": 96}, false_alarms=0, repeated_scenarios=7
    )
    assert report["detector_invocations"] == 2986
    assert report["observed_invocation_fraction"] == 0
    assert report["unique_independent_trials"] is None
    assert report["one_sided_95pct_clopper_pearson_upper_bound"] is None
    assert report["meets_le_0_1pct_statistical_bound"] is None
    with pytest.raises(ValueError):
        clustered_negative_controls(
            {"calls": 2}, not_scored={}, false_alarms=3, repeated_scenarios=0
        )


def test_bootstrap_reports_observed_point_not_bootstrap_mean():
    pytest.importorskip("numpy")
    from backend.omega_xii_security_and_stats import block_bootstrap_ci

    y, pred = [0, 0, 0, 1, 1, 1, 0], [0, 1, 0, 1, 0, 0, 0]
    assert block_bootstrap_ci(y, pred, n_resamples=1)["point_estimate"] == 0.4
    assert (
        block_bootstrap_ci([0] * 4, [0] * 4, metric="recall")["point_estimate"] is None
    )
    assert block_bootstrap_ci(y[:3], pred[:3])["ci_95_low"] is None
    with pytest.raises(ValueError):
        block_bootstrap_ci(y, pred[:2])


def test_frozen_case_reconciliation(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    # A shallow clone or installed wheel need not carry the historical commit.
    # Current checked-in evidence remains independently readable without Git history.
    report = json.loads(
        (
            repo / "docs/engineering/TITAN_OMEGA_XIII_STATISTICAL_QUALIFICATION.json"
        ).read_text()
    )
    assert report["historical_claim"]["adjudication"]["detector_invocations"] == 2986
    assert (
        report["local_reaggregation_of_v5_case_predictions"]["by_system"]["Bank"][
            "case_count"
        ]
        == 27
    )
    assert report["local_reaggregation_of_v5_case_predictions"]["overall"]["top1"][
        "point"
    ] == pytest.approx(11 / 43, abs=1e-6)
    assert (
        report["local_reaggregation_of_v5_case_predictions"][
            "rank_only_ignoring_abstention_not_actionable"
        ]["top1_hits"]
        == 12
    )
    path = repo / "scripts/qualify_omega13_statistics.py"
    assert path.exists()


def test_nab_segment_selected_series_and_threshold_reproduce_winner():
    np = pytest.importorskip("numpy")
    pytest.importorskip("sklearn")
    from backend.telemetry_intelligence import binary_confusion_metrics
    from backend.timeseries_intelligence import run_nab_segment_recovery

    # Synthetic, deterministic contract test, not efficacy data. Distinct traces
    # and positives/negatives in each partition. Test only identity/accounting.
    rng = np.random.default_rng(713)

    def rows(n):
        out = []
        for i in range(n):
            a = rng.normal(size=32)
            b = rng.normal(size=32)
            is_anom = bool(i % 2)
            if is_anom:
                b[8:12] += 7
            out.append(
                {"pre": a.tolist(), "post": b.tolist(), "label_is_anomaly": is_anom}
            )
        return out

    out = run_nab_segment_recovery(rows(24), rows(12), rows(16))
    vals = out["heldout_scores_selected"]
    repaired = binary_confusion_metrics(
        out["heldout_labels"],
        [int(x >= out["selected_threshold_exact"]) for x in vals],
        vals,
    )
    assert repaired == out["selected_heldout_metrics"]


@pytest.mark.parametrize(
    ("truth", "pred", "scores"),
    [
        ([0, 1], [0], None),
        ([0], [0, 1], None),
        ([0, 7], [0, 1], None),
        ([0], ["0"], None),
        ([[0]], [[0]], None),
        ([1], [1], []),
        ([1], [1], [float("nan")]),
        ([1], [1], [float("inf")]),
    ],
)
def test_metrics_never_drop_invalid_or_unpaired_rows(truth, pred, scores):
    pytest.importorskip("sklearn")
    from backend.telemetry_intelligence import binary_confusion_metrics

    with pytest.raises(ValueError):
        binary_confusion_metrics(truth, pred, scores)


def test_grouped_bound_gate_preserves_precision_and_rejects_malformed_trials():
    pytest.importorskip("sklearn")
    from backend.omega_xii_security_and_stats import (
        clopper_pearson_zero_fp_upper_bound as upper,
    )

    # Premature six-place rounding certified both 2993 and 2994 IID negatives.
    assert upper(2993) > 0.001 and upper(2994) > 0.001 and upper(2995) < 0.001
    for n, alpha in [
        (True, 0.05),
        (0, 0.05),
        (2.5, 0.05),
        (20, 0.0),
        (20, 1.0),
        (20, float("nan")),
    ]:
        with pytest.raises(ValueError):
            upper(n, alpha=alpha)


def test_bootstrap_validates_vectors_separately_and_bounds_resampling():
    np = pytest.importorskip("numpy")
    pytest.importorskip("sklearn")
    from backend.omega_xii_security_and_stats import block_bootstrap_ci

    y = np.array([0, 0, 1, 1])
    assert block_bootstrap_ci(y, y, n_resamples=10)["point_estimate"] == 1.0
    # Elementwise array addition formerly admitted e.g. 2 + -1 == 1.
    with pytest.raises(ValueError):
        block_bootstrap_ci(np.array([2]), np.array([-1]))
    for kwargs in [
        {"n_resamples": 10001},
        {"n_resamples": True},
        {"block_size": 1.5},
        {"seed": -1},
    ]:
        with pytest.raises(ValueError):
            block_bootstrap_ci(y, y, **kwargs)


def test_absent_rate_denominator_is_reported_not_evidence_of_zero():
    pytest.importorskip("sklearn")
    from backend.telemetry_intelligence import binary_confusion_metrics

    rows = binary_confusion_metrics([1, 1], [1, 1], [0.2, 0.8])
    assert rows["undefined_metrics"] == ["fpr"] and "pr_auc" not in rows


def test_actionable_ranking_does_not_coerce_string_abstention_or_bogus_rank():
    from scripts.qualify_omega13_statistics import group_summary

    row = {
        "case_id": "a",
        "rank": 1,
        "system": "A",
        "date": "2024-01-01",
        "abstain": False,
    }
    for override in ({"abstain": "False"}, {"rank": True}, {"rank": 0}, {"date": ""}):
        with pytest.raises(ValueError):
            group_summary([{**row, **override}])
