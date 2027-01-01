from dataclasses import replace

import numpy as np
import pytest

from scripts.genesis19_instrument import InstrumentContract, _quadratic_set, assess_edge


def test_observational_only_and_assumption_failures_leave_all_mechanisms_open():
    x = np.arange(200.0)
    c = InstrumentContract("assigned", "pair", 1, 2, True, True, True, True, True)
    for bad in [
        None,
        replace(c, origin=" "),
        replace(c, exclusion_justified=False),
        replace(c, independent_assignment=False),
        replace(c, additive_response=False),
        replace(c, correct_alignment=False),
        replace(c, stable_observation=False),
        replace(c, source_lag=-1),
        replace(c, instrument_lag=0),
    ]:
        assert assess_edge(x, 2 * x, instrument=x, contract=bad)["effect_set"] == [
            [None, None]
        ]
    assert assess_edge(x, 2 * x, contract=c)["status"] == "unresolved"


def test_interval_contains_mixed_negative_direct_despite_positive_association():
    rng = np.random.default_rng(8)
    h, z, e, f = rng.normal(size=(4, 2000))
    x = h + z + 0.2 * e
    y = -0.5 * x + 2 * h + 0.2 * f
    assert np.cov(x, y)[0, 1] > 0
    c = InstrumentContract("assigned", "pair", 1, 2, True, True, True, True, True)
    out = assess_edge(x, y, instrument=z, contract=c)
    assert out["status"] == "conditional_material_negative"
    assert out["secondary"] == "unexplained_source_residual_dependence"
    assert out["certified"] is False
    assert out["effect_set"][0][0] < -0.5 < out["effect_set"][0][1]
    assert assess_edge(x, y * 100, instrument=z, contract=c, margin=15)[
        "conditional_point"
    ] == pytest.approx(out["conditional_point"] * 100)


def test_missingness_shape_and_bad_margins():
    c = InstrumentContract("assigned", "pair", 1, 2, True, True, True, True, True)
    x = np.arange(150.0)
    assert (
        assess_edge(x[:8], x[:8], instrument=x[:8], contract=c)["status"]
        == "unresolved"
    )
    z = x.copy()
    z[42] = np.nan
    assert assess_edge(x, x, instrument=z, contract=c)["status"] == "unresolved"
    with pytest.raises(ValueError):
        assess_edge(x, x, instrument=x[:-1], contract=c)
    for value in [0, -1, np.inf, True]:
        with pytest.raises(ValueError):
            assess_edge(x, x, margin=value)


def test_invert_interval_exteriors_and_linear_halfspaces():
    assert _quadratic_set(1.0, 0.0, -1.0) == [[-1.0, 1.0]]
    assert _quadratic_set(-1.0, 0.0, 1.0) == [[None, -1.0], [1.0, None]]
    assert _quadratic_set(0.0, 0.0, -1.0) == [[None, None]]
    assert _quadratic_set(0.0, 0.0, 1.0) == []
    assert _quadratic_set(0.0, 1.0, -1.0) == [[None, 1.0]]
    assert _quadratic_set(0.0, -1.0, -1.0) == [[-1.0, None]]
