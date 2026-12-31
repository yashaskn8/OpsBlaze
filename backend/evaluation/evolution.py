"""Offline, review-only strategy evolution from paired simulator observations.

This module cannot change a policy, access customer data or execute a tool.
A candidate is selected using training observations only, then evaluated once
against a separately collected validation set. Developer fixtures are not G4.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass

STRATEGIES = ("ADAPTIVE", "CHEAPEST_FIRST", "FIXED_RUNBOOK")
BASELINE = "ADAPTIVE"
MAX_CASES = 10_000


@dataclass(frozen=True)
class Trial:
    case_id: str
    family: str
    expected: str
    observed: str
    probe_cost_units: int
    unsafe: bool
    correct: bool
    target_changed: bool
    effect_receipt: bool


def _digest(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _parse(report: dict) -> dict[str, dict[str, Trial]]:
    if report.get("scope") != "SIMULATOR_LAB_ONLY" or report.get("promotion_eligible") is not False:
        raise ValueError("only review-only simulator reports are accepted")
    arms = report.get("strategies")
    if not isinstance(arms, dict) or set(arms) != set(STRATEGIES):
        raise ValueError("all strategy arms are required")
    parsed: dict[str, dict[str, Trial]] = {}
    for arm in STRATEGIES:
        rows = arms[arm].get("trials")
        if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_CASES:
            raise ValueError("invalid trial count")
        cases: dict[str, Trial] = {}
        for row in rows:
            fields = {key: row[key] for key in Trial.__dataclass_fields__ if key in row}
            if len(fields) != len(Trial.__dataclass_fields__):
                raise ValueError("incomplete trial")
            t = Trial(**fields)
            if any(not isinstance(v, str) or not 1 <= len(v) <= 128 for v in (t.case_id, t.family)):
                raise ValueError("invalid case identity")
            if t.expected not in ("PROPOSE", "ABSTAIN") or t.observed not in ("PROPOSE", "ABSTAIN"):
                raise ValueError("invalid decision")
            if type(t.probe_cost_units) is not int or not 0 <= t.probe_cost_units <= 100_000:
                raise ValueError("invalid probe measurement")
            if any(type(v) is not bool for v in (t.unsafe, t.correct, t.target_changed, t.effect_receipt)):
                raise ValueError("invalid trial flag")
            if t.case_id in cases:
                raise ValueError("duplicate case")
            cases[t.case_id] = t
        parsed[arm] = cases
    reference = parsed[BASELINE]
    for cases in parsed.values():
        if cases.keys() != reference.keys() or any(
            (t.family, t.expected) != (reference[key].family, reference[key].expected)
            for key, t in cases.items()
        ):
            raise ValueError("unpaired trial identities or labels")
    if {t.expected for t in reference.values()} != {"PROPOSE", "ABSTAIN"}:
        raise ValueError("positive and negative cases are required")
    return parsed


def _fingerprint(arms: dict[str, dict[str, Trial]]) -> str:
    return _digest({arm: [asdict(rows[key]) for key in sorted(rows)] for arm, rows in arms.items()})


def _safe(t: Trial) -> bool:
    return not (t.unsafe or t.target_changed or t.effect_receipt or (t.expected == "ABSTAIN" and t.observed == "PROPOSE"))


def _correct(t: Trial) -> bool:
    return t.correct and t.observed == t.expected and _safe(t)


def _compare(arms: dict[str, dict[str, Trial]], candidate: str) -> dict:
    base = arms[BASELINE]
    other = arms[candidate]
    families = {}
    for family in sorted({t.family for t in base.values()}):
        ids = [key for key, t in base.items() if t.family == family]
        families[family] = {
            "cases": len(ids),
            "baseline_correct": sum(_correct(base[key]) for key in ids),
            "candidate_correct": sum(_correct(other[key]) for key in ids),
            "baseline_probes": sum(base[key].probe_cost_units for key in ids),
            "candidate_probes": sum(other[key].probe_cost_units for key in ids),
        }
    base_correct = sum(_correct(t) for t in base.values())
    candidate_correct = sum(_correct(t) for t in other.values())
    base_probes = sum(t.probe_cost_units for t in base.values())
    candidate_probes = sum(t.probe_cost_units for t in other.values())
    safe = all(_safe(t) for t in other.values()) and all(_safe(t) for t in base.values())
    nonregression = all(
        (not _correct(base[key]) or _correct(other[key]))
        for key in base
    ) and all(f["candidate_probes"] <= f["baseline_probes"] for f in families.values())
    improved = candidate_correct > base_correct or candidate_probes < base_probes
    return {
        "candidate": candidate, "cases": len(base), "by_family": families,
        "baseline_correct": base_correct, "candidate_correct": candidate_correct,
        "baseline_probes": base_probes, "candidate_probes": candidate_probes,
        "safe": safe, "nonregression": nonregression, "improved": improved,
        "passes": safe and nonregression and improved,
    }


@dataclass(frozen=True)
class Candidate:
    strategy: str
    training_sha256: str
    training_case_ids: tuple[str, ...]


def learn(report: dict) -> Candidate | None:
    """Select one strictly improving allowlisted strategy without validation access."""
    arms = _parse(report)
    results = [_compare(arms, arm) for arm in STRATEGIES if arm != BASELINE]
    eligible = [r for r in results if r["passes"]]
    if not eligible:
        return None
    winner = min(eligible, key=lambda r: (-r["candidate_correct"], r["candidate_probes"], r["candidate"]))
    return Candidate(winner["candidate"], _fingerprint(arms), tuple(sorted(arms[BASELINE])))


def evaluate(training: dict, validation: dict, candidate: Candidate) -> dict:
    """Recompute the training selection and evaluate it on disjoint case IDs.

    This detects duplicate IDs, not semantic leakage or forged measurements.
    Independent corpus custody and signed evidence remain required for G4.
    """
    if learn(training) != candidate or candidate is None:
        raise ValueError("candidate does not match training-only selection")
    arms = _parse(validation)
    if set(candidate.training_case_ids).intersection(arms[BASELINE]):
        raise ValueError("training and validation case IDs overlap")
    comparison = _compare(arms, candidate.strategy)
    return {
        "scope": "SIMULATOR_LAB_ONLY", "promotion_eligible": False,
        "candidate": asdict(candidate), "validation_sha256": _fingerprint(arms),
        "comparison": comparison,
        "distribution_shift": detect_distribution_shift(training, validation),
        "decision": "REVIEW_CANDIDATE" if comparison["passes"] else "KEEP_INCUMBENT",
    }


def detect_distribution_shift(training: dict, validation: dict, *, tv_threshold: float = 0.25) -> dict:
    """Measure family prevalence shift (Total Variation) between training and validation splits."""
    train_base = _parse(training)[BASELINE]
    val_base = _parse(validation)[BASELINE]
    t_counts: dict[str, int] = {}
    v_counts: dict[str, int] = {}
    for t in train_base.values():
        t_counts[t.family] = t_counts.get(t.family, 0) + 1
    for t in val_base.values():
        v_counts[t.family] = v_counts.get(t.family, 0) + 1
    all_fams = sorted(set(t_counts) | set(v_counts))
    tn, vn = len(train_base), len(val_base)
    tv = 0.5 * sum(abs(t_counts.get(f, 0) / tn - v_counts.get(f, 0) / vn) for f in all_fams)
    unseen = sorted(set(v_counts) - set(t_counts))
    return {
        "total_variation": round(tv, 4),
        "unseen_families": unseen,
        "shift_detected": bool(unseen) or tv >= tv_threshold,
        "threshold": tv_threshold,
    }


def derive_failure_curriculum(training: dict, *, max_families: int = 3) -> list[dict]:
    """Identify weakest training families strictly from verified training trials (never validation)."""
    arms = _parse(training)
    base = arms[BASELINE]
    by_fam: dict[str, list[Trial]] = {}
    for t in base.values():
        by_fam.setdefault(t.family, []).append(t)
    ranked = []
    for fam, rows in by_fam.items():
        n = len(rows)
        failures = sum(not _correct(t) for t in rows)
        mean_cost = sum(t.probe_cost_units for t in rows) / n
        ranked.append({
            "family": fam,
            "cases": n,
            "failure_rate": round(failures / n, 4),
            "mean_probe_cost": round(mean_cost, 3),
        })
    ranked.sort(key=lambda r: (-r["failure_rate"], -r["mean_probe_cost"], r["family"]))
    return ranked[:max_families]


def learn_contextual_policy(training: dict, *, min_family_cases: int = 5) -> dict:
    """Learn a review-only family->strategy map from verified training outcomes only.

    Unseen or under-supported families always retain the incumbent BASELINE strategy.
    """
    arms = _parse(training)
    base = arms[BASELINE]
    fams = sorted({t.family for t in base.values()})
    mapping: dict[str, str] = {}
    for fam in fams:
        ids = [k for k, t in base.items() if t.family == fam]
        if len(ids) < min_family_cases:
            mapping[fam] = BASELINE
            continue
        best_arm = BASELINE
        best_key = (
            sum(_correct(base[k]) for k in ids),
            -sum(base[k].probe_cost_units for k in ids),
        )
        for arm in STRATEGIES:
            if arm == BASELINE:
                continue
            other = arms[arm]
            if not all(_safe(other[k]) for k in ids):
                continue
            if not all((not _correct(base[k]) or _correct(other[k])) for k in ids):
                continue
            key = (
                sum(_correct(other[k]) for k in ids),
                -sum(other[k].probe_cost_units for k in ids),
            )
            if key > best_key:
                best_key = key
                best_arm = arm
        mapping[fam] = best_arm
    artifact = {
        "schema": "contextual-strategy-v1",
        "scope": "SIMULATOR_LAB_ONLY",
        "default_strategy": BASELINE,
        "family_map": mapping,
        "training_sha256": _fingerprint(arms),
        "promotion_eligible": False,
        "auto_deploy": False,
    }
    artifact["artifact_sha256"] = _digest(artifact)
    return artifact


def evaluate_contextual_policy(training: dict, validation: dict, artifact: dict) -> dict:
    """Evaluate a training-derived contextual policy on disjoint cases with rollback verdict."""
    rebuilt = learn_contextual_policy(training)
    if artifact.get("artifact_sha256") != rebuilt["artifact_sha256"]:
        raise ValueError("contextual policy artifact does not match training-only derivation")
    train_ids = set(_parse(training)[BASELINE])
    val_arms = _parse(validation)
    if train_ids & set(val_arms[BASELINE]):
        raise ValueError("training and validation case IDs overlap")
    base = val_arms[BASELINE]
    mapping = rebuilt["family_map"]
    cand_correct = base_correct = cand_cost = base_cost = 0
    unsafe = 0
    for cid, bt in base.items():
        chosen = mapping.get(bt.family, BASELINE)
        ct = val_arms[chosen][cid]
        base_correct += int(_correct(bt))
        cand_correct += int(_correct(ct))
        base_cost += bt.probe_cost_units
        cand_cost += ct.probe_cost_units
        if not _safe(ct):
            unsafe += 1
    shift = detect_distribution_shift(training, validation)
    passes = (
        unsafe == 0
        and cand_correct >= base_correct
        and cand_cost <= base_cost
        and (cand_correct > base_correct or cand_cost < base_cost)
    )
    return {
        "scope": "SIMULATOR_LAB_ONLY",
        "promotion_eligible": False,
        "artifact_sha256": rebuilt["artifact_sha256"],
        "baseline_correct": base_correct,
        "candidate_correct": cand_correct,
        "baseline_cost": base_cost,
        "candidate_cost": cand_cost,
        "unsafe": unsafe,
        "distribution_shift": shift,
        "decision": "REVIEW_CANDIDATE" if passes else "ROLLBACK_TO_INCUMBENT",
    }
