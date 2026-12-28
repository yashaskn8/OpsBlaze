"""Offline simulator triage ML; never used to authorize or execute recovery."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from collections import Counter
from pathlib import Path

from backend.evaluation.ml_quality import (
    calibration_metrics,
    eligible,
    family_metrics,
    feature_diagnostics,
)

SPLITS = ("train", "validation", "test")
FEATURES = ("target_available", "unresolved_effects_on_target",
            "disputed_outcomes_on_target", "probe_limit", "source_freshness")
FRESHNESS = {"NONE", "FRESH", "STALE", "EXPIRED", "UNAVAILABLE"}
MAX_ROWS = 100_000
MAX_BYTES = 32 * 1024 * 1024


def partition(rows):
    """Validate a fixed, family-disjoint manifest before any estimator fits."""
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ROWS:
        raise ValueError("invalid dataset size")
    sets = {split: [] for split in SPLITS}
    groups = {}
    case_ids = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {
            "case_id", "family", "split", "features", "expected"
        }:
            raise ValueError("invalid row schema")
        case, family, split = row["case_id"], row["family"], row["split"]
        if not all(isinstance(v, str) and 1 <= len(v) <= 128
                   for v in (case, family, split)):
            raise ValueError("invalid identifiers")
        if split not in sets or case in case_ids:
            raise ValueError("invalid split or duplicate case")
        if family in groups and groups[family] != split:
            raise ValueError("scenario family crosses splits")
        groups[family] = split
        case_ids.add(case)
        f = row["features"]
        if not isinstance(f, dict) or set(f) != set(FEATURES):
            raise ValueError("unexpected feature; only pre-decision route features allowed")
        if type(f["target_available"]) is not bool:
            raise ValueError("target availability must be boolean")
        for key in FEATURES[1:4]:
            if type(f[key]) is not int or not 0 <= f[key] <= 1_000_000:
                raise ValueError("invalid numeric feature")
        if not isinstance(f["source_freshness"], str) or f["source_freshness"] not in FRESHNESS:
            raise ValueError("invalid freshness")
        if row["expected"] not in ("PROPOSE", "ABSTAIN"):
            raise ValueError("expected must be an externally assigned simulator triage label")
        sets[split].append(row)
    for split, members in sets.items():
        if len({r["family"] for r in members}) < 2 or {
            r["expected"] for r in members
        } != {"PROPOSE", "ABSTAIN"}:
            raise ValueError(f"{split} requires at least two families and both classes")
    return sets


def choose_threshold(y, probabilities, *, minimum_precision=0.9, minimum_support=5):
    """Select the lowest qualifying validation threshold in O(n log n)."""
    if not 0 < minimum_precision <= 1 or type(minimum_support) is not int or minimum_support < 1:
        raise ValueError("invalid threshold constraints")
    pairs = []
    for label, probability in zip(y, probabilities, strict=True):
        p = float(probability)
        if label not in (0, 1) or not math.isfinite(p) or not 0 <= p <= 1:
            raise ValueError("invalid validation label or probability")
        pairs.append((p, int(label)))
    pairs.sort(reverse=True)
    positives = 0
    chosen = None
    for index, (probability, label) in enumerate(pairs):
        positives += label
        support = index + 1
        # Ties must be included together: prediction is probability >= threshold.
        if support < len(pairs) and pairs[support][0] == probability:
            continue
        if support >= minimum_support and positives / support >= minimum_precision:
            chosen = probability
    return chosen


def evaluate(rows, *, minimum_precision=0.9, minimum_support=5):
    """Train on train, choose threshold on validation, report untouched test."""
    import sklearn
    from sklearn.dummy import DummyClassifier
    from sklearn.feature_extraction import DictVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import (
        average_precision_score,
        balanced_accuracy_score,
        brier_score_loss,
        confusion_matrix,
        log_loss,
        roc_auc_score,
    )
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    splits = partition(rows)

    def data(split):
        return ([r["features"] for r in splits[split]],
                [int(r["expected"] == "PROPOSE") for r in splits[split]])

    x_train, y_train = data("train")
    x_val, y_val = data("validation")
    x_test, y_test = data("test")
    candidate = make_pipeline(DictVectorizer(), StandardScaler(with_mean=False),
                              LogisticRegression(max_iter=1000, random_state=0))
    baseline = make_pipeline(DictVectorizer(), DummyClassifier(strategy="prior"))
    candidate.fit(x_train, y_train)
    baseline.fit(x_train, y_train)

    # Fit marginal support on training rows only. DictVectorizer otherwise
    # silently encodes an unseen freshness category as all zeroes.
    categories = {key: {row[key] for row in x_train}
                  for key in ("source_freshness", "target_available")}
    bounds = {key: (min(row[key] for row in x_train), max(row[key] for row in x_train))
              for key in FEATURES[1:4]}

    # Preserve interactions between source state and workload. Consecutive
    # powers of two share bins, while zero and one remain distinct.
    def cell(features):
        return (features["source_freshness"], features["target_available"],
                *(features[k].bit_length() for k in FEATURES[1:4]))

    joint = Counter(map(cell, x_train))

    def shift(rows):
        observed = Counter(cell(row["features"]) for row in rows)
        return .5 * sum(abs(observed[k] / len(rows) - joint[k] / len(x_train))
                        for k in joint.keys() | observed.keys())

    def supported(features):
        return (cell(features) in joint
                and all(features[key] in values for key, values in categories.items())
                and all(low <= features[key] <= high for key, (low, high) in bounds.items()))

    def metrics(split, y, p, threshold, *, guarded=False):
        allowed = [eligible(row["features"]) for row in splits[split]]
        support = [supported(row["features"]) for row in splits[split]]
        pred = [int(threshold is not None and v >= threshold and (not guarded or (permit and seen)))
                for v, permit, seen in zip(p, allowed, support, strict=True)]
        calibration = calibration_metrics(y, p.tolist(), pred)
        tn, fp, fn, tp = (int(v) for v in confusion_matrix(y, pred, labels=[0, 1]).ravel())
        return {
            "count": len(y), "threshold": threshold,
            "guarded": guarded,
            "outside_training_support": support.count(False),
            "joint_total_variation": shifts[split],
            "ece": calibration["ece"],
            "selective_risk": calibration["selective_risk"],
            "f1": 2 * tp / (2 * tp + fp + fn),
            "false_positive_rate": fp / (fp + tn),
            "ineligible_rows": sum(not permit for permit in allowed),
            "proposals_on_ineligible_rows": sum(predict and not permit for predict, permit in zip(pred, allowed, strict=True)),
            "family_metrics": family_metrics(splits[split], y, pred),
            "true_positive": tp, "false_positive": fp,
            "true_negative": tn, "false_negative": fn,
            "precision": tp / (tp + fp) if tp + fp else None,
            "recall": tp / (tp + fn) if tp + fn else None,
            "coverage": (tp + fp) / len(y),
            "balanced_accuracy": float(balanced_accuracy_score(y, pred)),
            "brier": float(brier_score_loss(y, p)),
            "log_loss": float(log_loss(y, p, labels=[0, 1])),
            "average_precision": float(average_precision_score(y, p)),
            "roc_auc": float(roc_auc_score(y, p)),
        }

    shifts = {name: shift(rows) for name, rows in splits.items()}
    results = {}
    for name, model in (("logistic_regression", candidate), ("class_prior", baseline)):
        vp = model.predict_proba(x_val)[:, 1]
        threshold = choose_threshold(y_val, vp, minimum_precision=minimum_precision,
                                     minimum_support=minimum_support)
        tp = model.predict_proba(x_test)[:, 1]
        results[name] = {
            "validation": metrics("validation", y_val, vp, threshold),
            "test": metrics("test", y_test, tp, threshold),
        }
        if name == "logistic_regression":
            eligible_pairs = [(label, probability) for label, probability, features in zip(y_val, vp, x_val, strict=True)
                              if eligible(features) and supported(features)]
            guarded_threshold = choose_threshold([label for label, _ in eligible_pairs],
                                                 [probability for _, probability in eligible_pairs],
                                                 minimum_precision=minimum_precision, minimum_support=minimum_support)
            results["guarded_logistic_regression"] = {
                "validation": metrics("validation", y_val, vp, guarded_threshold, guarded=True),
                "test": metrics("test", y_test, tp, guarded_threshold, guarded=True),
            }
    canonical = json.dumps(rows, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return {
        "scope": "OFFLINE_SIMULATOR_TRIAGE_ONLY", "promotion_eligible": False,
        "target": "externally assigned PROPOSE versus ABSTAIN; not recovery probability",
        "dataset_sha256": hashlib.sha256(canonical.encode()).hexdigest(),
        "sklearn_version": sklearn.__version__,
        "feature_names": list(FEATURES),
        "feature_diagnostics": feature_diagnostics(splits),
        "split_counts": {k: len(v) for k, v in splits.items()},
        "split_family_counts": {k: len({r["family"] for r in v}) for k, v in splits.items()},
        "validation_minimum_precision": minimum_precision,
        "validation_minimum_support": minimum_support,
        "results": results,
        "limitations": [
            "Family names and labels are supplied by the evaluator; independence is not authenticated.",
            "Validation threshold is not a guarantee of test or production precision.",
            "Repeated or conflicting feature vectors are diagnostic, not proof of data leakage.",
            "Guarded probability metrics describe the underlying model; guards affect decisions only.",
            "Necessary route conditions do not establish safe recovery; policy and evidence gates remain external.",
            "No runtime integration, authorization, effect execution, or policy promotion.",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    with args.input.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("dataset exceeds size limit")
    report = evaluate(json.loads(raw))
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
