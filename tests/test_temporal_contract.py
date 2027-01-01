"""Independent numerical and routing controls for held-time model selection."""

from types import SimpleNamespace
from unittest.mock import patch
import numpy as np
from scripts.genesis31_temporal_contract import (
    _rank_check,
    _material,
    _score,
    _fold_inputs,
    contract_hypotheses,
)
from scripts.genesis30_temporal_adaptive_states import AdaptiveStates


def test_rank_stability_and_near_duplicate_refusal():
    rng = np.random.default_rng(501)
    z = rng.normal(size=(450, 2))
    a = z + rng.normal(scale=0.15, size=z.shape)
    b = z + rng.normal(scale=0.2, size=z.shape)
    ok, r = _rank_check(a, b)
    assert ok and r[1] > r[3]
    a[:, 1] = a[:, 0]
    b[:, 1] = b[:, 0]
    assert not _rank_check(a, b)[0]
    assert not _rank_check(a[:50], b[:50])[0]


def test_policy_material_both_blocks_and_total():
    assert _material([(35, 30.0, 24.0, 100), (35, 20.0, 16.0, 100)])
    assert not _material([(35, 30.0, 24.0, 100), (35, 20.0, 21.0, 100)])
    assert not _material([(35, 30.0, 29.0, 100), (35, 20.0, 19.0, 100)])
    assert not _material([(35, 30.0, 24.0, 100)])
    assert not _material([(35, 30.0, 28.0, 1000), (35, 20.0, 18.0, 1000)])


def test_score_matches_independent_gaussian_conditional():
    # x_t = beta*z_(t-1)+white error, fixed initial context. Sensor-only
    # latent posterior from dense covariance, then direct conditional x.
    rng = np.random.default_rng(774)
    n, p, d, q = 252, 1, 1, 1
    v, phi, noise_a, noise_b, sig, beta = 1.3, 0.53, 0.4, 0.7, 0.8, 0.6
    t = np.arange(n)
    Z = v * phi ** np.abs(t[:, None] - t[None, :])
    latent = rng.multivariate_normal(np.zeros(n), Z)
    a = (latent + rng.normal(scale=np.sqrt(noise_a), size=n))[:, None]
    b = (latent + rng.normal(scale=np.sqrt(noise_b), size=n))[:, None]
    x = rng.normal(size=(n, d))
    x[2:, 0] = beta * latent[1:-1] + rng.normal(scale=np.sqrt(sig), size=n - 2)
    x[-2, 0] = np.nan
    a[-3, 0] = np.nan
    b[-4, 0] = np.nan
    S, F, Q = np.array([[v]]), np.array([[phi]]), np.array([[v * (1 - phi * phi)]])
    pars = (
        np.zeros(d),
        np.ones(d),
        np.zeros(q),
        np.zeros(q),
        S,
        F,
        Q,
        np.array([[noise_a]]),
        np.array([[noise_b]]),
        [(np.array([0.0, 0.0, beta]), 0.0, sig)],
    )
    stop = n - 5
    score = _score(pars, x, a, b, t, p, stop)
    assert score is not None
    # Direct latent posterior with partial actual sensor observations.
    va = np.isfinite(a[:, 0])
    vb = np.isfinite(b[:, 0])
    precision = np.linalg.inv(Z) + np.diag(va / noise_a + vb / noise_b)
    cov = np.linalg.inv(precision)
    h = np.where(va, a[:, 0], 0.0) / noise_a + np.where(vb, b[:, 0], 0.0) / noise_b
    mean = cov @ h
    # x rows t>=2, physical observed prior coordinates 0/1 independent.
    rows = np.flatnonzero(np.isfinite(x[:, 0]) & (t >= 2))
    obs = x[rows, 0]
    M = beta * mean[rows - 1]
    C = beta**2 * cov[np.ix_(rows - 1, rows - 1)] + sig * np.eye(len(rows))
    train = np.flatnonzero(rows < stop)
    held = np.flatnonzero(rows >= stop)
    V = C[np.ix_(train, train)]
    cross = C[np.ix_(held, train)]
    mh = M[held] + cross @ np.linalg.solve(V, obs[train] - M[train])
    ch = C[np.ix_(held, held)] - cross @ np.linalg.solve(V, cross.T)
    diff = obs[held] - mh
    expect = float(np.linalg.slogdet(ch)[1] + diff @ np.linalg.solve(ch, diff))
    assert abs(score - expect) < 1e-7


