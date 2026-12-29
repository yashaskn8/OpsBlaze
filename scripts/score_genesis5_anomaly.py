"""Offline custodian-only aggregate judge. No truth input belongs in repository history.

Private adapter supplies epoch seconds for the 2352 held issue times and each real
event's [begin,end); it must authenticate both the publisher data and release identity.
"""
from __future__ import annotations

from pathlib import Path
import json

import numpy as np
from sklearn.metrics import average_precision_score

from backend.timeseries_intelligence import compute_tsbad_range_vus_pr
from scripts.genesis5_anomaly_replay import ARMS, sha


def matches(clock, events, flags):
    """Greedy interval scheduling: allocate the earliest-ending eligible event to each new start."""
    starts = np.flatnonzero(flags & ~np.r_[False, flags[:-1]])
    found = {}
    truth = np.zeros(len(clock), bool)
    for lo, hi in events:
        truth |= (clock >= lo) & (clock < hi)
    for k in starts:
        eligible = [i for i, (lo, hi) in enumerate(events) if i not in found and lo <= clock[k] < hi]
        if eligible:
            i = min(eligible, key=lambda i: (events[i][1], events[i][0], i))
            found[i] = int(k)
    return starts, found, truth


def _summary(clock, events, scores, flags):
    starts, found, truth = matches(clock, events, flags)
    event_week = np.clip(np.searchsorted(clock, events[:, 0]), 0, len(clock) - 1) // 336
    hit_by_week = np.bincount(event_week[list(found)] if found else np.array([], int), minlength=7)
    starts_by_week = np.bincount(starts // 336, minlength=7)
    events_by_week = np.bincount(event_week, minlength=7)
    false = starts[~truth[starts]]
    false_by_week = np.bincount(false // 336, minlength=7)
    f1 = 2*len(found) / (len(starts)+len(events)) if len(starts)+len(events) else None
    delays = {i: float(clock[k] - events[i][0]) for i, k in found.items()}
    week_delays = [[d for i, d in delays.items() if event_week[i] == w] for w in range(7)]
    tp = int((truth & flags).sum())
    fp = int((~truth & flags).sum())
    point_den = int(flags.sum() + truth.sum())
    out = dict(strict_event_f1=f1, event_precision=len(found) / len(starts) if len(starts) else None,
               event_recall=len(found) / len(events) if len(events) else None,
               hits=len(found), misses=len(events) - len(found), starts=len(starts), outside_starts=len(false),
               duplicate_starts=len(starts) - len(false) - len(found), events=len(events),
               point_f1=2*tp / point_den if point_den else None,
               point_fpr=fp / int((~truth).sum()) if (~truth).any() else None,
               average_precision=float(average_precision_score(truth, scores)) if truth.any() else None,
               vus_pr=float(compute_tsbad_range_vus_pr(truth, scores, sliding_window=20, thre=250)),
               positive_slots=int(truth.sum()), negative_slots=int((~truth).sum()),
               false_starts_per_observed_day=float(len(false)/49.), worst_week_false_starts=int(max(false_by_week)),
               week_event_hits=hit_by_week.tolist(), week_event_counts=events_by_week.tolist(),
               week_alert_starts=starts_by_week.tolist(), week_outside_starts=false_by_week.tolist(),
               week_median_hit_delay_seconds=[float(np.median(a)) if a else None for a in week_delays],
               median_hit_delay_seconds=float(np.median(list(delays.values()))) if delays else None)
    return out, delays, event_week


def _ci(c, b):
    rng = np.random.default_rng(122926)
    weeks = rng.integers(0, 7, size=(2000, 7))

    def score(x):
        num = 2*np.asarray(x["week_event_hits"])[weeks].sum(axis=1)
        den = (np.asarray(x["week_event_counts"]) + x["week_alert_starts"])[weeks].sum(axis=1)
        return np.divide(num, den, out=np.full(len(num), np.nan), where=den > 0)

    delta = score(c)-score(b)
    valid = np.isfinite(delta)
    return (np.quantile(delta[valid], [.025, .975]).tolist() if valid.any() else None, int(valid.sum()))


def grade(prediction, prediction_sha, manifest, clock, intervals):
    """Write no files. Return aggregate-only reporting suitable for independent custody."""
    prediction, manifest = Path(prediction), Path(manifest)
    meta = json.loads(manifest.read_text())
    if sha(prediction) != prediction_sha or meta["predictions_sha256"] != prediction_sha:
        raise ValueError("prediction pin mismatch")
    with np.load(prediction, allow_pickle=False) as a:
        if set(a.files) != {"methods", "scores", "flags"} or tuple(a["methods"].tolist()) != ARMS:
            raise ValueError("unexpected methods")
        scores, flags = a["scores"], a["flags"]
    if (scores.shape != (2352, len(ARMS)) or scores.dtype.kind != "f" or not np.isfinite(scores).all()
            or flags.shape != scores.shape or flags.dtype != bool):
        raise ValueError("unaligned, truncated or nonfinite predictions")
    clock, intervals = np.asarray(clock), np.asarray(intervals)
    if clock.shape != (2352,) or clock.dtype.kind not in "iu" or not np.all(np.diff(clock) == 1800):
        raise ValueError("require all held issue times as one regular half-hour clock")
    if (intervals.ndim != 2 or intervals.shape[1] != 2 or intervals.dtype.kind not in "iu"
            or len(intervals) > 500 or np.any(intervals[:, 1] <= intervals[:, 0])):
        raise ValueError("expected ordered event endpoints in integer clock seconds")
    keep = (intervals[:, 1] > clock[0]) & (intervals[:, 0] <= clock[-1])
    ev = intervals[keep]
    by_arm, delays = {}, {}
    for j, arm in enumerate(ARMS):
        by_arm[arm], delays[arm], weeks = _summary(clock, ev, scores[:, j], flags[:, j])
    comp = min(ARMS[1:], key=lambda a: (-(by_arm[a]["strict_event_f1"] or 0.), a))
    c, b = by_arm[ARMS[0]], by_arm[comp]
    common = sorted(delays[ARMS[0]].keys() & delays[comp].keys())
    lags = [(delays[ARMS[0]][i], delays[comp][i]) for i in common]
    med = np.median(lags, axis=0).tolist() if lags else None
    perweek = []
    for w in range(7):
        values = [lags[k] for k, i in enumerate(common) if weeks[i] == w]
        perweek.append(np.median(values, axis=0).tolist() if values else None)
    worst = np.max([x for x in perweek if x is not None], axis=0).tolist() if lags else None
    ci, n_valid = _ci(c, b)
    costs = meta["method_costs"]
    candidate, baseline = (costs[a] for a in (ARMS[0], comp))
    def ge(key):
        return c[key] is not None and b[key] is not None and c[key] >= b[key]
    def le(key):
        return c[key] is not None and b[key] is not None and c[key] <= b[key]
    gates = {
        "strict_absolute": (c["strict_event_f1"] or 0) > .60 and (c["event_recall"] or 0) > .75,
        "event_margin": c["strict_event_f1"] is not None and b["strict_event_f1"] is not None and
                        c["strict_event_f1"] - b["strict_event_f1"] >= .05,
        "positive_paired_lower": ci is not None and ci[0] > 0 and n_valid == 2000,
        "average_precision": ge("average_precision"), "vus_pr": ge("vus_pr"), "point_f1": ge("point_f1"),
        "point_fpr": le("point_fpr"), "outside_starts": le("outside_starts"),
        "median_common_delay": med is not None and med[0] <= med[1],
        "worst_week_common_delay": worst is not None and worst[0] <= worst[1],
        "cpu_budget": candidate["cpu_s"] <= 2 * baseline["cpu_s"],
        "process_rss_budget": bool(candidate["linux_process_peak_rss_kib"] and baseline["linux_process_peak_rss_kib"]
                                   and candidate["linux_process_peak_rss_kib"] <= 2*baseline["linux_process_peak_rss_kib"]),
    }
    return dict(methods=by_arm, strongest_matched_event_f1=comp, shared_hits=len(lags),
                median_shared_delays_seconds_candidate_baseline=med,
                worst_week_shared_medians_seconds_candidate_baseline=worst,
                paired_week_bootstrap_delta_f1_ci95=ci, bootstrap_defined=n_valid, gates=gates,
                screen_pass=all(gates.values()), promotion_eligible=False, sites=1,
                evidence_scope="Previously ungraded scheduled-building-event proxy; not technical fault or enterprise transfer.")
