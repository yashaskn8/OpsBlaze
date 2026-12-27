import pytest

from backend.evaluation.causal_login_risk import LoginObservation, LoginRiskReplay


def row(user="demo", country="X", asn="1", browser="A", device="m", success=True):
    return LoginObservation(user, country, asn, browser, device, success)


def test_equal_time_never_sees_contemporaneous_attempts():
    r = LoginRiskReplay()
    assert r.observe_batch(1, [row(), row()]) == [None, None]
    clean = r.observe_batch(2, [row(), row(success=False)])
    assert clean == [(0.0, 0.0), None]
    assert r.observe_batch(3, [row()])[0][1] > 0
    with pytest.raises(ValueError):
        r.observe_batch(3, [row()])


def test_missing_fields_do_not_become_novel_and_scopes_do_not_join():
    r = LoginRiskReplay(max_users=1)
    r.observe_batch(1, [row(), row()])
    assert r.observe_batch(
        2, [row(country=None, asn=None, browser=None, device=None)]
    ) == [(0.0, 0.0)]
    assert r.observe_batch(3, [row(user="other")]) == [None]
    assert r.evictions == 1 and r.observe_batch(4, [row()]) == [None]


def test_invalid_batch_is_atomic_and_no_authority_is_returned():
    r = LoginRiskReplay()
    for x in (float("nan"), True, "1"):
        with pytest.raises(ValueError):
            r.observe_batch(x, [row()])
    for bad in ([], [row(), None], [row()] * 20001):
        with pytest.raises(ValueError):
            r.observe_batch(1, bad)
    assert not r.users and r.last_time is None
    with pytest.raises(ValueError):
        row(success=1)
    with pytest.raises(ValueError):
        row(browser="a" * 129)
    r.observe_batch(1, [row(), row()])
    a = r.observe_batch(2, [row(country="Y", asn="2", browser="B", device="d")])[0]
    assert a[1] > a[0] > 0


def test_workload_threshold_does_not_split_ties_or_omit_abstainers():
    import numpy as np

    from scripts.qualify_omega_xiii_rba import metrics, threshold

    y = np.array([True, False, False, False, False])
    a = np.array([0.9, 0.7, 0.7, 0.3, -1])
    d = np.array([1, 1, 2, 2, 2])
    assert threshold(a, y, 250) is None
    assert threshold(a, y, 500) == 0.7
    result = metrics(a, y, d, None)
    assert (result["fn"], result["fp"], result["tn"]) == (1, 0, 4)
    assert result["recall_including_abstentions"] == 0
    assert result["precision"] is None


def test_bounded_history_update_is_order_stable_for_equal_timestamp():
    a = LoginRiskReplay()
    b = LoginRiskReplay()
    peers = [row(country=f"region-{i}") for i in range(12)]
    a.observe_batch(1, peers)
    b.observe_batch(1, reversed(peers))
    assert a.observe_batch(2, [row(country="region-1")]) == b.observe_batch(
        2, [row(country="region-1")]
    )
    with pytest.raises(ValueError):
        a.observe_batch(10**1500, [row()])
    with pytest.raises(ValueError):
        row(user=" ")
    with pytest.raises(ValueError):
        row(country=" ")
