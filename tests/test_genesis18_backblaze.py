"""All prospective checks run on small invented drives, without archive access."""

import json

import numpy as np
import pytest

from scripts import genesis18_backblaze_alerts as alerts
from scripts import genesis18_backblaze_audit as audit
from scripts import genesis18_backblaze_fit as fit
from scripts import genesis18_backblaze_hazard as hazard
from scripts import genesis18_backblaze_prospective as replay


def sample():
    return {
        "sn": np.array([0, 0, 0, 0, 1, 1, 1, 1, 2]),
        "day": np.array([0, 1, 3, 4, 0, 1, 2, 3, 3]),
        "model": np.zeros(9, dtype=int),
        "failure": np.array([0, 0, 0, 1, 0, 0, 0, 0, 1]),
        "raw": np.zeros((9, 11), dtype=np.float32),
        "cap": np.ones(9),
        "serials": ["A", "B", "C"],
        "models": ["M"],
        "days": 5,
    }


def test_gaps_disappearance_failure_day_and_boundary():
    pop = fit.cohort(sample(), 1)
    assert pop["rows"].tolist() == [0, 1, 2, 4, 5, 6, 7]
    assert pop["target"].tolist() == [0, -1, 1, 0, 0, 0, -1]
    assert pop["lead"].tolist() == [0, 0, 1, 0, 0, 0, 0]
    assert pop["events"].tolist() == [3, 8]
    three = fit.cohort(sample(), 3)
    assert three["rows"].tolist() == [0, 1, 4, 5]
    assert three["target"].tolist() == [-1, 1, 0, -1]
    assert three["lead"].tolist() == [0, 3, 0, 0]


def test_exact_lags_do_not_see_the_future_or_substitute_previous_rows():
    data = sample()
    data["raw"][:, 0] = np.arange(9)
    rows = np.array([0, 1, 2])
    x = fit.features(data, rows)
    assert x[2, 22] == 0
    assert x[2, 33] == pytest.approx(np.log(3))
    data["raw"][3:] = 1e5
    np.testing.assert_array_equal(x, fit.features(data, rows))


def test_replacement_is_not_an_observed_negative_or_a_lag():
    data = sample()
    data["model"][5:8] = 1
    data["raw"][5] = 1
    assert fit.cohort(data, 1)["target"][3] == -1
    assert fit.features(data, np.array([5]))[0, 22] == 0


def test_future_changes_cannot_change_alerts_or_restart_a_continuing_episode():
    day = np.array([0, 1, 3, 4, 5, 6, 7, 8])
    ids = np.array([0, 0, 0, 0, 0, 0, 0, 1])
    p = np.array([1.0, 1.0, 1.0, 1.0, 0.0, 1.0, 1.0, 1.0])
    issued = alerts.starts(p, ids, day, cooldown=3)
    assert issued.tolist() == [0, 2, 5, 7]
    np.testing.assert_array_equal(
        alerts.starts(p[:5], ids[:5], day[:5], cooldown=3), [0, 2]
    )


def test_tail_cutoffs_use_negatives_and_are_tie_safe():
    p = np.array([0.9, 0.8, 0.8, 0.3, 0.1])
    assert alerts.cutoff(p, 400) == 0.8
    assert (p > alerts.cutoff(p, 100)).sum() == 0


def test_early_false_episode_gets_no_retroactive_positive_credit():
    d = sample()
    pop = fit.cohort(d, 3)
    day = d["day"][pop["rows"]]
    ids = d["sn"][pop["rows"]]
    report = alerts.workload(pop["target"], pop["lead"], ids, day, np.ones(4, bool), 3)
    assert report["episode_alerts"] == 2
    assert report["known_false_episodes"] == 1
    assert report["unresolved_episodes"] == 1
    assert report["episode_hits"] == 0
    assert report["row_event_hits"] == 1


def test_unknown_model_does_not_borrow_temperature_scale():
    d = sample()
    d["raw"][1, 7] = 72
    x = fit.features(d, np.array([1]))
    cold = hazard.trajectory(x, np.array([[0, 0]]))
    known = hazard.trajectory(x, np.array([[30, 2]]))
    assert not np.array_equal(cold, known)
    assert np.isfinite(cold).all()


def test_fixed_calibration_ignores_unknown_outcomes():
    y = np.array([0, 0, 0, 1, -1])
    a = alerts.calibrate(y, np.array([0.0, 0.2, 0.1, 0.5, 1.0]))
    b = alerts.calibrate(y, np.array([0.0, 0.2, 0.1, 0.5, 0.0]))
    assert a == b
    assert np.all(np.diff(a["rate"]) >= 0)


def test_no_alerts_preserves_events_without_forecast_origins():
    d = sample()
    pop = fit.cohort(d, 1)
    p = np.arange(len(pop["rows"])) / 10
    frozen = alerts.calibrate(pop["target"], p)
    result, hits = alerts.evaluate(
        d, pop, np.zeros_like(p), frozen, 1, 0.01, np.ones(len(d["day"]), bool)
    )
    assert result["all_events"] == 2
    assert result["evaluable_events"] == 1
    assert result["censored"] == 2
    assert result["no_recorded_error"] == 1
    assert not hits["1.0"].any()
    assert result["budgets"]["1.0"]["episode_precision"] is None


