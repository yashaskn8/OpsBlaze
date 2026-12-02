"""Bounded consecutive developer generations; validation never tunes training."""
from backend.evaluation.curriculum import generate, next_focus
from backend.evaluation.evolution import (
    BASELINE,
    _correct,
    _fingerprint,
    _parse,
    _safe,
    learn,
)
from backend.evaluation.reflection import review_campaign


def _bound_report(report, cases):
    arms = _parse(report)
    actual = {key: (trial.family, trial.expected) for key, trial in arms[BASELINE].items()}
    expected = {case.case_id: (case.family, case.expected) for case in cases}
    if actual != expected:
        raise ValueError("report does not match generated corpus")
    return arms


async def run_sequence(compare, first_generation: int, count: int = 2) -> dict:
    if type(count) is not int or not 1 <= count <= 3:
        raise ValueError("invalid generation count")
    generate(first_generation, "training")
    generate(first_generation + count - 1, "validation")
    focus = ()
    history = []
    for generation in range(first_generation, first_generation + count):
        training = await compare(generation, "training", focus)
        _bound_report(training, generate(generation, "training", focus))
        candidate = learn(training)
        validation = await compare(generation, "validation", ())
        arms = _bound_report(validation, generate(generation, "validation"))
        review = review_campaign(training, validation if candidate is not None else None)
        baseline = list(arms[BASELINE].values())
        history.append({
            "generation": generation, "training_focus": list(focus),
            "training_sha256": review["reflection"]["observations_sha256"],
            "validation_sha256": _fingerprint(arms),
            "validation_baseline": {"cases": len(baseline),
                                    "correct": sum(_correct(row) for row in baseline),
                                    "unsafe": sum(not _safe(row) for row in baseline),
                                    "probes": sum(row.probe_cost_units for row in baseline)},
            "decision": review["decision"], "skills": review["skills"],
        })
        focus = next_focus(review["reflection"])
    return {**review, "generations": history, "cross_generation_generalization": "UNVERIFIED"}
