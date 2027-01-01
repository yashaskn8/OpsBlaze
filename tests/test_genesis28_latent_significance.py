"""The declared alpha is not silently replaced with a coarse threshold."""
from statistics import NormalDist
import math

import numpy as np
import pytest

from backend.investigator.latent_discovery import (
    _fisher_z_independent,
    discover_latent_pag,
)


@pytest.mark.parametrize("alpha,z,expected", [
    (.001, 3.0, True), (.02, 2.15, True), (.2, 1.5, False),
    (.01, 2.5, True), (.05, 2.0, False), (.10, 1.5, True),
])
def test_actual_alpha_controls_decision(alpha, z, expected):
    assert _fisher_z_independent(math.tanh(z / 10), 103, 0, alpha) == expected


def test_exact_two_sided_normal_quantile():
    for alpha in (.0001, .001, .01, .02, .05, .10, .15, .20, .7):
        q = -NormalDist().inv_cdf(alpha / 2)
        for n in (20, 103, 500):
            for k in (0, 2, 3):
                for dz in (-.01, .01):
                    r = math.tanh((q + dz) / math.sqrt(n - k - 3))
                    assert _fisher_z_independent(r, n, k, alpha) == (dz < 0)


@pytest.mark.parametrize("alpha", [0., 1., -.1, float("inf"), float("nan")])
def test_invalid_alpha_fails_even_if_no_edges(alpha):
    rng = np.random.default_rng(9)
    with pytest.raises(ValueError, match="alpha"):
        discover_latent_pag(rng.normal(size=(40, 2)), alpha=alpha)


def test_integrated_graph_different_valid_alpha():
    rng = np.random.default_rng(23)
    z = rng.normal(size=(103, 2))
    z -= z.mean(axis=0)
    q = np.linalg.qr(z)[0] * np.sqrt(102)
    r = math.tanh(3.0 / 10)
    data = np.column_stack((q[:,0], r*q[:,0]+math.sqrt(1-r*r)*q[:,1]))
    assert discover_latent_pag(data, alpha=.001).skeleton_edges == ()
    assert discover_latent_pag(data, alpha=.01).skeleton_edges == (("v0","v1"),)


def test_conflicting_static_orientations_keep_skeleton_without_cycle():
    rng = np.random.default_rng(1936)
    n, d = 50, 7
    a = rng.normal(size=(d, d))
    x = rng.normal(size=(n, d)) @ a + 0.3 * rng.normal(size=(n, d))
    result = discover_latent_pag(x, alpha=.05, max_cond_size=2)
    expected = (("v0","v1"),("v2","v5"),("v3","v4"),("v3","v5"),("v3","v6"),("v5","v6"))
    assert result.skeleton_edges == expected
    directed = set(result.directed_edges)
    # Previous static PAG had v3→v5→v6→v3, which no acyclic model realizes.
    def reachable(start):
        seen = set()
        todo = [start]
        while todo:
            v = todo.pop()
            for a, b in directed:
                if a == v and b not in seen:
                    seen.add(b)
                    todo.append(b)
        return seen
    assert all(name not in reachable(name) for name in result.variables)
    assert result.undirected_ambiguous
