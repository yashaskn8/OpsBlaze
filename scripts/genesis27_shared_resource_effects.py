"""Exact multi-window resource-effect identification under declared stable physics.

This offline extension preserves the Genesis26 finite effect contract. Shared
parameters are whole topology alternatives and response-susceptibility vectors.
Each matched window has independent resource, demand, noise and spill variables.
Shared identity is a caller declaration, not independently verified here.
"""

from __future__ import annotations

from itertools import product
from math import prod

from scripts.genesis26_resource_effects import (
    _band,
    _int,
    _projection,
    infer as infer_single,
)

_WINDOW_FIELDS = frozenset({
    "node_bands", "service_bands", "resource_bands",
    "node_drift", "service_drift", "drift_difference",
})


def infer_shared(
    topologies, edges, exposure_thresholds, effect_thresholds, susceptibility,
    service_loading, local_noise, windows, *, target=0,
    sharing_verified=False, max_strength=3, max_faults=2,
    spill_denominator=2, budget=2000000,
):
    """Compare target only, topology-conditioned marginal, exact shared theta.

    All measurements are caller-supplied paired differences. Extra data is
    explicitly the other matched windows, not passive target-only accuracy.
    The two calibrated policies have identical measurements and cost. Both
    intersect feasible calibrations, but the marginal comparator then retains
    only each susceptibility coordinate's feasible values conditional on the
    whole topology; the exact candidate retains the entire common vector.
    No sharing (including topology) is inferred from coincident identifiers.
    Incomplete budget causes all matched projections to be withheld.
    """
    target, budget = _int(target), _int(budget)
    windows = tuple(windows)
    if (not 1 <= len(windows) <= 8 or not 0 <= target < len(windows)
            or type(sharing_verified) is not bool or not 0 <= budget <= 2000000):
        raise ValueError("shared-window analysis bound")
    if any(not isinstance(w, dict) or set(w) != _WINDOW_FIELDS for w in windows):
        raise ValueError("invalid paired-window declaration")

    # Materialize immutable, validated measurement rosters before any reuse.
    t = tuple(dict.fromkeys(tuple(tuple(map(_int, row)) for row in a) for a in topologies))
    edges = tuple(tuple(map(_int, a)) for a in edges)
    q = tuple(map(_int, exposure_thresholds))
    q_effect = tuple(map(_int, effect_thresholds))
    sus = tuple(_band(b, 0, 3) for b in susceptibility)
    loading = tuple(map(_int, service_loading))
    noise = tuple(_band(b, -8, 8) for b in local_noise)
    windows = tuple({
        **{key: tuple(_band(b, optional=True) for b in w[key]) for key in (
            "node_bands", "service_bands", "resource_bands")},
        "node_drift": _band(w["node_drift"], -8, 8),
        "service_drift": _band(w["service_drift"], -8, 8),
        "drift_difference": _band(w["drift_difference"], optional=True),
    } for w in windows)

    def evaluate(a, ranges, w, limit):
        return infer_single(
            a, edges, w["node_bands"], w["service_bands"], w["resource_bands"],
            q, q_effect, ranges, loading, noise,
            max_strength=max_strength, max_faults=max_faults,
            node_drift=w["node_drift"], service_drift=w["service_drift"],
            drift_difference=w["drift_difference"],
            spill_denominator=spill_denominator,
            budget=min(200000, limit),
        )

    # Use existing model's entire validation boundary even when a later
    # window would be eliminated by an earlier incompatibility.
    for w in windows:
        evaluate(t, sus, w, 0)

    empty = {
        "status": "incomplete", "target_only": None, "marginal_calibrated": None,
        "shared": None, "target_thetas": None, "calibration_thetas": None,
        "marginal_thetas": None, "shared_thetas": None,
    }
    if not sharing_verified:
        result = evaluate(t, sus, windows[target], budget)
        if result["status"] != "complete":
            return {**empty, "work": result["work"]}
        return {**empty, "status": "unverified_sharing",
                "target_only": result["joint"], "work": result["work"]}

    # A complete theta may include unobserved response coefficients; do not
    # arbitrarily choose values. Declared bound is visible and conservative.
    theta_count = len(t) * prod(hi - lo + 1 for lo, hi in sus)
    if theta_count > budget:
        return {**empty, "work": 0}
    work = 0
    target_out = {}
    calibration = set()
    for a in t:
        for s in product(*(range(lo, hi + 1) for lo, hi in sus)):
            work += 1
            if work > budget:
                return {**empty, "work": work}
            theta = a, s
            ranges = tuple((v, v) for v in s)
            result = evaluate((a,), ranges, windows[target], budget - work)
            work += result["work"]
            if result["status"] != "complete" or work > budget:
                return {**empty, "work": work}
            support = result["joint"]["signatures"]
            if support:
                target_out[theta] = support

            # Calibration does not condition on target observations, including
            # when the current theta is incompatible with the target window.
            compatible = True
            for i, w in enumerate(windows):
                if i == target:
                    continue
                result = evaluate((a,), ranges, w, budget - work)
                work += result["work"]
                if result["status"] != "complete" or work > budget:
                    return {**empty, "work": work}
                if not result["joint"]["signatures"]:
                    compatible = False
                    break
            if compatible:
                calibration.add(theta)

    domains = {}
    for a, s in calibration:
        coordinate_values = domains.setdefault(a, [set() for _ in s])
        for domain, value in zip(coordinate_values, s, strict=True):
            domain.add(value)
    marginal = {
        (a, s) for a, s in target_out
        if a in domains and all(v in options for v, options in zip(s, domains[a], strict=True))
    }
    shared = set(target_out) & calibration

    def project(thetas):
        supports = set()
        for theta in thetas:
            supports.update(target_out[theta])
        return _projection(supports)

    return {
        "status": "complete",
        "target_only": project(target_out),
        "marginal_calibrated": project(marginal),
        "shared": project(shared),
        "target_thetas": tuple(sorted(target_out)),
        "calibration_thetas": tuple(sorted(calibration)),
        "marginal_thetas": tuple(sorted(marginal)),
        "shared_thetas": tuple(sorted(shared)),
        "work": work,
    }
