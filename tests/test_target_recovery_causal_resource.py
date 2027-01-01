"""Real measurement costs and independent reference eligibility."""

import pytest

from scripts.genesis29_resolution_acquisition import plan as prior
from scripts.target_recovery_causal_resource import plan

CONTROL = {
    "name": "demand",
    "kind": "demand_reference",
    "loading": 1,
    "noise": (0, 0),
    "no_spill": True,
    "nonexposed": True,
    "same_window": True,
    "calibration_verified": True,
}


def _profile():
    # Either x=1 or x=2 fits. Above-threshold response is governed by e,
    # even if a resource read would identify x and its exposure.
    return {
        "topologies": (((1,),),),
        "edges": (),
        "node_bands": ((1, 2),),
        "service_bands": ((2, 2),),
        "resource_bands": ((1, 2),),
        "exposure_thresholds": (2,),
        "effect_thresholds": (1,),
        "susceptibility": ((0, 2),),
        "service_loading": (1,),
        "local_noise": ((0, 0),),
        "node_drift": (0, 0),
        "service_drift": (0, 2),
        "menu": (CONTROL, {"name": "resource", "kind": "resource", "index": 0}),
    }


def _follow(tree, readings):
    used = []
    while tree["action"] is not None:
        used.append(tree["action"])
        tree = tree["children"][readings[tree["action"]]]
    return {s[2] for s in tree["projection"]["signatures"]}, used


def test_same_all_effect_alternatives_with_fewer_paid_observations():
    kw = _profile()
    original = prior(**kw)["optimal"]
    result = plan(**kw)["optimal"]
    assert result["profile_read_sum"] < original["profile_read_sum"]
    assert result["resolved_effect_profiles"] == original["resolved_effect_profiles"]
    for x, y in ((1, 0), (1, 1), (1, 2), (2, 0), (2, 2)):
        values = {"resource": x, "demand": y}
        a, old = _follow(original, values)
        b, new = _follow(result, values)
        assert a == b
        assert len(new) <= len(old)
        assert b == {() if y == 2 else (0,)}


@pytest.mark.parametrize(
    "flag", ["no_spill", "nonexposed", "same_window", "calibration_verified"]
)
def test_unverified_reference_cannot_narrow_effects(flag):
    kw = _profile()
    result = plan(**{**kw, "menu": ({**CONTROL, flag: False},)})
    assert result["unavailable_actions"] == ("demand",)
    assert result["optimal"]["action"] is None
    assert result["before"]["necessary_effect"] == ()
    assert result["before"]["possible_effect"] == (0,)


def test_exhaustion_preserves_withholding():
    assert plan(**_profile(), budget=1) == prior(**_profile(), budget=1)


def test_no_singletons_still_retains_measurement_that_narrows_effects():
    kw = _profile()
    # The unobserved second service is always ambiguous. The calibrated
    # control resolves the first one on all branches.
    for key in (
        "exposure_thresholds",
        "effect_thresholds",
        "susceptibility",
        "service_loading",
        "local_noise",
    ):
        kw[key] *= 2
    kw["topologies"] = (((1,), (1,)),)
    kw["service_bands"] = ((2, 2), None)
    kw["menu"] = (CONTROL,)
    tree = plan(**kw)["optimal"]
    assert tree["resolved_effect_profiles"] == 0
    assert tree["action"] == "demand"
    assert tree["projection"]["effect_sets"] == 4
    assert all(v["projection"]["effect_sets"] == 2 for v in tree["children"].values())
    assert tree["children"][0]["projection"]["necessary_effect"] == (0,)
    assert tree["children"][2]["projection"]["possible_effect"] == (1,)


def test_reference_and_missing_service_jointly_inform_effects():
    # Workload reference alone cannot identify an unmeasured service.
    # The pair can. A myopic stopping criterion would miss this.
    kw = _profile()
    kw["service_bands"] = (None,)
    kw["menu"] = (CONTROL, {"name": "service", "kind": "service", "index": 0})
    tree = plan(**kw)["optimal"]
    assert tree["resolved_effect_profiles"] > 0
    assert tree["max_reads"] == 2
    assert _follow(tree, {"service": 2, "demand": 2})[0] == {()}
    assert _follow(tree, {"service": 2, "demand": 0})[0] == {(0,)}
