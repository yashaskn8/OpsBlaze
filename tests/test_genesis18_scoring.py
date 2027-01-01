from dataclasses import replace
from datetime import timedelta

import numpy as np
import pytest

from scripts.genesis18_batch import D, Meter, reusable, systems
from scripts.genesis18_calibration import BUDGETS, measure, split_indices, transport
from scripts.genesis18_hotel import counters, diagnose, select
from scripts.genesis18_policy import H, contingent, investigate, worlds
from scripts.genesis18_policy_eval import NOW, stress


def test_topology_snapshot_scope_and_full_price_first_read():
    binding, menu, prices, _ = next(systems("bf"))[0]
    record = menu[D][0]
    assert reusable(binding, binding, record, NOW)
    for key in ("tenant", "service", "revision", "source", "collector"):
        assert not reusable(binding, replace(binding, **{key: "another"}), record, NOW)
    assert not reusable(binding, binding, record, NOW + timedelta(days=2))
    assert not reusable(binding, binding, replace(record, payload={}), NOW)
    assert not reusable(binding, binding, replace(record, availability="MISSING"), NOW)
    cold = Meter(menu, None, prices, 1, prices[D])
    assert cold[D] == cold.get(D) and cold.spent == prices[D]
    with pytest.raises(ValueError):
        cold[H]
    warm = Meter(menu, record, prices, 1, prices[H])
    assert warm[D] == [record] and warm[H] == menu[H]
    assert warm.paid == [H] and warm.spent == prices[H]


def test_cgroup_projection_excludes_intervention_and_placement():
    metrics = counters(
        "index,a_pod_function_IPC_unknown_unknown_semantic,noise_job_stressor_IPC_mem_a_semantic,a_pod_function_IPC_mem_a_semantic,a_pod_function_cpu_utilization_unknown_unknown_value\n0,2,7,9,4\n"
    )
    assert list(metrics) == [("a", "IPC")]
    assert metrics["a", "IPC"].tolist() == [2.0]
    with pytest.raises(ValueError):
        counters(
            "index,a_p_function_IPC_unknown_unknown_semantic,a_q_function_IPC_unknown_unknown_semantic\n0,1,2\n"
        )


def test_score_invariance_and_absent_telemetry():
    ref = np.random.default_rng(77).lognormal(1, 0.03, (12, 20, 13))
    x = ref.copy()
    x[4] *= 4
    x[8] = np.nan
    result = diagnose(ref, x)
    flipped = diagnose(ref[::-1], x[::-1])
    for key, v in result.items():
        assert not np.isfinite(v[8])
        np.testing.assert_allclose(v, flipped[key][::-1], equal_nan=True)
        assert 8 not in select(v)
    assert not select(np.ones(21))
    assert not select(np.full(21, np.nan))


def test_no_outcomes_has_no_information_and_reserve_never_trains():
    x = np.linspace(-3, 3, 1400)
    for budget in BUDGETS:
        i, r = split_indices(x, budget, True)
        assert len(set(i) | set(r)) == budget
        assert set(i).isdisjoint(r)
    p = np.array([0.2, 0.9, 0.99, 0.8, 0.1])
    np.testing.assert_array_equal(transport(p[:0], p[:0], p), p)
    assert measure(p, np.ones(5), p[:0], p[:0])[5:7].tolist() == [1, 0]
    assert np.all(transport(p, np.zeros(len(p)), p) < p)


def test_conditional_policy_and_no_future_reads():
    # After seeing sensor 0, its pattern identifies which remaining sensor to pay for.
    prior = {(0, 1): 0.5, (2, 0): 0.5}
    value, hits, cost, first = contingent(prior, [1, 1, 1], 2, 2)
    assert (value, hits, cost, first) == (1.0, 2.0, -2.0, 0)
    assert contingent(prior, [1, 2, 2], 2, 2)[0] == 0
    assert sum(
        worlds([set(), set()], [False, True], ("x", "y")).values()
    ) == pytest.approx(1)

    class Guard(dict):
        def __getitem__(self, key):
            assert key == H
            return super().__getitem__(key)

    _, menu, tariff, _ = next(stress("1"))
    out = investigate(Guard(menu), tariff, 1, 1, NOW)
    assert out["probe_cost_units"] == 1 and out["probed_kinds"] == [H]
    with pytest.raises(ValueError):
        investigate(menu, {**tariff, H: False}, 4, 10, NOW)
