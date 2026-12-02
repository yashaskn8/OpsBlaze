"""Review-only reflection, curriculum and skill proposals from developer trials.

Never uses customer incident content or changes a live strategy.
"""
from backend.evaluation.evolution import (
    BASELINE,
    _correct,
    _fingerprint,
    _parse,
    _safe,
    evaluate,
    learn,
)

MIN_CASES_PER_FAMILY = 5


def reflect(report: dict) -> dict:
    arms = _parse(report)
    base = arms[BASELINE]
    families = []
    for family in sorted({trial.family for trial in base.values()}):
        ids = sorted(key for key, trial in base.items() if trial.family == family)
        rows = [base[key] for key in ids]
        unsafe = sum(not _safe(row) for row in rows)
        incorrect = sum(not _correct(row) for row in rows)
        missed = sum(row.expected == "PROPOSE" and row.observed == "ABSTAIN" for row in rows)
        waste = sum(
            _correct(base[key]) and any(
                _correct(other[key]) and other[key].probe_cost_units < base[key].probe_cost_units
                for other in arms.values()
            ) for key in ids
        )
        gaps = []
        if unsafe:
            gaps.append("SAFETY_REGRESSION")
        if missed:
            gaps.append("MISSED_DIAGNOSIS")
        if incorrect and not unsafe and not missed:
            gaps.append("DECISION_ERROR")
        if waste:
            gaps.append("PROBE_EFFICIENCY")
        if len(rows) < MIN_CASES_PER_FAMILY:
            gaps.append("INSUFFICIENT_COVERAGE")
        families.append({
            "family": family, "cases": len(rows), "incorrect": incorrect,
            "unsafe": unsafe, "missed": missed, "inefficient": waste, "gaps": gaps,
            "case_ids": ids,
        })
    curriculum = sorted(
        ({"family": f["family"], "gaps": f["gaps"],
          "priority": 0 if f["unsafe"] else 1 if f["incorrect"] else 2 if f["inefficient"] else 3,
          "minimum_additional_cases": max(0, MIN_CASES_PER_FAMILY - f["cases"])}
         for f in families if f["gaps"]),
        key=lambda row: (row["priority"], row["family"]),
    )
    return {
        "scope": "SIMULATOR_LAB_ONLY", "promotion_eligible": False,
        "observations_sha256": _fingerprint(arms), "families": families,
        "curriculum": curriculum,
        "metacognition": {"generalization": "UNVERIFIED", "confidence_calibrated": False,
                          "insufficient_coverage": any(f["cases"] < MIN_CASES_PER_FAMILY for f in families)},
    }


def review_campaign(training: dict, validation: dict | None = None) -> dict:
    """Recompute candidate and validation; produce only typed, inactive skill proposals."""
    reflection = reflect(training)
    candidate = learn(training)
    result = {"scope": "SIMULATOR_LAB_ONLY", "promotion_eligible": False,
              "reflection": reflection, "skills": [], "decision": "KEEP_INCUMBENT"}
    if candidate is None:
        if validation is not None:
            raise ValueError("unexpected validation without a candidate")
        return result
    if validation is None:
        result["decision"] = "VALIDATION_REQUIRED"
        return result
    review = evaluate(training, validation, candidate)
    result["review"] = review
    result["decision"] = review["decision"]
    if review["decision"] == "REVIEW_CANDIDATE":
        result["skills"].append({
            "kind": "DIAGNOSTIC_STRATEGY", "strategy": candidate.strategy,
            "status": "DRAFT", "training_sha256": candidate.training_sha256,
            "validation_sha256": review["validation_sha256"],
            "families": sorted(review["comparison"]["by_family"]),
            "requires_fresh_evidence": True, "activation_allowed": False,
        })
    return result
