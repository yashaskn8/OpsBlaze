"""Negative, fractional or boolean price tags must not grant extra observability."""

import pytest

from backend.investigator import causal_engine as ce


@pytest.mark.parametrize("price", [-1, 0, 0.5, True, "2", float("inf")])
def test_invalid_tariffs_are_rejected_before_observation(price):
    class Guarded(dict):
        def get(self, key, default=None):
            pytest.fail("read an observation before validating probe tariffs")

    with pytest.raises(ValueError, match="positive integer"):
        ce.run_bayesian_investigation(
            available_probes=Guarded(service_health=[], application_logs=[]),
            probe_costs={"application_logs": price},
        )


@pytest.mark.parametrize("name", ["max_probes", "max_cost_units"])
@pytest.mark.parametrize("bound", [-1, 1.5, True, float("nan")])
def test_reject_invalid_limits(name, bound):
    with pytest.raises(ValueError, match="nonnegative integer"):
        ce.run_bayesian_investigation(available_probes={}, **{name: bound})


def test_missing_records_still_cost_the_declared_price():
    result = ce.run_bayesian_investigation(
        available_probes={"service_health": [], "service_dependencies": []},
        probe_costs={"service_health": 3, "service_dependencies": 2},
        max_cost_units=4,
    )
    assert result["probed_kinds"] == ["service_health"]
    assert result["probe_cost_units"] == 3
    assert result["stopping_certificate"]["cost_saved_vs_exhaustive"] == 2
