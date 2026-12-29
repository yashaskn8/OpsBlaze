"""Cross-method failures that must never be presented as confident evidence."""

from types import SimpleNamespace

import numpy as np
import pytest

from scripts import genesis3_collective as collective
from scripts import genesis3_mechanism, genesis3_sparse


@pytest.mark.parametrize("method", [genesis3_mechanism, genesis3_sparse])
def test_missing_identification_and_out_of_support_queries_fail_closed(method):
    data = np.random.default_rng(903).normal(size=(64 + 20 * 12, 10))
    fit, rest = data[:64], data[64:].reshape(20, 12, 10)
    cal, x = rest[:-1], rest[-1]
    edge = (((0, 1),),)
    with pytest.raises(ValueError, match="extrapolation"):
        method.localize(fit, cal, x * 1e12, edge)
    with pytest.raises(ValueError, match="graph"):
        method.localize(fit, cal, x, (None,))
    with pytest.raises(ValueError, match="parents"):
        method.localize(fit, cal, x, (tuple((i, 9) for i in range(9)),))

    # Binary parents are legitimate, but adding their square cannot supply
    # a separate contrast. The parent can still propagate a linear change.
    fit[:, 0] = np.sign(fit[:, 0])
    assert len(method.localize(fit, cal, x, edge).tail_fractions) == 10
    fit[:, 1] = 2 * fit[:, 0] + 3
    with pytest.raises(ValueError, match="variation|degenerate"):
        method.localize(fit, cal, x, edge)
    fit[:, 1] = 3
    with pytest.raises(ValueError, match="constant"):
        method.localize(fit, cal, x, edge)


def test_collective_needs_a_verified_optimum_and_complete_evidence(monkeypatch):
    with pytest.raises(ValueError, match="class sizes"):
        collective.panel({"x": {"tp": 2, "fn": 9, "tn": 12, "fp": 0}}, {}, ["x"])
    result = SimpleNamespace(status=1, success=False, message="time limit")
    monkeypatch.setattr(collective, "milp", lambda *args, **kwargs: result)
    with pytest.raises(RuntimeError, match="time limit"):
        collective.bounds(2, [(1, 0)], [])
    result.status, result.success, result.x = 0, True, np.zeros(10)
    with pytest.raises(ArithmeticError, match="unverified"):
        collective.bounds(2, [(1, 0)], [])


def test_distinct_or_changed_collective_decisions_are_never_treated_as_copies(
    monkeypatch,
):
    first, second = [collective.historical(key) for key in collective.PINS]
    key = next(iter(collective.PINS))
    monkeypatch.setitem(collective.PINS, key, "0" * 64)
    with pytest.raises(ValueError, match="historical"):
        collective.historical(key)
    monkeypatch.setattr(
        collective, "historical", lambda name: first if name == key else second
    )
    pair = second["primary_conditional_pair_differences"]["semantic:regularized"]
    pair["changed_alert_decisions"] = 1
    with pytest.raises(ValueError, match="distinct"):
        collective.study()
    pair["changed_alert_decisions"] = 0
    second["full_held_confusion_all_90_arms"]["semantic:family:logs"][
        "positive_alerts"
    ] = 1
    with pytest.raises(ValueError, match="constant"):
        collective.study()
