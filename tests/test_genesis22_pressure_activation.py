import numpy as np
import pytest

from scripts.genesis22_pressure_activation import (
    assess,
    fit_limits,
    node_pressure,
    service_pressure,
)


def fixture():
    nr = np.ones((4, 2, 5)) * 20
    nc = np.ones((4, 2, 6)) * 20
    sr = np.ones((8, 20, 5)) * 10
    sc = np.ones((8, 20, 6)) * 10
    m = np.zeros((8, 4), dtype=int)
    for i in range(8):
        m[i, i // 2] = 1
    return nr, nc, sr, sc, m


def test_common_demand_no_spurious_activation():
    nr, nc, sr, sc, m = fixture()
    limits = fit_limits([(nr, nc, sr, sc)] * 8)
    nc[:] = 60
    sc[:] = 30
    np.testing.assert_array_equal(node_pressure(nr, nc), np.zeros(4))
    a = assess(nr, nc, sr, sc, m, limits)
    assert a["node_set"] == () and a["joint_set"] == ()


def test_genuine_two_source_host_and_membership():
    nr, nc, sr, sc, m = fixture()
    limits = fit_limits([(nr, nc, sr, sc)] * 8)
    nc[2, 0] = 80
    sc[4:6, 0] = 1
    sc[4:6, 14] = 100
    sc[4:6, 11] = 50
    a = assess(nr, nc, sr, sc, m, limits)
    assert a["node_active"] and a["joint_active"]
    assert a["node_set"] == a["joint_set"] == (4, 5)
    # Remove service-level corroboration; node and joint distinct.
    sc[:] = 10
    a = assess(nr, nc, sr, sc, m, limits)
    assert a["node_set"] == (4, 5) and a["joint_set"] == ()


def test_unknown_reference_and_missing_host_fail_closed():
    nr, nc, sr, sc, m = fixture()
    limits = fit_limits([(nr, nc, sr, sc)] * 8)
    assert (
        assess(nr, nc, sr, sc, m, limits, reference_verified=False)["node_active"]
        is None
    )
    nc[2, 0] = np.nan
    assert assess(nr, nc, sr, sc, m, limits)["node_set"] is None


def test_missing_service_does_not_turn_joint_into_null():
    nr, nc, sr, sc, m = fixture()
    limits = fit_limits([(nr, nc, sr, sc)] * 8)
    nc[0, 0] = 80
    sc[0, 1, 0] = np.nan
    a = assess(nr, nc, sr, sc, m, limits)
    assert a["node_active"] and a["joint_active"] is None
    assert a["joint_set"] is None


def test_cost_per_instruction_cancels_scaling_and_ipc_gain_not_pressure():
    _, _, a, b, _ = fixture()
    b[0, [3, 8, 9, 10, 16, 17, 18, 19]] *= 5
    b[0, 0] *= 5
    assert service_pressure(a, b)[0] == pytest.approx(0.0)


def test_host_and_service_permutation_equivariance():
    nr, nc, sr, sc, m = fixture()
    limits = fit_limits([(nr, nc, sr, sc)] * 8)
    nc[3, 1] = 80
    sc[6:8, 14] *= 4
    a = assess(nr, nc, sr, sc, m, limits)
    hp = np.array([3, 2, 0, 1])
    sp = np.array([5, 7, 1, 0, 6, 4, 2, 3])
    b = assess(nr[hp], nc[hp], sr[sp], sc[sp], m[sp][:, hp], limits)
    assert a["node_set"] == tuple(sorted(sp[list(b["node_set"])]))
    assert a["joint_set"] == tuple(sorted(sp[list(b["joint_set"])]))
