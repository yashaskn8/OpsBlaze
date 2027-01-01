"""Ordinary regression controls for SCM's legacy evidence scope and ranks."""

from dataclasses import replace

import numpy as np
import pytest

from backend.investigator import scm_solver as scm

MODES = ("bma_conformal", "bma_student_t", "bma_pip", "gls_hard")


@pytest.fixture(scope="module")
def panel():
    rng = np.random.default_rng(31347)
    half = rng.normal(size=(160, 3))
    history = np.vstack((half, -half))
    changed = history.copy()
    changed[:, 1] *= 4
    cal = rng.normal(size=(39, 28, 3))
    observed = rng.normal(size=(28, 3)) + [0, 3, 0]
    model = scm.fit_scm_models(history, [])
    return history, changed, cal, observed, model


def check_equal(a, b):
    assert a.selected == b.selected
    assert a.localized_nodes == b.localized_nodes
    assert a.anomaly_nodes == b.anomaly_nodes
    assert a.identifiability_status == b.identifiability_status
    assert a.solver_mode == b.solver_mode
    assert a.scores == b.scores
    assert a.p_values == b.p_values
    assert a.posterior_inclusion_probs == b.posterior_inclusion_probs
    np.testing.assert_array_equal(a.residuals_obs, b.residuals_obs)


@pytest.mark.parametrize("mode", MODES)
def test_non_discovery_exact_history_and_topology(panel, mode):
    h, other, cal, x, fit = panel
    for changed in (other, h[::-1], h.astype(np.float32)):
        with pytest.raises(ValueError, match="inconsistent fitted history"):
            scm.localize_scm(changed, cal, x, [], fitted=fit, mode=mode)
    for edges in ([(0, 1)], [(1, 2)]):
        with pytest.raises(ValueError, match="inconsistent fitted history"):
            scm.localize_scm(h, cal, x, edges, fitted=fit, mode=mode)
    with pytest.raises(ValueError, match="inconsistent fitted history"):
        scm.localize_scm(
            h, cal, x, [], fitted=replace(fit, history_digest=b""), mode=mode
        )
    with pytest.raises(ValueError, match="inconsistent fitted history"):
        scm.localize_scm(h, cal, x, [], fitted=fit, mode=mode, extended_bases=True)


@pytest.mark.parametrize("mode", MODES)
def test_compatible_fitted_array_layout_and_exact_valid_cache(panel, mode):
    h, _, cal, x, fit = panel
    direct = scm.localize_scm(h, cal, x, [], mode=mode)
    valid = np.stack([scm.score_scm_block(fit, c, mode=mode)[0] for c in cal])
    for hx in (h.copy(), np.asfortranarray(h)):
        actual = scm.localize_scm(
            hx, cal, x, [], fitted=fit, mode=mode, cal_scores_cached=valid
        )
        check_equal(actual, direct)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("kind", ["other_distribution", "zeros", "nan", "other_mode"])
def test_anonymous_calibration_cache_never_changes_evidence(panel, mode, kind):
    h, _, cal, x, fit = panel
    reference = scm.localize_scm(h, cal, x, [], fitted=fit, mode=mode)
    if kind == "other_distribution":
        bad = np.stack([scm.score_scm_block(fit, c + 10, mode=mode)[0] for c in cal])
    elif kind == "zeros":
        bad = np.zeros((len(cal), 3))
    elif kind == "nan":
        bad = np.full((len(cal), 3), np.nan)
    else:
        alt = "gls_hard" if mode != "gls_hard" else "bma_student_t"
        bad = np.stack([scm.score_scm_block(fit, c, mode=alt)[0] for c in cal])
    got = scm.localize_scm(h, cal, x, [], fitted=fit, mode=mode, cal_scores_cached=bad)
    check_equal(got, reference)


@pytest.mark.parametrize("mode", MODES)
def test_below_conformal_rank_resolution_withholds(panel, mode):
    h, _, cal, x, fit = panel
    # Deliberately very large sustained shift cannot bypass finite rank.
    x = x + np.array([0, 12, 0])
    out = scm.localize_scm(h, cal[:19], x, [], fitted=fit, mode=mode, alpha=0.025)
    assert not out.selected
    assert not out.localized_nodes
    assert out.root_count_estimate == 0
    assert min(out.p_values) >= 1 / 20
    assert out.identifiability_status == "INSUFFICIENT_CALIBRATION"
    assert out.required_discriminating_evidence == (
        "additional_disjoint_normal_blocks",
    )


@pytest.mark.parametrize("mode", MODES)
def test_at_conformal_resolution_preserves_known_strong_shift(panel, mode):
    h, _, cal, x, fit = panel
    x = x + np.array([0, 12, 0])
    out = scm.localize_scm(h, cal[:19], x, [], fitted=fit, mode=mode, alpha=0.05)
    assert 1 in out.selected
    assert out.p_values[1] == 0.05
    assert out.identifiability_status == "IDENTIFIABLE"


def _midrank_reference(a, b):
    # For each sorted-value tie block, its average rank equals strictly
    # smaller count plus half the count of other equal values.
    def ranks(v):
        return np.array(
            [sum(w < x for w in v) + 0.5 * (sum(w == x for w in v) - 1) for x in v]
        )

    ra, rb = ranks(a), ranks(b)
    ra -= ra.mean()
    rb -= rb.mean()
    denom = np.linalg.norm(ra) * np.linalg.norm(rb)
    return 0.0 if denom == 0 else float(ra @ rb / denom)


def test_constant_and_balanced_tied_grid_are_not_associations():
    assert scm._spearman_corr(np.ones(12), np.zeros(12)) == 0.0
    a = np.repeat(np.arange(3), 6)
    b = np.tile(np.arange(3), 6)
    assert abs(scm._spearman_corr(a, b)) < 1e-12


def test_rank_permutation_invariance_and_independent_midrank_reference():
    rng = np.random.default_rng(90210)
    for _ in range(20):
        a = rng.integers(0, 4, 32)
        b = rng.integers(0, 7, 32)
        order = rng.permutation(len(a))
        expected = _midrank_reference(a, b)
        assert abs(scm._spearman_corr(a, b) - expected) < 1e-12
        assert abs(scm._spearman_corr(a[order], b[order]) - expected) < 1e-12
    a = rng.permutation(24)
    b = rng.permutation(24)
    assert abs(scm._spearman_corr(a, b) - _midrank_reference(a, b)) < 1e-12


def test_invalid_mode_is_not_a_silent_fallback(panel):
    h, _, cal, x, fit = panel
    with pytest.raises(ValueError, match="unsupported SCM solver mode"):
        scm.localize_scm(h, cal, x, [], fitted=fit, mode="arbitrary")
