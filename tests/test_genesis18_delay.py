import numpy as np

from scripts.genesis18_delay import separated
from scripts.genesis18_innovation import innovations
from scripts.genesis18_sparse_delay import local_var


def test_irrelevant_missing_channel_does_not_discard_every_response():
    x = np.random.default_rng(5520).normal(size=(600, 5))
    x[:, 3] = np.nan
    x[2:, 0] += x[:-2, 2]
    x[5:, 1] -= x[:-5, 2]
    assert local_var(x) == {(2, 0, 2), (2, 1, 5)}
    assert not local_var(x[:18])
    assert not local_var(np.ones((120, 4)))


def test_serial_observation_and_endogenous_state_memory_are_distinct():
    x = np.random.default_rng(1709).normal(size=(750, 5))
    for i in range(2, len(x)):
        x[i, 1] += 0.65 * x[i - 1, 1]
        x[i, 2] += 0.55 * x[i - 1, 2] + 0.85 * x[i - 2, 0]
    x[2:, 1] += 0.85 * x[:-2, 0]
    x[:, 4] = np.nan
    assert innovations(x) == {(0, 1, 2), (0, 2, 2)}
    assert not innovations(x[:15])


def test_aligned_fork_is_separated_but_a_direct_connection_survives():
    rng = np.random.default_rng(19118)
    x = rng.normal(size=(700, 3))
    x[1:, 1] += x[:-1, 0]
    x[4:, 2] += x[:-4, 0]
    candidates = {(0, 1, 1), (0, 2, 4), (1, 2, 3)}
    assert separated(x, candidates) == {(0, 1, 1), (0, 2, 4)}
    x[3:, 2] += 0.7 * x[:-3, 1]
    assert separated(x, candidates) == candidates


def test_unobserved_or_unaligned_common_input_does_not_remove_an_edge():
    rng = np.random.default_rng(18)
    x = rng.normal(size=(200, 3))
    proposed = {(0, 1, 1), (0, 2, 4), (1, 2, 2)}
    assert separated(x, proposed) == proposed
    x[:, 0] = np.nan
    aligned = {(0, 1, 1), (0, 2, 4), (1, 2, 3)}
    assert separated(x, aligned) == aligned
    assert separated(x[:10], aligned) == aligned
