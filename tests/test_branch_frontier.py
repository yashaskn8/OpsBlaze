"""Adversarial fixed-inventory controls for conditional multi-branch evidence."""

from copy import deepcopy

import pytest

from backend.evaluation.branch_frontier import assess_branch_frontiers
from backend.evaluation.failure_origin import upper_tail
from scripts.qualify_branch_frontiers import sample


def windows(kind):
    before, bi = sample("pre", "before", kind, 71)
    after, ai = sample("post", "after", kind, 72)
    return before, after, bi, ai


def assess(before, after, bi, ai):
    return assess_branch_frontiers(
        before,
        after,
        before_inventory=bi,
        after_inventory=ai,
    )


@pytest.mark.parametrize(
    ("kind", "censored"),
    [
        ("joint", 0),
        ("joint-missing", 4),
        ("joint-missing-root", 4),
        ("joint-unknown", 4),
    ],
)
def test_unequal_depth_branches_survive_missingness_when_evidence_suffices(
    kind, censored
):
    result = assess(*windows(kind))
    assert result["candidate_sites"] == ["json-service", "toml-service"]
    assert result["after_censored"] == censored
    if censored:
        assert sum(result["after_censoring_reasons"].values()) == censored
        assert result["next_evidence"]
    assert result["before_expected"] == result["after_expected"] == 80
    assert result["causal_certifications"] == []
    assert result["effects_authorized"] is False
    for finding in result["findings"]:
        assert finding["increase_bounds"][0] > 0
        assert len(finding["plan_sha256"]) == 64


@pytest.mark.parametrize(
    "kind", ["joint-censored", "joint-sparse", "healthy", "noise-rise"]
)
def test_insufficient_or_clean_observations_do_not_referral(kind):
    result = assess(*windows(kind))
    assert result["candidate_sites"] == []
    assert result["status"] == "INSUFFICIENT_EVIDENCE"
    assert result["causal_certifications"] == []
    if kind == "joint-censored":
        assert result["before_censored"] == 76
    if kind == "joint-sparse":
        assert result["after_censored"] == 76


def test_incomplete_leaf_never_becomes_a_caller_endpoint():
    before, after, bi, ai = windows("joint")
    after = [r for r in after if r[1] != "b"]
    result = assess(before, after, bi, ai)
    assert result["after_censored"] == 80
    assert result["after_censoring_reasons"] == {"MISSING_PLANNED_SPANS": 80}
    assert not result["candidate_sites"]


def test_order_and_trace_local_span_renaming_preserve_fixed_tree_cohort():
    before, after, bi, ai = windows("joint")
    truth = assess(before, after, bi, ai)

    def renamed(s):
        return None if s is None else "renamed-" + s

    after = [(r[0], renamed(r[1]), renamed(r[2]), *r[3:]) for r in after]
    ai = {
        t: tuple((renamed(s), renamed(p), service, op) for s, p, service, op in plan)
        for t, plan in ai.items()
    }
    result = assess(list(reversed(before)), list(reversed(after)), bi, ai)
    assert result == truth


def test_unmatched_fixed_plan_is_not_a_comparator():
    before, after, bi, ai = windows("joint")
    after = [(*r[:4], "different", *r[5:]) for r in after]
    ai = {
        t: tuple((s, p, service, "different") for s, p, service, _ in plan)
        for t, plan in ai.items()
    }
    result = assess(before, after, bi, ai)
    assert result["matched_cohorts"] == 0
    assert result["unmatched_before_cohorts"] == result["unmatched_after_cohorts"] == 1
    assert not result["candidate_sites"]


def test_contradictory_inventory_and_replayed_trace_fail_closed():
    before, after, bi, ai = windows("joint")
    changed = list(after)
    changed[0] = (*changed[0][:3], "wrong-service", *changed[0][4:])
    with pytest.raises(ValueError, match="contradicts"):
        assess(before, changed, bi, ai)
    with pytest.raises(ValueError, match="overlap"):
        assess(before, before, bi, bi)
    clone = deepcopy(ai)
    clone[next(iter(clone))] = (("a", "b", "x", "op"), ("b", "a", "y", "op"))
    with pytest.raises(ValueError, match="root"):
        assess(before, after, bi, clone)


def test_worst_case_change_tail_dominates_small_all_possible_completions():
    # Compare every allocation of missing trace observations. The screening
    # statistic is least favorable when missing pre is all failure and missing
    # post all clean. Check the association envelope too.
    for n in range(2, 6):
        for m in range(2, 6):
            for a in range(n + 1):
                for b in range(m + 1):
                    worst_change = upper_tail(a, b + 2, n + 2, m + 2)
                    for unknown_after in range(3):
                        for unknown_before in range(3):
                            trial = upper_tail(
                                a + unknown_after, b + unknown_before, n + 2, m + 2
                            )
                            assert worst_change + 1e-12 >= trial
                    for failed_missing in range(3):
                        healthy_missing = 2 - failed_missing
                        for leaf_missing in range(failed_missing + 1):
                            for background_missing in range(healthy_missing + 1):
                                trial = upper_tail(
                                    a + leaf_missing,
                                    b + background_missing,
                                    n + failed_missing,
                                    m + healthy_missing,
                                )
                                assert worst_change + 1e-12 >= trial


def test_rising_but_independent_handled_error_does_not_become_third_root():
    before, after, bi, ai = windows("joint")
    # Adversarially raise an independent handled-error channel in the incident
    # window. Its frequency is identical among the root-failed and clean cohorts.
    after = [
        (*r[:-1], "ERROR" if int(r[0].rsplit("-", 1)[1]) % 5 < 3 else "OK")
        if r[1] == "n"
        else r
        for r in after
    ]
    result = assess(before, after, bi, ai)
    assert result["candidate_sites"] == ["json-service", "toml-service"]
    assert result["withheld_comparisons"]["BACKGROUND_ASSOCIATION_UNRESOLVED"] >= 1
    assert "noise" not in result["candidate_sites"]


def test_all_observed_branch_endpoints_are_not_a_causal_certificate():
    # The exact same outcome pattern can also be produced by an unobserved
    # common cause. No local branch evidence can adjudicate that possibility.
    result = assess(*windows("joint"))
    assert len(result["candidate_sites"]) == 2
    assert result["scope"] == "CONDITIONAL_READ_ONLY_OBSERVED_BRANCH_FRONTIERS"
    assert not result["causal_certifications"] and result["effects_authorized"] is False
