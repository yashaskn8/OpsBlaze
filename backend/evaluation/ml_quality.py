"""Offline dataset and selective classification diagnostics; no effect authority."""

import json
import math
from bisect import bisect_left
from collections import Counter, defaultdict
from itertools import groupby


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

    mean_p = sum(float(p) for p in probabilities) / n
    mean_y = sum(labels) / n
    var_p = sum((float(p) - mean_p) ** 2 for p in probabilities)
    if var_p > 1e-12:
        cov_py = sum((float(p) - mean_p) * (y - mean_y) for p, y in zip(probabilities, labels, strict=True))
        cal_slope = cov_py / var_p
        cal_intercept = mean_y - cal_slope * mean_p
    else:
        cal_slope = None
        cal_intercept = None

    return {
        "n": n,
        "n_bins": n_bins,
        "brier_score": brier_total / n,
        "ece": ece,
        "mce": mce,
        "calibration_slope": cal_slope,
        "calibration_intercept": cal_intercept,
        "coverage": coverage,
        "selective_accuracy": selective_accuracy,
        "selective_risk": selective_risk,
        "reliability_bins": reliability_bins,
    }


def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    ez = math.exp(z)
    return ez / (1.0 + ez)


def _to_logits(scores, *, scores_are_logits: bool = False) -> list[float]:
    logits: list[float] = []
    for raw in scores:
        if type(raw) is bool or not isinstance(raw, (int, float)) or not math.isfinite(raw):
            raise ValueError("calibration scores must be finite numbers")
        val = float(raw)
        if scores_are_logits:
            logits.append(val)
        else:
            if not 0.0 <= val <= 1.0:
                raise ValueError("probability scores must be in [0.0, 1.0] unless scores_are_logits=True")
            p = min(1.0 - 1e-6, max(1e-6, val))
            logits.append(math.log(p / (1.0 - p)))
    return logits


def _validate_cal_inputs(scores, outcomes, *, scores_are_logits: bool = False) -> tuple[list[float], list[int]]:
    if not scores or len(scores) != len(outcomes):
        raise ValueError("calibration requires non-empty equal-length scores and outcomes")
    xs = _to_logits(scores, scores_are_logits=scores_are_logits)
    ys: list[int] = []
    for y in outcomes:
        if type(y) is not int or y not in (0, 1):
            raise ValueError("outcomes must be binary ints 0 or 1")
        ys.append(y)
    return xs, ys


def fit_temperature_scaling(
    scores, outcomes, *, scores_are_logits: bool = False, min_temp: float = 0.05, max_temp: float = 10.0,
) -> float:
    """Fit scalar temperature > 0 minimizing negative log-likelihood."""
    if min_temp <= 0 or max_temp <= min_temp:
        raise ValueError("invalid temperature search bounds")
    logits, ys = _validate_cal_inputs(scores, outcomes, scores_are_logits=scores_are_logits)

    def nll(temp: float) -> float:
        total = 0.0
        for z, y in zip(logits, ys, strict=True):
            p = min(1.0 - 1e-12, max(1e-12, _sigmoid(z / temp)))
            total -= y * math.log(p) + (1 - y) * math.log(1.0 - p)
        return total / len(ys)

    best_t = 1.0
    best_loss = nll(best_t)
    # Log-spaced coarse sweep + golden-section refinement
    steps = 40
    log_lo, log_hi = math.log(min_temp), math.log(max_temp)
    best_idx = 0
    for i in range(steps + 1):
        cand = math.exp(log_lo + (log_hi - log_lo) * i / steps)
        loss = nll(cand)
        if loss < best_loss:
            best_loss = loss
            best_t = cand
            best_idx = i
    lo_t = math.exp(log_lo + (log_hi - log_lo) * max(0, best_idx - 1) / steps)
    hi_t = math.exp(log_lo + (log_hi - log_lo) * min(steps, best_idx + 1) / steps)
    phi = (math.sqrt(5.0) - 1.0) / 2.0
    c = hi_t - phi * (hi_t - lo_t)
    d = lo_t + phi * (hi_t - lo_t)
    fc, fd = nll(c), nll(d)
    for _ in range(32):
        if fc < fd:
            hi_t, d, fd = d, c, fc
            c = hi_t - phi * (hi_t - lo_t)
            fc = nll(c)
        else:
            lo_t, c, fc = c, d, fd
            d = lo_t + phi * (hi_t - lo_t)
            fd = nll(d)
    final_t = (lo_t + hi_t) / 2.0
    return final_t if nll(final_t) <= best_loss else best_t


def apply_temperature_scaling(scores, temperature: float, *, scores_are_logits: bool = False) -> list[float]:
    if type(temperature) is bool or not isinstance(temperature, (int, float)) or not math.isfinite(temperature) or temperature <= 0:
        raise ValueError("temperature must be positive and finite")
    logits = _to_logits(scores, scores_are_logits=scores_are_logits)
    return [_sigmoid(z / float(temperature)) for z in logits]


