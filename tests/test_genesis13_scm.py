"""Read-only causal identification must survive observationally identical worlds."""

import numpy as np
import pytest

from backend.investigator.scm_solver import (
    fit_scm_models,
    localize_scm,
    summarize_scm_diagnostics,
)


def _sample():
    rng = np.random.default_rng(111)
    fit = rng.normal(size=(320, 4))
    cal = rng.normal(size=(39, 32, 4))
    noise = rng.normal(size=(32, 4))
    # Same measurements if one driver has loadings (4, -4) or two shifts occur.
    observed = noise + [4, -4, 0, 0]
    isolated = {
        0: rng.normal(size=(32, 4)) + [0, -4, 0, 0],
        1: rng.normal(size=(32, 4)) + [4, 0, 0, 0],
    }
    return fit, cal, observed, isolated


def _solve(obs, windows=None):
    fit, cal, _, _ = _sample()
    return localize_scm(
        fit,
        cal,
        obs,
        [],
        mode="bma_student_t",
        alpha=0.025,
        suppress_confounded_roots=True,
        partial_identification=True,
        isolation_windows=windows,
    )


def test_identical_observations_do_not_prove_independence():
    _, _, observed, _ = _sample()
    result = _solve(observed)
    assert result.localized_nodes == (0, 1)
    assert result.anomaly_nodes == (0, 1)
    assert result.confounded_candidates == (0, 1)
    assert result.selected == () and not result.independent_certified
    assert result.shared_driver_possible and result.required_discriminating_evidence
    assert result.identifiability_status != "IDENTIFIABLE"
    assert len(result.plausible_hypotheses) >= 2
    assert all("mass" not in row for row in result.credible_root_sets)
    assert summarize_scm_diagnostics(result)["localized_nodes"] == [0, 1]


def test_complete_specific_restorations_support_independent_faults():
    _, _, observed, isolated = _sample()
    result = _solve(observed, isolated)
    assert result.selected == (0, 1) and result.independent_certified
    assert result.identifiability_status == "IDENTIFIABLE"
    assert not result.required_discriminating_evidence
    assert result.confounded_candidates == ()


def test_missing_or_non_discriminating_restoration_withholds_certification():
    _, cal, observed, isolated = _sample()
    for windows in (
        {0: isolated[0]},
        {0: observed, 1: observed},
        {0: cal[0], 1: cal[1]},
        {0: isolated[1], 1: isolated[0]},
        {0: -isolated[0], 1: isolated[1]},
        {0: isolated[0] + [0, 0, 3, 0], 1: isolated[1]},
        {0: isolated[0] + [0, -5, 0, 0], 1: isolated[1]},
    ):
        result = _solve(observed, windows)
        assert result.selected == () and not result.independent_certified


def test_malformed_restoration_blocks_fail_closed():
    _, _, observed, _ = _sample()
    for windows in (
        {-1: observed},
        {4: observed},
        {True: observed},
        {0: observed[:-1]},
        {0: observed * np.nan},
        {0: observed.astype(str)},
        {0: None},
        [observed],
    ):
        with pytest.raises(ValueError):
            _solve(observed, windows)


def test_single_and_null_preserve_coverage():
    _, _, observed, _ = _sample()
    for shift, expected in (([0, 4, 0, 0], (0,)), ([-4, 4, 0, 0], ())):
        result = _solve(observed + shift)
        assert result.selected == result.localized_nodes == expected
        assert result.identifiability_status == "IDENTIFIABLE"
        assert not result.independent_certified


def test_no_implicit_bypass_from_default_or_stale_topology():
    fit, cal, obs, isolated = _sample()
    with pytest.raises(ValueError):
        localize_scm(fit, cal, obs, [], isolation_windows=isolated)
    with pytest.raises(ValueError):
        localize_scm(fit, cal, obs, [], partial_identification=True)
    with pytest.raises(ValueError, match="topology"):
        localize_scm(
            fit,
            cal,
            obs,
            [(0, 2)],
            fitted=fit_scm_models(fit, []),
            partial_identification=True,
            mode="bma_student_t",
            suppress_confounded_roots=True,
        )


def test_sensor_clamp_and_conflicting_shared_variation_veto_restoration():
    _, _, observed, windows = _sample()
    clamped = windows[0].copy()
    clamped[:, 0] = 0
    assert not _solve(observed, {**windows, 0: clamped}).independent_certified
    z = np.random.default_rng(78).normal(size=len(observed))
    observed[:, 0] += 2.0 * z
    observed[:, 1] -= 2.0 * z
    conflict = _solve(observed, windows)
    assert not conflict.independent_certified and conflict.shared_driver_possible
    assert conflict.shared_factor_evidence["both_halves_elevated"]
    assert conflict.shared_factor_evidence["rank_tail"] <= 0.025


def test_below_calibration_resolution_cannot_assert_clean_system():
    fit, cal, observed, _ = _sample()
    result = localize_scm(
        fit,
        cal[:19],
        observed,
        [],
        alpha=0.025,
        mode="bma_student_t",
        partial_identification=True,
        suppress_confounded_roots=True,
    )
    assert result.identifiability_status == "INSUFFICIENT_CALIBRATION"
    assert result.required_discriminating_evidence
    assert not result.selected


def test_adjacent_extreme_shifts_use_structural_residuals_and_ignore_legacy_cache():
    rng = np.random.default_rng(208)

    def draw(n, a=0, b=0):
        values = rng.normal(size=(n, 3))
        values[:, 0] += a
        values[:, 1] += 0.65 * values[:, 0] + b
        values[:, 2] -= 0.8 * values[:, 1]
        return values

    fit = draw(320)
    cal = np.stack([draw(32) for _ in range(39)])
    observed = draw(32, 9, -7)
    controls = {0: draw(32, b=-7), 1: draw(32, a=9)}
    for windows in (None, controls, dict(reversed(controls.items()))):
        result = localize_scm(
            fit,
            cal,
            observed,
            [(0, 1), (1, 2)],
            alpha=0.025,
            mode="bma_student_t",
            partial_identification=True,
            suppress_confounded_roots=True,
            cal_scores_cached=np.full((39, 3), 1e6),
            isolation_windows=windows,
        )
        assert result.localized_nodes == (0, 1)
        assert result.independent_certified == (windows is not None)
        assert result.selected == (() if windows is None else (0, 1))
        assert all(abs(sum(row.values()) - 1) < 1e-4 for row in result.model_weights)


def test_block_order_does_not_change_lagged_heavy_tail_localization():
    rng = np.random.default_rng(3323)

    def draw(n, shift=0):
        data = 0.55 * rng.standard_t(4, size=(n, 3))
        for t in range(1, n):
            data[t] += 0.4 * data[t - 1]
        data[:, 0] += shift
        data[1:, 1] += 0.75 * data[:-1, 0]
        return data

    fit, cal, observed = draw(300), np.stack([draw(32) for _ in range(39)]), draw(32, 5)
    for calibration in (cal, cal[::-1]):
        result = localize_scm(
            fit,
            calibration,
            observed,
            [(0, 1)],
            alpha=0.025,
            mode="bma_student_t",
            partial_identification=True,
            suppress_confounded_roots=True,
        )
        assert result.selected == (0,)
        assert result.node_bases[1] == "lag"
        assert result.p_values[0] == 0.025
