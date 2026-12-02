"""Offline dataset and selective classification diagnostics; no effect authority."""

import json
import math
from collections import Counter, defaultdict


def feature_diagnostics(splits):
    """Report shared feature vectors and ambiguous labels, not proven data leakage."""
    vectors = {}
    labels = defaultdict(set)
    for split, rows in splits.items():
        counts = Counter()
        for row in rows:
            key = json.dumps(row["features"], sort_keys=True, separators=(",", ":"), allow_nan=False)
            counts[key] += 1
            labels[key].add(row["expected"])
        vectors[split] = counts
    return {
        "unique_vectors": {split: len(counts) for split, counts in vectors.items()},
        "rows_with_vector_seen_in_other_split": {
            split: sum(count for key, count in counts.items()
                       if any(key in other for name, other in vectors.items() if name != split))
            for split, counts in vectors.items()
        },
        "vectors_with_conflicting_labels": sum(len(values) > 1 for values in labels.values()),
    }


def eligible(features):
    """Necessary simulator route conditions only; passing is not permission to act."""
    return (features["target_available"] is True
            and features["unresolved_effects_on_target"] == 0
            and features["probe_limit"] >= 2)


def family_metrics(rows, labels, predictions):
    """Report macro coverage and worst observed family risk, with explicit support."""
    counts = defaultdict(lambda: [0, 0, 0, 0])
    for row, label, prediction in zip(rows, labels, predictions, strict=True):
        total = counts[row["family"]]
        total[0] += 1
        total[1] += int(prediction == 1)
        total[2] += int(prediction == 1 and label == 0)
        total[3] += int(prediction == label)
    if not counts:
        raise ValueError("family metrics require observations")
    families = {}
    for family, (support, proposed, unsafe, correct) in sorted(counts.items()):
        families[family] = {"support": support, "proposed": proposed, "false_proposals": unsafe,
                            "coverage": proposed / support, "accuracy": correct / support,
                            "selective_risk": unsafe / proposed if proposed else None}
    observed_risks = [item["selective_risk"] for item in families.values() if item["selective_risk"] is not None]
    return {"by_family": families,
            "macro_coverage": sum(item["coverage"] for item in families.values()) / len(families),
            "macro_accuracy": sum(item["accuracy"] for item in families.values()) / len(families),
            "worst_observed_selective_risk": max(observed_risks) if observed_risks else None,
            "families_without_proposals": sum(item["proposed"] == 0 for item in families.values())}


def calibration_metrics(labels, probabilities, predictions=None, *, n_bins: int = 10):
    """Compute Brier score, ECE, MCE, reliability bins, and selective risk/accuracy."""
    if type(n_bins) is not int or n_bins < 1:
        raise ValueError("n_bins must be a positive integer")
    if not labels or len(labels) != len(probabilities):
        raise ValueError("calibration metrics require non-empty equal-length sequences")
    if predictions is not None and len(predictions) != len(labels):
        raise ValueError("predictions length mismatch")

    n = len(labels)
    bin_stats = [[0, 0.0, 0] for _ in range(n_bins)]
    brier_total = 0.0
    for idx, (label, prob) in enumerate(zip(labels, probabilities, strict=True)):
        if type(label) is not int or label not in (0, 1):
            raise ValueError("labels must be binary ints 0 or 1")
        if type(prob) is bool or not isinstance(prob, (int, float)) or not math.isfinite(prob) or not 0.0 <= prob <= 1.0:
            raise ValueError("probabilities must be finite floats in [0.0, 1.0]")
        p = float(prob)
        brier_total += (p - label) ** 2
        b = n_bins - 1 if p == 1.0 else min(n_bins - 1, int(p * n_bins))
        bin_stats[b][0] += 1
        bin_stats[b][1] += p
        bin_stats[b][2] += label
        if predictions is not None:
            pred = predictions[idx]
            if type(pred) is not int or pred not in (0, 1):
                raise ValueError("predictions must be binary ints 0 or 1")

    reliability_bins = []
    ece = 0.0
    mce = 0.0
    for i, (count, sum_p, sum_y) in enumerate(bin_stats):
        lower = round(i / n_bins, 6)
        upper = round((i + 1) / n_bins, 6)
        if count == 0:
            reliability_bins.append({
                "bin_index": i, "lower": lower, "upper": upper,
                "count": 0, "mean_confidence": None, "empirical_accuracy": None, "gap": None,
            })
        else:
            mean_conf = sum_p / count
            emp_acc = sum_y / count
            gap = abs(emp_acc - mean_conf)
            ece += (count / n) * gap
            mce = max(mce, gap)
            reliability_bins.append({
                "bin_index": i, "lower": lower, "upper": upper,
                "count": count, "mean_confidence": mean_conf, "empirical_accuracy": emp_acc, "gap": gap,
            })

    if predictions is not None:
        proposed = sum(1 for pred in predictions if pred == 1)
        false_proposals = sum(1 for y, pred in zip(labels, predictions, strict=True) if pred == 1 and y == 0)
        correct_proposed = proposed - false_proposals
        coverage = proposed / n
        selective_accuracy = correct_proposed / proposed if proposed else None
        selective_risk = false_proposals / proposed if proposed else None
    else:
        coverage = None
        selective_accuracy = None
        selective_risk = None

    return {
        "n": n,
        "n_bins": n_bins,
        "brier_score": brier_total / n,
        "ece": ece,
        "mce": mce,
        "coverage": coverage,
        "selective_accuracy": selective_accuracy,
        "selective_risk": selective_risk,
        "reliability_bins": reliability_bins,
    }
