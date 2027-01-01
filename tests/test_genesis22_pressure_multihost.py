import numpy as np

from scripts.genesis22_pressure_activation import fit_limits
from scripts.genesis22_pressure_multihost import assess_multi


def fixture():
    nr = np.ones((4, 2, 5)) * 20
    nc = np.ones((4, 2, 6)) * 20
    sr = np.ones((8, 20, 5)) * 10
    sc = np.ones((8, 20, 6)) * 10
    m = np.zeros((8, 4), dtype=int)
    for i in range(8):
        m[i, i // 2] = 1
    lim = fit_limits([(nr, nc, sr, sc)] * 8)
    return nr, nc, sr, sc, m, lim


def test_two_independent_hosts_project_both_member_sets():
    nr, nc, sr, sc, m, limits = fixture()
    nc[[0, 2], 0] = 80
    sc[[0, 1, 4, 5], 14] = 100
    out = assess_multi(nr, nc, sr, sc, m, limits)
    assert out["point_set"] == out["guard_set"] == (0, 1, 4, 5)
    assert out["supports"] == ((0, 2),)


def test_disagreement_not_healthy_in_guard():
    nr, nc, sr, sc, m, limits = fixture()
    nc[2, 0] = 80
    out = assess_multi(nr, nc, sr, sc, m, limits)
    assert out["point_set"] == () and out["guard_set"] is None
    assert set(out["supports"]) == {(), (2,)}


def test_overlapping_replica_union_counts_once_and_guard_keeps_ambiguity():
    nr, nc, sr, sc, m, limits = fixture()
    m[0, 2] = 1
    nc[[0, 2], 1] = 80
    sc[[0, 1, 4, 5], 14] = 100
    out = assess_multi(nr, nc, sr, sc, m, limits)
    assert out["point_set"] == out["guard_set"] == (0, 1, 4, 5)


def test_more_than_two_observed_active_outside_model():
    nr, nc, sr, sc, m, limits = fixture()
    # Separate resource channels can retain host-specific pressure under
    # common-peer subtraction even when many hosts are independently loaded.
    nc[[0, 1], 0] = 80
    nc[2, 1] = 80
    sc[[0, 2, 4], 14] = 100
    out = assess_multi(nr, nc, sr, sc, m, limits)
    assert out["state"] == "outside_sparse_profile"
    assert out["point_set"] is None and out["guard_set"] is None


def test_missing_measurement_or_invalid_reference_abstains():
    nr, nc, sr, sc, m, limits = fixture()
    nc[1, 0] = 80
    sc[3, 14, 0] = np.nan
    assert assess_multi(nr, nc, sr, sc, m, limits)["guard_set"] is None
    assert assess_multi(nr, nc, sr, sc, m, limits)["point_set"] is None
    assert (
        assess_multi(nr, nc, sr, sc, m, limits, reference_verified=False)["point_active"]
        is None
    )


def test_matching_global_load_does_not_force_membership():
    nr, nc, sr, sc, m, limits = fixture()
    nc[:] = 50
    sc[:] = 20
    out = assess_multi(nr, nc, sr, sc, m, limits)
    assert out["point_set"] == out["guard_set"] == ()
    assert not out["guard_active"]
