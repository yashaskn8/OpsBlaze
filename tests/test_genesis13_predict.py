"""Genesis XIII regression tests use generated panels, never the protected archive."""

import numpy as np
import pytest

from scripts import genesis13_predict as model
from scripts import genesis13_predict_eval as grade
from scripts.genesis12_w2_onset_eval import _eval_horizon


def panel(n=4, slots=150):
    rng = np.random.default_rng(541)
    data = rng.random((n, slots, 6))
    data[:, :, 0] = data[:, :, 5] = data[:, :, 0] < 0.08
    data[:, :, 4] = 58
    data[1, 41:44] = np.nan
    return data


def test_future_changes_cannot_affect_earlier_forecasts():
    data = panel()
    prior = model.prior(data, 3)
    complete = model.forecast(data, 3, prior)
    prefix = model.forecast(data[:, :115], 3, prior)
    for key, score in complete.items():
        np.testing.assert_allclose(score[:, :115], prefix[key], atol=1e-12)
        assert np.isnan(score[~(data[:, :, 0] < 0.1)]).all()
        assert np.isfinite(score[data[:, :, 0] < 0.1]).all()


def test_delayed_onset_excludes_continuation_and_uses_only_matured_windows():
    data = panel()
    data[:, :, 0] = 0
    data[0, 3:5, 0] = 1
    scores = model.forecast(data, 3, 0.01)
    p = scores["trailing_prevalence"][0]
    np.testing.assert_allclose(p[:6], [0.5, 0.5, 0.5, np.nan, np.nan, 4 / 5])
    assert scores["renewal"][0, 5] > scores["renewal"][1, 5]


def test_missing_telemetry_keeps_loss_forecast_without_fake_precursor():
    data = panel()
    data[:, :, 1:6] = np.nan
    forecast = model.forecast(data, 1, 0.01)
    assert np.all(np.isfinite(forecast["hazard"][data[:, :, 0] == 0]))


@pytest.mark.parametrize("bad", [-0.1, 1.1, np.inf])
def test_malformed_loss_is_rejected(bad):
    data = panel()
    data[1, 1, 0] = bad
    with pytest.raises(ValueError):
        model.forecast(data, 1, 0.05)


def test_strict_lead_and_one_to_one_matching_include_missed_final_onset():
    loss = np.zeros((1, 605))
    loss[0, [590, 591, 595, 604]] = 1
    offset = np.full_like(loss, 23.0)
    offset[0, 595] = 0
    p = np.zeros_like(loss)
    p[0, [588, 589, 594]] = 1
    issued, lead, unknown = grade.replay(loss, p, offset, 3, 0.5, 5.0, start=1)
    assert issued.sum() == 2
    assert np.count_nonzero(lead) == 1
    assert lead[0, 590] == 323
    assert unknown == 0
    assert grade.onsets(loss, start=1).sum() == 3


def test_no_retroactive_credit_for_a_gap_or_censoring():
    loss = np.zeros((1, 607))
    loss[0, 601] = np.nan
    loss[0, 602] = 1
    scores = np.zeros_like(loss)
    scores[0, [600, 605]] = 0.9
    actions, lead, unknown = grade.replay(loss, scores, None, 3, 0.1, 1.0, start=1)
    assert not lead.any()
    assert unknown == actions.sum() == 2
    assert np.isnan(grade.targets(loss, 3)[0, 600])


def test_budget_is_prefix_safe_and_does_not_retroactively_skip_missing_outcomes():
    loss = np.zeros((4, 1200))
    loss[0, 80:100] = np.nan
    loss[1, 400:500] = 1
    p = np.ones_like(loss)
    for budget in [0.1, 1, 5]:
        alerts, hit, _ = grade.replay(loss, p, None, 3, 0.1, budget, start=1)
        short = grade.replay(loss[:, :955], p[:, :955], None, 3, 0.1, budget, start=1)
        assert np.array_equal(alerts[:, :954], short[0][:, :954])
        days = np.cumsum(np.isfinite(loss).sum(axis=0)) / 288
        charged = np.cumsum((alerts.astype(int) - (hit > 0)).sum(axis=0))
        assert np.all(charged <= np.floor(budget * days))


