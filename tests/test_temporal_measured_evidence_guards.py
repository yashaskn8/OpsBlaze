"""Finite timestamp bin, measured-only latent covariance, scoped graph guards."""

from fractions import Fraction
import numpy as np
from backend.investigator.temporal_latent import (
    _bin_irregular_series,
    discover_normal_latent_factors,
)
from backend.investigator.latent_discovery import (
    classify_common_cause_structure as classify,
)


def test_overflowed_bin_uses_exact_finite_mean():
    x = np.array(
        [
            [1.6e308, 1.6e308, 1.0],
            [1.6e308, 1.6e308, 2.0],
            [-1.6e308, 1.6e308, 3.0],
            [-1.6e308, 1.6e308, 4.0],
            [1.0, 1.6e308, 5.0],
            [0.0, 3.0, 6.0],
            [0.0, 4.0, 7.0],
            [0.0, 5.0, 8.0],
        ]
    )
    t = np.array([0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 2.0, 3.0])
    actual = _bin_irregular_series(x, t)
    for col in range(x.shape[1]):
        exact = float(
            sum((Fraction.from_float(float(v)) for v in x[:5, col]), Fraction()) / 5
        )
        assert actual[0, col] == exact
    assert np.all(np.isfinite(actual[:4]))
    assert np.array_equal(actual[1:4], x[5:])


def test_ordinary_same_bin_means_and_missing_values():
    x = np.array([[1.0, 2.0], [3.0, np.nan], [5.0, 6.0], [9.0, 10.0], [13.0, 14.0]])
    y = _bin_irregular_series(x, np.array([0.0, 0.0, 1.0, 2.0, 3.0]))
    assert np.array_equal(
        y[:4], np.array([[2.0, 2.0], [5.0, 6.0], [9.0, 10.0], [13.0, 14.0]])
    )
    assert np.isnan(y[4:]).all()


def test_shared_missingness_not_measured_factor():
    rng = np.random.default_rng(817)
    x = 100 + rng.normal(size=(400, 4))
    x[::3, :] = np.nan
    adj = [set(range(4)) - {i} for i in range(4)]
    actual = discover_normal_latent_factors(x, adj, set())
    oracle = discover_normal_latent_factors(x[np.isfinite(x).all(1)], adj, set())
    assert actual == oracle
    assert not actual.latent_factor_groups
    assert not actual.bidirected_edges
    assert not actual.normal_confounded_pairs


def test_measured_clique_survives_unrelated_missing_column():
    rng = np.random.default_rng(391)
    n = 500
    latent = rng.normal(size=n)
    x = np.column_stack([latent + rng.normal(scale=0.1, size=n) for _ in range(4)])
    scope = np.column_stack([x, np.full(n, np.nan)])
    adj = [set(range(4)) - {i} for i in range(4)] + [set()]
    actual = discover_normal_latent_factors(scope, adj, set())
    exact = discover_normal_latent_factors(x, adj[:4], set())
    assert actual.latent_factor_groups == exact.latent_factor_groups
    assert actual.bidirected_edges == exact.bidirected_edges
    assert actual.normal_latent_eigen_excess == 0.0
    assert actual.global_n_factors_bic == 0


def test_unavailable_clique_withholds_even_large_shared_offsets():
    x = np.full((200, 4), np.nan)
    x[:20] = np.arange(20)[:, None] + 100.0
    adj = [set(range(4)) - {i} for i in range(4)]
    r = discover_normal_latent_factors(x, adj, set())
    assert not r.latent_factor_groups and not r.bidirected_edges
    assert r.normal_latent_eigen_excess == 0.0
    assert r.global_n_factors_bic == 0


def test_common_root_requires_all_degraded_services_covered():
    base = dict(
        typed_local_faults={"root": "db"},
        healthy_services=set(),
        dependency_edges=[("a", "root"), ("b", "root")],
    )
    full = classify(degraded_services=["a", "b", "root"], **base)
    assert full["classification"] == "COMMON_DOWNSTREAM_ROOT" and full["identifiable"]
    assert full["affected_callers"] == ["a", "b"]
    partial = classify(degraded_services=["a", "b", "root", "orphan"], **base)
    assert not partial["identifiable"]
    more = classify(
        degraded_services=["a", "b", "root", "other"],
        **(base | {"typed_local_faults": {"root": "db", "other": "cpu"}}),
    )
    assert not more["identifiable"]


def test_only_distinct_valid_residuals_in_scope_are_evidence():
    scope = dict(
        degraded_services=["a", "b"],
        typed_local_faults={"a": "db", "b": "cpu", "outside": "disk"},
        healthy_services=set(),
        dependency_edges=[],
    )
    bad = classify(
        **scope,
        residual_correlations={
            ("a", "a"): 1.0,
            ("a", "b"): np.inf,
            ("a", "outside"): 0.9,
            ("b", "b"): np.nan,
        },
    )
    assert bad["classification"] == "INDEPENDENT_SIMULTANEOUS_FAULTS"
    assert bad["roots"] == [("a", "db"), ("b", "cpu")]
    good = classify(**scope, residual_correlations={("a", "b"): 0.7})
    assert not good["identifiable"] and good["correlated_pairs"] == [
        {"a": "a", "b": "b", "residual_corr": 0.7}
    ]


def test_conflicting_health_not_identifiable():
    r = classify(
        degraded_services=["a", "b"],
        typed_local_faults={"a": "db", "b": "cpu"},
        healthy_services={"a"},
        dependency_edges=[],
    )
    assert not r["identifiable"]
    assert r["classification"] == "INCIDENTAL_OR_INSUFFICIENT"
    assert r["minimal_discriminating_requests"][0]["targets"] == ["a"]
