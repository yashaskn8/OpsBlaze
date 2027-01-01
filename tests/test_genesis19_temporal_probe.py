import numpy as np
import pytest

from scripts.genesis19_temporal_probe import chain_probe


def case(state):
    rng = np.random.default_rng(184)
    x = rng.normal(size=(2400, 6))
    src, mid, child = 4, 5, 1
    for i in range(1, len(x)):
        x[i, src] += -0.4 * x[i - 1, src]
    x[3:, mid] += 1.2 * x[:-3, src]
    if state:
        for i in range(1, len(x)):
            x[i, mid] += 0.75 * x[i - 1, mid]
    x[2:, child] -= 1.15 * x[:-2, mid]
    if not state:
        for i in range(1, len(x)):
            x[i, mid] += 0.75 * x[i - 1, mid]
    x[:, 0] = np.nan  # Completely absent unrelated channel must not veto the probe.
    return x


@pytest.mark.parametrize(
    "state,expected", [(False, "observation_filter"), (True, "physical_state")]
)
def test_tail_on_matched_ticks_under_opposite_sign_paths(state, expected):
    x = case(state)
    rng = np.random.default_rng(88)
    keep = rng.random(len(x)) > 0.07
    x[rng.random(x.shape) < 0.05] = np.nan
    before = x.copy()
    out = chain_probe(
        x[keep],
        4,
        5,
        1,
        3,
        2,
        assumptions_verified=True,
        timestamps=np.arange(len(x))[keep],
    )
    assert out.preference == expected
    assert min(out.observed_pairs) > 500
    np.testing.assert_array_equal(x, before)


def test_missing_scope_is_not_evidence():
    x = case(False)
    out = chain_probe(x, 4, 5, 1, 3, 2, assumptions_verified=False)
    assert out.preference == "unresolved"
    assert out.reason == "scope_not_established"


def test_absent_child_is_not_an_observed_negative():
    x = case(True)
    x[:, 1] = np.nan
    out = chain_probe(x, 4, 5, 1, 3, 2, assumptions_verified=True)
    assert out.preference == "unresolved"
    assert out.observed_pairs[-1] == 0


def test_unsupported_clock_and_duplicate_channels():
    x = case(True)
    t = np.arange(len(x), dtype=float)
    t[11] += 0.05
    out = chain_probe(x, 4, 5, 1, 3, 2, timestamps=t, assumptions_verified=True)
    assert (out.preference, out.reason) == ("unresolved", "off_grid_timestamps")
    with pytest.raises(ValueError, match="distinct"):
        chain_probe(x, 4, 5, 4, 3, 2, assumptions_verified=True)
