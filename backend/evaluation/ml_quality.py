"""Offline dataset and selective classification diagnostics; no effect authority."""

from collections import Counter, defaultdict
import json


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