def test_tied_scores_do_not_depend_on_input_order():
    p = np.full(4, 0.2)
    y = np.array([1, 0, 0, 0])
    assert grade.average_precision(y, p) == grade.average_precision(y[::-1], p) == 0.25


def test_calibration_uses_only_warmup_scores():
    p = np.linspace(0, 1, 1200).reshape(2, -1)
    threshold = grade.threshold(p, 0.01)
    p[:, 575:] = 1.0
    assert threshold == grade.threshold(p, 0.01)


def test_transient_initial_prior_is_never_the_alert_cutoff():
    p = np.full((4, 600), 0.01)
    p[:, :50] = 0.5
    assert grade.threshold(p, 0.01) == 0.01


def test_rank_drift_does_not_starve_a_comparator():
    loss = np.zeros((4, 289))
    p = np.full_like(loss, 0.01)
    p[1] = 0.02
    issued, _, _ = grade.replay(loss, p, None, 1, 0.9, 1, start=1)
    assert issued[1].sum() == issued.sum() == 3


def test_hidden_regime_marginalizes_survival_not_continuation():
    data = panel()
    data[:, :, 0] = 0
    data[0, [10, 12, 14], 0] = 1
    p = model.regime(data[:, :, 0], 0.01)
    assert p[1][0, 15] > p[1][1, 15]
    assert np.isnan(p[1][0, 10])
    for h, later in [(1, 3), (3, 6), (6, 12)]:
        assert np.all(p[later][1] > p[h][1])
        np.testing.assert_allclose(
            p[h][:, :100], model.regime(data[:, :100, 0], 0.01)[h]
        )


def test_tail_calibration_respects_tied_negatives():
    y = np.array([[0, 1, 0, 0, 0]], dtype=float)
    p = np.array([[0.8, 1, 0.9, 0.8, 0.1]])
    assert grade.tail_mass(y, p, 2) == 2 / 5
    assert grade.tail_mass(y, p, 0) == 1 / 5


def test_metrics_keep_empty_sites_and_explicit_unforecastable_gaps():
    data = panel(slots=680)
    data[0] = np.nan
    data[1, 580, 0] = np.nan
    data[1, 581, 0] = 1
    report = grade.score(data, data.copy(), data.copy(), None, horizons=(1,))
    h = report["horizons"]["5m"]
    assert report["missing_to_loss"] >= 1
    assert report["sites"] == 4
    assert report["observed_onsets"] == grade.onsets(data[:, :, 0]).sum()
    assert h["models"]["trailing_prevalence"]["bss_vs_trailing"] == 0
    for summary in h["models"].values():
        for k, result in summary["budgets"].items():
            assert result["fa_day_upper"] <= float(k)
            assert result["tp"] + result["missed"] == report["observed_onsets"]


def test_hidden_timing_channel_never_enters_features():
    data = panel(slots=680)
    with pytest.raises(ValueError):
        model.features(np.dstack([data, data[:, :, 1]]))
    with pytest.raises(ValueError, match="onset offsets"):
        grade.score(data, data.copy(), data.copy(), np.full(data.shape[:2], 300.0))


def test_reproduce_xii_on_its_original_window_definition():
    data = panel(n=2, slots=655)
    full = np.pad(data, ((0, 0), (0, 0), (0, 5)), constant_values=np.nan)
    old = _eval_horizon(full, 3, probe_indices=[0, 1])["models"]
    scores = model.forecast(data, 3, 0.01)
    y = grade.targets(data[:, :, 0], 3)
    y[:, :573] = np.nan  # XII counted windows whose right edge reached 576.
    for name in ("trailing_prevalence", "loss_only", "ping_mm"):
        assert old[name]["n"] == np.isfinite(y).sum()
        assert old[name]["brier"] == round(
            float(np.nanmean((scores[name] - y) ** 2)), 5
        )


def test_finite_scores_for_missing_or_irregular_rtt_and_single_probe():
    data = panel()[:1]
    data[:, ::5, 1:5] = np.nan
    data[:, 10:20, 1:4] = 1e5
    scores = model.forecast(data, 12, 0.01)
    for p in scores.values():
        valid = p[data[:, :, 0] < 0.1]
        assert np.all((valid > 0) & (valid < 1))
