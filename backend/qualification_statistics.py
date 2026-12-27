"""Evaluation accounting; grouped policy checks are not IID deployment trials."""

from collections.abc import Mapping


def clustered_negative_controls(
    evaluated: Mapping[str, int],
    *,
    not_scored: Mapping[str, int],
    false_alarms: int,
    repeated_scenarios: int,
) -> dict:
    """Never issue a binomial deployment bound for these clustered, exposed controls.

    Count *detector invocations*, not labels present in a dataset. Retain repeated
    fixture invocations for run accounting but do not count them as population
    diversity. Failure to establish a rate is not evidence of a positive rate.
    """
    for value in [
        *evaluated.values(),
        *not_scored.values(),
        false_alarms,
        repeated_scenarios,
    ]:
        if type(value) is not int or value < 0:
            raise ValueError("nonnegative integer counts required")
    total = sum(evaluated.values())
    if false_alarms > total or repeated_scenarios > total:
        raise ValueError("count exceeds the number of executed checks")
    return {
        "detector_invocations": total,
        "detector_invocations_by_family": dict(evaluated),
        "label_only_records_excluded": dict(not_scored),
        "repeated_scenario_invocations_after_first": repeated_scenarios,
        "false_security_alarms_observed": false_alarms,
        "observed_invocation_fraction": false_alarms / total if total else None,
        "unique_independent_trials": None,
        "one_sided_95pct_clopper_pearson_upper_bound": None,
        "meets_le_0_1pct_statistical_bound": None,
        "qualification": "UNESTABLISHED: no independent representative deployment trials",
        "scope": "Diagnostic policy controls only. BGL/Hadoop routing disallows security escalation by construction; "
        "nearby windows share sources; validation data and repeated synthetic controls are included.",
    }