def test_scalar_dispatch_exact_and_vector_agreement():
    fg = frozenset({(0, 1, 1)})
    q1 = np.zeros(350)
    x = np.zeros((350, 2))
    with (
        patch(
            "scripts.genesis31_temporal_contract.joint_sparse_hypotheses",
            return_value=SimpleNamespace(edge_lags=fg, status="scalar_receipt"),
        ) as j,
        patch("scripts.genesis31_temporal_contract.joint_adaptive_hypotheses") as k,
    ):
        r = contract_hypotheses(x, q1, q1)
        assert (
            r.edge_lags == fg
            and r.status == "scalar_receipt"
            and r.selected_model == "scalar_J"
        )
        j.assert_called_once()
        k.assert_not_called()
    q2 = np.zeros((350, 2))
    same = AdaptiveStates(fg, "conditional_joint_adaptive_hypotheses_only")
    with (
        patch(
            "scripts.genesis31_temporal_contract.joint_adaptive_hypotheses",
            return_value=same,
        ) as k,
        patch("scripts.genesis31_temporal_contract._fit") as fit,
    ):
        r = contract_hypotheses(x, q2, q2)
        assert (
            r.edge_lags == fg
            and r.agreed_hypothesis == fg
            and r.selected_model == "vector_fixed"
        )
        assert k.call_count == 2
        fit.assert_not_called()


def test_split_no_held_transfer_calibration():
    rng = np.random.default_rng(92)
    n = 430
    raw = rng.normal(size=(n, 1))
    x = rng.normal(size=(n, 2))
    x[0, 0] = raw[0, 0]
    for i in range(1, n):
        x[i, 0] = 0.3 * x[i - 1, 0] + 0.7 * raw[i, 0]
    t = np.arange(n)
    kw = {
        "evidence_verified": True,
        "declared_poles": (0.3,),
        "recurrence_verified": True,
    }
    stop, end = 310, 400
    a = _fold_inputs(x, raw, t, (0,), stop, end, kw, 2)
    assert a is not None
    mutated = x.copy()
    mutated[stop:, 0] += 10
    altered = raw.copy()
    altered[stop:, 0] -= 2
    b = _fold_inputs(mutated, altered, t, (0,), stop, end, kw, 2)
    assert b is not None
    assert np.array_equal(a[0], b[0])
    assert np.array_equal(b[1][stop:end, 0], altered[stop:end, 0])


def test_vector_switch_uses_only_two_material_held_blocks():
    rng = np.random.default_rng(811)
    n = 400
    x = rng.normal(size=(n, 2))
    z = rng.normal(size=(n, 2))
    a = z + rng.normal(scale=0.1, size=z.shape)
    b = z + rng.normal(scale=0.1, size=z.shape)
    fg = frozenset({(0, 1, 1)})
    ag = frozenset({(1, 0, 1)})
    f = AdaptiveStates(fg, "conditional_joint_adaptive_hypotheses_only")
    g = AdaptiveStates(ag, "conditional_joint_adaptive_hypotheses_only")
    with (
        patch(
            "scripts.genesis31_temporal_contract.joint_adaptive_hypotheses",
            side_effect=[f, g],
        ),
        patch(
            "scripts.genesis31_temporal_contract._fit", return_value="trained"
        ) as fit,
        patch(
            "scripts.genesis31_temporal_contract._score",
            side_effect=[10.0, 6.0, 20.0, 15.0],
        ),
    ):
        r = contract_hypotheses(x, a, b)
        assert r.edge_lags == ag and r.selected_model == "vector_adaptive"
        assert r.disputed_hypothesis == fg | ag and not r.agreed_hypothesis
        assert [len(c.args[0]) for c in fit.call_args_list] == [280, 280, 340, 340]
    with (
        patch(
            "scripts.genesis31_temporal_contract.joint_adaptive_hypotheses",
            side_effect=[f, g],
        ),
        patch("scripts.genesis31_temporal_contract._fit", return_value="trained"),
        patch(
            "scripts.genesis31_temporal_contract._score",
            side_effect=[10.0, 6.0, 20.0, 21.0],
        ),
    ):
        r = contract_hypotheses(x, a, b)
        assert r.edge_lags == fg and r.selected_model == "vector_fixed"
