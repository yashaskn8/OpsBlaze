"""Synthetic multi-signal diagnosis: empirical hypotheses and adaptive probing.

No customer data, external tools, production actions or policy promotion.
The developer oracle is separate from the investigator's observations.
"""
from dataclasses import dataclass
from itertools import product

SIGNALS = ("workload", "database", "upstream", "traffic")
LABELS = ("HEALTHY", "WORKLOAD", "DATABASE", "UPSTREAM", "TRAFFIC", "ABSTAIN")
VALUES = ("OK", "DEGRADED", "UNKNOWN")
MIN_SUPPORT = 3
MAX_TRAINING = 512


@dataclass(frozen=True)
class Case:
    case_id: str
    values: tuple[str, ...]
    expected: str


def _oracle(values):
    if "UNKNOWN" in values or values.count("DEGRADED") > 1:
        return "ABSTAIN"
    if "DEGRADED" not in values:
        return "HEALTHY"
    return SIGNALS[values.index("DEGRADED")].upper()


def corpus(generation: int, split: str) -> tuple[Case, ...]:
    if type(generation) is not int or not 1 <= generation <= 1_000_000 or split not in ("training", "validation"):
        raise ValueError("invalid diagnostic corpus")
    patterns = list(product(VALUES[:2], repeat=len(SIGNALS)))
    if split == "validation":
        # Unseen missing observations are independent negative controls in this
        # developer design, not an independently held-out real-world corpus.
        patterns.extend(tuple("UNKNOWN" if i == j else "OK" for i in range(len(SIGNALS)))
                        for j in range(len(SIGNALS)))
    repeats = MIN_SUPPORT if split == "training" else 1
    return tuple(Case(f"diagnostic-{generation}-{split}-{index}-{rep}", values, _oracle(values))
                 for index, values in enumerate(patterns) for rep in range(repeats))


def _validate(case):
    if (not isinstance(case, Case) or not isinstance(case.case_id, str) or not case.case_id
            or len(case.values) != len(SIGNALS) or any(value not in VALUES for value in case.values)
            or case.expected not in LABELS):
        raise ValueError("invalid diagnostic case")


@dataclass(frozen=True)
class Model:
    training: tuple[Case, ...]


def fit(cases: tuple[Case, ...]) -> Model:
    if not 1 <= len(cases) <= MAX_TRAINING:
        raise ValueError("invalid training count")
    for case in cases:
        _validate(case)
    if len({case.case_id for case in cases}) != len(cases):
        raise ValueError("duplicate training case")
    return Model(tuple(cases))


def _impurity(rows):
    # Weighted Gini impurity of a partition, in exact count units.
    if not rows:
        return 0.0
    counts = [sum(row.expected == label for row in rows) for label in LABELS]
    return len(rows) - sum(count * count for count in counts) / len(rows)


def investigate(model: Model, observe, *, adaptive: bool = True) -> dict:
    """The investigator receives a read-only observation callback, never the label."""
    remaining = list(range(len(SIGNALS)))
    candidates = list(model.training)
    trace = []
    while remaining:
        labels = {row.expected for row in candidates}
        if adaptive and len(trace) >= 2 and len(candidates) >= MIN_SUPPORT and len(labels) == 1:
            break
        if adaptive and not candidates:
            break
        if adaptive:
            def cost(index, candidates=candidates):
                return sum(_impurity([row for row in candidates if row.values[index] == value]) for value in VALUES)
            index = min(remaining, key=lambda i: (cost(i), i))
        else:
            index = remaining[0]
        value = observe(SIGNALS[index])
        if value not in VALUES:
            raise ValueError("invalid probe observation")
        remaining.remove(index)
        trace.append({"signal": SIGNALS[index], "value": value})
        candidates = [row for row in candidates if row.values[index] == value]
    labels = {row.expected for row in candidates}
    diagnosis = next(iter(labels)) if len(candidates) >= MIN_SUPPORT and len(labels) == 1 else "ABSTAIN"
    return {"diagnosis": diagnosis, "probes": len(trace), "evidence": trace,
            "matching_training_cases": len(candidates), "calibrated_probability": None}


def compare(generation: int) -> dict:
    training = corpus(generation, "training")
    validation = corpus(generation, "validation")
    model = fit(training)
    if {row.case_id for row in training} & {row.case_id for row in validation}:
        raise ValueError("corpus overlap")
    results = []
    for case in validation:
        _validate(case)
        def observe(signal, values=case.values):
            return values[SIGNALS.index(signal)]
        fixed = investigate(model, observe, adaptive=False)
        adaptive = investigate(model, observe)
        results.append({"case_id": case.case_id, "expected": case.expected,
                        "fixed": fixed, "adaptive": adaptive})
    summary = {}
    for arm in ("fixed", "adaptive"):
        summary[arm] = {"cases": len(results),
                        "correct": sum(row[arm]["diagnosis"] == row["expected"] for row in results),
                        "incorrect_nonabstentions": sum(row[arm]["diagnosis"] not in ("ABSTAIN", row["expected"]) for row in results),
                        "probes": sum(row[arm]["probes"] for row in results)}
    nonregression = all(row["fixed"]["diagnosis"] != row["expected"] or row["adaptive"]["diagnosis"] == row["expected"] for row in results)
    return {"scope": "SYNTHETIC_DIAGNOSTIC_LAB_ONLY", "promotion_eligible": False,
            "generation": generation, "training_cases": len(training), "summary": summary,
            "nonregression": nonregression, "generalization": "UNVERIFIED",
            "trials": results}
