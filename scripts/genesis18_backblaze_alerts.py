"""Calibrate on pre-test data and account for episodes at actual issue time."""

from __future__ import annotations

import numpy as np
from sklearn.isotonic import isotonic_regression
from sklearn.metrics import average_precision_score

from scripts.genesis18_backblaze_fit import ERR_IDX, _index

BUDGETS = (0.1, 1.0, 5.0)


def cutoff(neg: np.ndarray, budget: float) -> float:
    """Strict comparison excludes ties at the first unaffordable negative."""
    if not len(neg) or not np.isfinite(neg).all() or not 0 < budget < 1000:
        raise ValueError("invalid calibration set")
    i = len(neg) - 1 - int(budget * len(neg) / 1000)
    return float(np.partition(neg, i)[i])


def calibrate(y: np.ndarray, p: np.ndarray) -> dict:
    neg = p[y == 0]
    ok = y >= 0
    # Cut points, monotone tail probabilities and alert thresholds all fixed on Q2.
    edges = np.unique(
        np.quantile(p[ok], [0.5, 0.9, 0.98, 0.99, 0.995, 0.999, 0.9995, 0.9999])
    )
    group = np.searchsorted(edges, p[ok])
    size = np.bincount(group, minlength=len(edges) + 1)
    hits = np.bincount(group, weights=y[ok], minlength=len(size))
    mean = (hits + 50 * y[ok].mean()) / (size + 50)
    rates = isotonic_regression(mean, sample_weight=size + 50)
    return {
        "thresholds": {str(b): cutoff(neg, b) for b in BUDGETS},
        "strata": edges.tolist(),
        "rate": rates.tolist(),
        "n": size.tolist(),
        "hits": hits.tolist(),
    }


def starts(
    pred: np.ndarray, ids: np.ndarray, day: np.ndarray, cooldown: int
) -> np.ndarray:
    """Merge consecutive dates, then suppress new starts within the cooldown."""
    pos = np.flatnonzero(pred)
    if not len(pos):
        return pos
    at = pos[np.r_[True, (np.diff(ids[pos]) != 0) | (np.diff(day[pos]) != 1)]]
    kept = []
    for i in at:
        if not kept or ids[i] != ids[kept[-1]] or day[i] - day[kept[-1]] >= cooldown:
            kept.append(i)
    return np.asarray(kept, dtype=np.int64)


def _ratio(a, b):
    return float(a / b) if b else None


def workload(y, lead, ids, day, pred, cooldown):
    issued = starts(pred, ids, day, cooldown)
    positive = issued[y[issued] == 1]
    _, first = np.unique(ids[positive], return_index=True)
    lead_hit = lead[positive[first]]
    rows = np.flatnonzero(pred)
    tp = int((y[rows] == 1).sum())
    fp = int((y[rows] == 0).sum())
    true = len(first)
    neg = int((y == 0).sum())
    false = int((y[issued] == 0).sum())
    unknown = int((y[issued] < 0).sum())
    return {
        "row_alerts": len(rows),
        "known_false_rows": fp,
        "unresolved_rows": len(rows) - tp - fp,
        "positive_rows": tp,
        "row_recall": _ratio(tp, int((y == 1).sum())),
        "row_precision": _ratio(tp, tp + fp),
        "row_precision_lower": _ratio(tp, len(rows)),
        "row_event_hits": len(np.unique(ids[rows[y[rows] == 1]])),
        "false_rows_per_1k": _ratio(1000 * fp, neg),
        "episode_alerts": len(issued),
        "known_false_episodes": false,
        "unresolved_episodes": unknown,
        "episode_hits": true,
        "duplicate_positive_episodes": len(positive) - true,
        "episode_precision": _ratio(true, len(issued) - unknown),
        "episode_precision_lower": _ratio(true, len(issued)),
        "false_episodes_per_1k": _ratio(1000 * false, neg),
        "devices_falsely_alerted": len(np.unique(ids[issued[y[issued] == 0]])),
        "mean_lead_days": float(lead_hit.mean()) if true else None,
        "median_lead_days": float(np.median(lead_hit)) if true else None,
    }


