import pytest

from backend.evaluation.causal_login_risk import LoginObservation
from backend.evaluation.login_context_prior import LoginContextPrior


def e(u="a", c="A", a="N", b="F", d="m", ok=True):
    return LoginObservation(u, c, a, b, d, ok)


def test_prior_uses_only_prior_buckets_and_no_identity():
    s = LoginContextPrior()
    seed = [e()] * 1100 + [e(c="B", a="S", ok=False)] * 30
    assert all(v is None for v in s.observe_minute(10, seed))
    got = s.observe_minute(
        11, [e("new"), e("other", c="B", a="S"), e("other", c="B", a="S", ok=False)]
    )
    assert got[0] == 0 and got[1] > 0 and got[2] is None
    assert all("new" not in key and "other" not in key for key in s.cells)


def test_unknown_and_decayed_evidence_do_not_attribute_risk():
    s = LoginContextPrior()
    s.observe_minute(0, [e()] * 1100)
    assert s.observe_minute(1, [e("a", None, None, None, None)]) == [None]
    assert s.observe_minute(10080 * 40, [e()]) == [None]


def test_bucket_order_is_stable_and_bad_batches_cannot_mutate():
    a, b = LoginContextPrior(max_cells=32), LoginContextPrior(max_cells=32)
    rows = [e(c=str(i), a=str(i)) for i in range(55)]
    a.observe_minute(5, rows)
    b.observe_minute(5, reversed(rows))
    assert a.cells == b.cells and a.evictions and len(a.cells) == 32
    for t, rs in (
        (5, [e()]),
        (True, [e()]),
        (7, [e(), None]),
        (7, []),
        (7, [e()] * 20001),
    ):
        with pytest.raises(ValueError):
            a.observe_minute(t, rs)
    assert a.cells == b.cells and a.global_cell == b.global_cell
