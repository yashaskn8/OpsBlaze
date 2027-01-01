import numpy as np
from scripts.genesis30_temporal_excitation import _responses, excited_hypotheses
from scripts.genesis20_temporal import matched_hypotheses


def test_exact_structural_transfer_deconvolution_on_population_moments():
    """Independent algebraic oracle, not a finite-sample score."""
    d, p, L = 3, 3, 8
    gains = np.array([1.1, 0.8, 1.4])
    B = np.zeros((p, d, d))
    B[0] = np.diag([0.31, 0.25, 0.28])
    B[1, 1, 0] = 0.72
    B[0, 0, 1] = -0.34
    B[2, 2, 1] = 0.55
    B[1, 2, 1] = -0.28
    H = np.zeros((L + 1, d, d))
    H[0] = np.diag(gains)
    for h in range(1, L + 1):
        for k in range(1, min(h, p) + 1):
            H[h] += B[k - 1] @ H[h - k]
    stats = np.zeros((L + 3, 5, d, d))
    stats[:, 0] = 1000
    stats[:, 3] = 1000
    stats[2:, 4] = 1000 * H
    result = _responses(stats, p, L, gains)
    assert result is not None
    beta = result[2]
    np.testing.assert_allclose(
        beta, np.vstack([matrix.T for matrix in B]), atol=1.0e-12
    )


def _hidden(seed=824, n=1300):
    rng = np.random.default_rng(seed)
    d = 3
    u = rng.normal(size=(n, d))
    x = np.zeros_like(u)
    z = rng.normal(size=n)
    for i in range(3, n):
        z[i] += 0.4 * z[i - 1]
        x[i] = 1.5 * u[i] + 0.3 * x[i - 1] + rng.normal(size=d) * 0.3
        x[i, 0] += 0.8 * z[i - 1]
        x[i, 1] -= 0.8 * z[i - 2]
        x[i, 2] += 0.8 * x[i - 2, 1]
    return x, u


def test_documented_inputs_recover_single_visible_lag_despite_hidden_colored_source():
    x, u = _hidden()
    r = excited_hypotheses(
        x,
        u,
        state_scope_verified=True,
        excitation_scope_verified=True,
        white_excitation_verified=True,
    )
    assert r.status == "conditional_excitation_lag_hypotheses_only"
    assert r.edge_lags == r.supported_edges == {(1, 2, 2)}
    assert r.minimum_pairs > 1000
    assert len(r.intervals) == 18 * 2


def test_unattested_input_or_state_never_promotes_excitation_hypothesis():
    x, u = _hidden(n=450)
    base = matched_hypotheses(x).edge_lags
    r = excited_hypotheses(
        x, u, state_scope_verified=True, white_excitation_verified=True
    )
    assert r.status == "excitation_or_state_contract_missing"
    assert r.edge_lags == base and not r.supported_edges


def test_clear_anticipation_or_offtarget_contemporaneous_response_declines():
    x, u = _hidden()
    # Deliberately incompatible design declarations are not authentication;
    # these strong observable negative controls contradict the assumed map.
    x[:-1, 1] += 2.0 * u[1:, 0]
    r = excited_hypotheses(
        x,
        u,
        state_scope_verified=True,
        excitation_scope_verified=True,
        white_excitation_verified=True,
    )
    assert r.status == "excitation_design_contradicted"
    assert not r.supported_edges


def test_duplicate_excitation_clock_and_collinear_inputs_decline():
    x, u = _hidden(n=900)
    t = np.arange(len(x), dtype=float)
    invalid = t.copy()
    invalid[10] = invalid[9]
    kw = dict(
        state_scope_verified=True,
        excitation_scope_verified=True,
        white_excitation_verified=True,
    )
    r = excited_hypotheses(x, u, t, invalid, **kw)
    assert r.status == "excitation_clock_or_shape_invalid"
    assert not r.supported_edges
    u[:, 1] = u[:, 0]
    r = excited_hypotheses(x, u, t, t, **kw)
    assert r.status in (
        "excitation_design_contradicted",
        "weak_or_rank_deficient_first_stage",
        "uncertainty_fit_unstable",
        "weak_excitation_first_stage",
    )


def test_known_two_export_filters_clock_gaps_and_prior_provenance():
    x, u = _hidden(n=1600)
    exp = x.copy()
    raw = x[:, [0, 1]].copy()
    poles = (0.45, 0.65)
    for j, p in enumerate(poles):
        for i in range(1, len(x)):
            exp[i, j] = p * exp[i - 1, j] + (1 - p) * x[i, j]
    raw[::11, 0] = np.nan
    raw[3::13, 1] = np.nan
    keep = np.flatnonzero(np.arange(len(x)) % 27 != 4)
    r = excited_hypotheses(
        exp[keep],
        u,
        keep,
        np.arange(len(x)),
        raw=raw[keep],
        channel=(0, 1),
        raw_timestamps=keep,
        declared_poles=poles,
        evidence_verified=True,
        recurrence_verified=True,
        state_scope_verified=True,
        excitation_scope_verified=True,
        white_excitation_verified=True,
        noninformative_missingness=True,
        known_gains=[1.5, 1.5, 1.5],
    )
    assert sum(r.derived_counts) > 0
    assert r.status == "conditional_excitation_lag_hypotheses_only"
    assert (1, 2, 2) in r.edge_lags
    assert r.supported_edges <= r.edge_lags