def test_replay_cannot_replace_a_frozen_receipt(monkeypatch, tmp_path):
    monkeypatch.setattr(replay, "DOC", tmp_path)
    digest = replay.write("models", {"model_sha256": "a", "training_wall_s": 1})
    assert digest == replay.write("models", {"model_sha256": "a", "training_wall_s": 2})
    with pytest.raises(ValueError, match="refusing"):
        replay.write("models", {"model_sha256": "b"})


def test_final_access_rejected_before_opening_archive(monkeypatch, tmp_path):
    monkeypatch.setattr(replay, "DOC", tmp_path)
    monkeypatch.setattr(fit, "load", lambda _: pytest.fail("opened archive early"))
    replay.write("models", {"model_sha256": "a"})
    with pytest.raises(ValueError, match="altered"):
        replay.qualify({"bundle": {}, "model_receipt": "changed"})


def test_two_day_persistence_needs_adjacent_dates_and_escalates_rare_scores():
    d = sample()
    pop = fit.cohort(d, 1)
    scores = np.array([0, 0.6, 0.6, 0.99, 0.6, 0, 0.6])
    cut = {"thresholds": {"0.1": 0.95, "1.0": 0.5}}
    report, _ = alerts.evaluate(
        d, pop, scores, cut, 1, 0.001, np.ones(9, bool), persist=True
    )
    assert report["budgets"]["1.0"]["row_alerts"] == 2
    assert report["budgets"]["1.0"]["episode_alerts"] == 1
    assert report["budgets"]["1.0"]["budget_exceeded"]


def test_missing_models_due_to_fleet_overlap_stay_in_report():
    d = sample()
    pop = fit.cohort(d, 1)
    p = np.arange(len(pop["rows"])) / 10
    result, _ = alerts.evaluate(
        d, pop, p, alerts.calibrate(pop["target"], p), 1, 0.001, np.zeros(9, bool)
    )
    assert result["risk"]["verified"] == 0
    assert result["budgets"]["1.0"]["unconditional_recall"] is None


def test_duplicate_device_day_is_ambiguous():
    d = sample()
    d["day"][1] = 0
    with pytest.raises(ValueError, match="duplicate"):
        fit.cohort(d, 1)


def test_corrupt_parquet_rejected_before_parsing(monkeypatch, tmp_path):
    monkeypatch.setattr(fit, "CACHE", tmp_path)
    src = {"source_url": fit.URL, "parquet_sha256": "0" * 64}
    (tmp_path / "manifest.json").write_text(json.dumps(src), encoding="utf-8")
    (tmp_path / "q1_2025_smart.parquet").write_bytes(b"untrusted")
    with pytest.raises(ValueError, match="fingerprint"):
        fit.load("train")


def test_unchanged_frozen_model_required_before_calibration(monkeypatch, tmp_path):
    monkeypatch.setattr(replay, "DOC", tmp_path)
    monkeypatch.setattr(fit, "load", lambda _: pytest.fail("read calibration early"))
    fingerprint = replay.fingerprint(({"score": 0.1}, {}))
    receipt = replay.write("models", {"model_sha256": fingerprint})
    state = {
        "bundle": {"models": {"score": 0.2}, "profiles": {}},
        "model_receipt": receipt,
    }
    with pytest.raises(ValueError, match="changed"):
        replay.calibrate(state)


def test_changed_threshold_receipt_blocks_final_access(monkeypatch, tmp_path):
    monkeypatch.setattr(replay, "DOC", tmp_path)
    monkeypatch.setattr(replay, "verify_models", lambda _: None)
    monkeypatch.setattr(fit, "load", lambda _: pytest.fail("opened August early"))
    receipt = replay.write("thresholds", {"cutoff": 0.25})
    (tmp_path / "backblaze_thresholds.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="thresholds changed"):
        replay.qualify({"threshold_receipt": receipt})


def test_future_failure_outside_horizon_does_not_change_class_or_lead():
    d = sample()
    d["failure"][3] = 0
    p = fit.cohort(d, 1)
    q = fit.cohort(sample(), 1)
    assert p["lead"][0] == q["lead"][0] == 0
    assert p["target"][0] == q["target"][0] == 0


def test_scoring_never_mutates_a_frozen_threshold():
    d = sample()
    pop = fit.cohort(d, 1)
    known = pop["target"]
    p = np.array([0.2, 0.3, 0.5, 0.2, 0.1, 0.2, 0.6])
    threshold = alerts.calibrate(known, p)
    calibration = json.dumps(threshold)
    p[3:] = 0
    alerts.evaluate(d, pop, p, threshold, 1, 0.01, np.ones(9, bool))
    assert json.dumps(threshold) == calibration


def test_semantics_audit_counts_each_device_once_and_keeps_missing_as_missing():
    models = np.repeat([0, 1, 2], [100, 200, 1])
    smart = np.zeros((301, len(fit.SMART_COLS)))
    smart[:100, 3] = -1
    smart[100:300, 3] = 15
    smart[-1, 3] = 100
    report = audit.by_model(models, smart)
    summary = report["attributes"]["smart_187_raw"]
    assert report["models"] == 2
    assert summary["missing_min_max"] == [0.0, 1.0]
    assert summary["median_min_max"] == [15.0, 15.0]