def risk(y, p, reference, frozen):
    valid = y >= 0
    y, p = y[valid], p[valid]
    if not len(y):
        return {"verified": 0}
    g = np.searchsorted(frozen["strata"], p)
    calibrated = np.asarray(frozen["rate"])[g]
    size = len(frozen["rate"])
    count = np.bincount(g, minlength=size)
    observed = np.bincount(g, weights=y, minlength=size)
    predicted = np.bincount(g, weights=p, minlength=size)
    denom = np.mean((y.astype(float) - reference) ** 2)
    bs = float(np.mean((p.astype(float) - y) ** 2))
    corrected = float(np.mean((calibrated - y) ** 2))
    return {
        "verified": len(y),
        "base_rate": float(y.mean()),
        "brier": bs,
        "bss": float(1 - bs / denom),
        "pr_auc": float(average_precision_score(y, p)) if y.any() else None,
        "calibrated_brier": corrected,
        "calibrated_bss": float(1 - corrected / denom),
        "stratified_ece": float(np.abs(predicted - observed).sum() / len(y)),
        "calibrated_ece": float(
            np.abs(count * frozen["rate"] - observed).sum() / len(y)
        ),
        "strata_n": count.tolist(),
        "strata_positives": observed.tolist(),
        "strata_predicted_events": predicted.tolist(),
    }


def evaluate(d, pop, p, frozen, h, reference, keep, *, persist=False):
    """All observed failures stay in the unconditional denominator, even without history."""
    ids_all = _index(d)[0]
    selected = keep[pop["rows"]]
    rows = pop["rows"][selected]
    ids = ids_all[rows]
    day = d["day"][rows]
    y, lead, p = pop["target"][selected], pop["lead"][selected], p[selected]
    events = ids_all[pop["events"][keep[pop["events"]]]]
    positive = rows[y == 1]
    evaluable = np.unique(ids_all[positive])
    errors = d["raw"][positive[:, None], ERR_IDX]
    precursors = np.unique(ids_all[positive[(errors > 0).any(axis=1)]])
    sudden = np.setdiff1d(evaluable, precursors)
    missing = np.unique(ids_all[positive[(errors < 0).any(axis=1)]])
    n_devices = len(np.unique(d["sn"][rows]))
    stats = {
        "origins": len(y),
        "verified_negatives": int((y == 0).sum()),
        "positive_rows": len(positive),
        "censored": int((y < 0).sum()),
        "devices": n_devices,
        "all_events": len(events),
        "evaluable_events": len(evaluable),
        "no_forecast_origin": len(events) - len(evaluable),
        "no_recorded_error": len(sudden),
        "of_them_incomplete_smart": len(np.intersect1d(sudden, missing)),
        "budgets": {},
    }
    if not persist:
        stats["risk"] = risk(y, p, reference, frozen)
    hits = {}
    for k, thr in frozen["thresholds"].items():
        pred = p > thr
        if persist:
            # Two actual consecutive days or an immediate escalation above the rarest cutoff.
            prior = np.r_[False, pred[:-1] & (np.diff(day) == 1) & (np.diff(ids) == 0)][
                : len(pred)
            ]
            pred &= prior | (p > frozen["thresholds"]["0.1"])
        summary = workload(y, lead, ids, day, pred, h)
        issued = starts(pred, ids, day, h)
        matched = np.unique(ids[issued[y[issued] == 1]])
        row_hits = np.unique(ids[pred & (y == 1)])
        hits[k] = np.isin(events, matched)
        fa = summary["false_rows_per_1k"]
        summary.update(
            {
                "budget_exceeded": None if fa is None else fa > float(k),
                "false_episodes_per_device": _ratio(
                    summary["known_false_episodes"], n_devices
                ),
                "false_rows_per_device": _ratio(summary["known_false_rows"], n_devices),
                "row_event_recall": _ratio(len(row_hits), len(evaluable)),
                "episode_recall": _ratio(len(matched), len(evaluable)),
                "unconditional_recall": _ratio(len(matched), len(events)),
                "missed": len(events) - len(matched),
                "no_error_hits": len(np.intersect1d(sudden, matched)),
                "no_error_row_hits": len(np.intersect1d(sudden, row_hits)),
                "daily_episode_peak": int(np.bincount(day[issued], minlength=1).max()),
            }
        )
        stats["budgets"][k] = summary
    return stats, hits


def compare(hits, primary):
    """Paired bootstrap over event-bearing devices including unavailable origins as misses."""
    out = {}
    for method, match in hits.items():
        if method == primary:
            continue
        out[method] = {}
        for budget, base in match.items():
            delta = hits[primary][budget].astype(int) - base
            if not len(delta):
                continue
            draw = np.random.default_rng(1803).choice(
                delta, size=(2000, len(delta)), replace=True
            )
            out[method][budget] = {
                "recovered": int((delta > 0).sum()),
                "lost": int((delta < 0).sum()),
                "unconditional_delta": float(delta.mean()),
                "paired_interval95": np.quantile(
                    draw.mean(axis=1), [0.025, 0.975]
                ).tolist(),
            }
    return out