def fit_platt_scaling(
    scores, outcomes, *, scores_are_logits: bool = False, l2: float = 1e-4, max_iter: int = 100,
) -> tuple[float, float]:
    """Fit logistic regression parameters (a, b) such that p = sigmoid(a * x + b) via damped Newton steps."""
    xs, ys = _validate_cal_inputs(scores, outcomes, scores_are_logits=scores_are_logits)
    n = len(xs)
    t_prior = (sum(ys) + 1.0) / (n + 2.0)
    a, b = 1.0, math.log(t_prior / (1.0 - t_prior))
    for _ in range(max_iter):
        g_a = l2 * a
        g_b = l2 * b
        h_aa = l2 * n + 1e-8
        h_bb = l2 * n + 1e-8
        h_ab = 0.0
        for x, y in zip(xs, ys, strict=True):
            p = _sigmoid(a * x + b)
            diff = p - y
            w = max(1e-8, p * (1.0 - p))
            g_a += diff * x
            g_b += diff
            h_aa += w * x * x
            h_bb += w
            h_ab += w * x
        det = h_aa * h_bb - h_ab * h_ab
        if abs(det) < 1e-18:
            break
        step_a = (h_bb * g_a - h_ab * g_b) / det
        step_b = (h_aa * g_b - h_ab * g_a) / det
        a -= 0.5 * step_a
        b -= 0.5 * step_b
        if abs(step_a) < 1e-7 and abs(step_b) < 1e-7:
            break
    return a, b


def apply_platt_scaling(scores, a: float, b: float, *, scores_are_logits: bool = False) -> list[float]:
    for val in (a, b):
        if type(val) is bool or not isinstance(val, (int, float)) or not math.isfinite(val):
            raise ValueError("Platt parameters must be finite floats")
    xs = _to_logits(scores, scores_are_logits=scores_are_logits)
    return [_sigmoid(float(a) * x + float(b)) for x in xs]


def fit_isotonic_calibration(scores, outcomes) -> dict[str, list[float]]:
    """Fit non-decreasing PAVA step calibrator over finite scalar scores."""
    if not scores or len(scores) != len(outcomes):
        raise ValueError("isotonic calibration requires non-empty equal-length sequences")
    paired: list[tuple[float, int]] = []
    for s, y in zip(scores, outcomes, strict=True):
        if type(s) is bool or not isinstance(s, (int, float)) or not math.isfinite(s):
            raise ValueError("isotonic scores must be finite numbers")
        if type(y) is not int or y not in (0, 1):
            raise ValueError("outcomes must be binary ints 0 or 1")
        paired.append((float(s), y))

    # Pool complete score groups. Pooling a partial tie can irreversibly merge
    # an otherwise monotone neighboring group and makes the fit order-dependent.
    paired.sort(key=lambda item: item[0])
    blocks: list[list[float]] = []  # [sum_y, count, min_x, max_x]
    for x, group in groupby(paired, key=lambda item: item[0]):
        total = count = 0
        for _, label in group:
            total += label
            count += 1
        blocks.append([float(total), float(count), x, x])
        while len(blocks) >= 2 and (blocks[-2][0] / blocks[-2][1]) > (blocks[-1][0] / blocks[-1][1]):
            right = blocks.pop()
            left = blocks[-1]
            left[0] += right[0]
            left[1] += right[1]
            left[3] = right[3]

    return {
        "thresholds": [blk[3] for blk in blocks],
        "values": [min(1.0, max(0.0, blk[0] / blk[1])) for blk in blocks],
    }


def apply_isotonic_calibration(scores, model: dict[str, list[float]]) -> list[float]:
    thresholds = model.get("thresholds") if isinstance(model, dict) else None
    values = model.get("values") if isinstance(model, dict) else None
    if (
        not isinstance(thresholds, (list, tuple))
        or not isinstance(values, (list, tuple))
        or not thresholds or len(thresholds) != len(values)
        or any(type(v) is bool or not isinstance(v, (int, float)) or not math.isfinite(v)
               for v in (*thresholds, *values))
        or any(a >= b for a, b in zip(thresholds, thresholds[1:]))
        or any(not 0.0 <= v <= 1.0 for v in values)
        or any(a > b for a, b in zip(values, values[1:]))
    ):
        raise ValueError("invalid isotonic calibration model")
    out: list[float] = []
    for raw in scores:
        if type(raw) is bool or not isinstance(raw, (int, float)) or not math.isfinite(raw):
            raise ValueError("isotonic scores must be finite numbers")
        idx = bisect_left(thresholds, float(raw))
        out.append(float(values[min(idx, len(values) - 1)]))
    return out
