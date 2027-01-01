import numpy as np

from scripts.genesis23_graph_pressure import assess, fit_limits, sparse_node_pressure


def make(n=4):
    nr = np.ones((n, 2, 5)) * 20
    nc = np.ones((n, 2, 6)) * 20
    sr = np.ones((n * 3, 20, 5)) * 10
    sc = np.ones((n * 3, 20, 6)) * 10
    m = np.zeros((n * 3, n), dtype=int)
    for j in range(len(m)):
        m[j, j // 3] = 1
    lim = fit_limits([(nr, nc, sr, sc)] * 8)
    return nr, nc, sr, sc, m, lim


def test_three_hosts_two_sources_not_cancelled_by_shared_demand():
    nr, nc, sr, sc, m, lim = make(3)
    nc[:] = 40
    nc[:2, 0] = 80
    np.testing.assert_array_equal(
        sparse_node_pressure(nr, nc) > lim["node_cut"], [True, True, False]
    )
    # Only one independent service marker per direct host; avoid saturating
    # peer-pressure estimator by constructing >half as affected.
    sc[[0, 3], 14] = 100
    z = assess(nr, nc, sr, sc, m, [], lim)
    assert z["point_set"] == z["guard_set"] == (0, 1, 2, 3, 4, 5)


def test_upstream_spillover_preserves_alternative_direct_host_ambiguity():
    nr, nc, sr, sc, m, lim = make()
    nc[[0, 1], 0] = 70
    sc[[0, 3], 14] = 100
    out = assess(nr, nc, sr, sc, m, [(0, 3)], lim)
    assert out["point_set"] == (0, 1, 2, 3, 4, 5)
    assert out["guard_set"] is None
    assert set(out["supports"]) == {(0,), (0, 1)}
    assert out["guard_active"]


def test_graph_evidence_can_discriminate_unobserved_downstream_service():
    nr, nc, sr, sc, m, lim = make()
    nc[0, 0] = 80
    sc[[0, 3], 14] = 100
    a = assess(nr, nc, sr, sc, m, [(0, 3)], lim)
    assert a["guard_set"] == (0, 1, 2)
    b = assess(nr, nc, sr, sc, m, [], lim)
    assert b["state"] == "inconsistent_threshold_model" and b["guard_set"] is None


def test_node_only_benign_work_remains_possible_null():
    nr, nc, sr, sc, m, lim = make()
    nc[0, 0] = 80
    a = assess(nr, nc, sr, sc, m, [], lim)
    assert a["point_set"] == ()
    assert a["guard_set"] is None and set(a["supports"]) == {(), (0,)}


def test_shared_healthy_and_missing_graph_are_not_conflated():
    nr, nc, sr, sc, m, lim = make()
    nc[:] = 50
    sc[:] = 20
    assert assess(nr, nc, sr, sc, m, [], lim)["guard_set"] == ()
    assert assess(nr, nc, sr, sc, m, None, lim)["guard_set"] is None
    assert (
        assess(nr, nc, sr, sc, m, [], lim, reference_verified=False)["guard_set"]
        is None
    )
