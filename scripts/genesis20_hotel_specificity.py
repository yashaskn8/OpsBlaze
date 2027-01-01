"""Matched non-colocated-service specificity control, evaluated after predictions."""

import bisect
import itertools
import json
import sys
from pathlib import Path

import numpy as np
from scripts.genesis20_hotel_calibrated import calibration, raw_window, reference
from scripts.genesis20_hotel_pressure import FEATURES, features, ranks, score
from scripts.genesis20_hotel_pressure_fit import (
    data,
    private_layouts,
    source,
    train_group,
)
from scripts.genesis20_hotel_settle_cache import read_roster


def controls(ref, true_ids, changes):
    # Membership is used ONLY by the evaluator to match comparison rows.
    ids = tuple(np.flatnonzero(true_ids))
    if not 1 <= len(ids) <= 2:
        raise ValueError("one or two independently nominated rows required")
    keys = [FEATURES.index("instructions"), FEATURES.index("cpu_utilization")]
    activity = ranks(np.nanmedian(ref[:, keys], axis=2))
    if not np.all(np.isfinite(activity[list(ids)])) or not np.all(
        np.isfinite(changes[list(ids)])
    ):
        return None
    peers = [
        i
        for i in range(len(true_ids))
        if not true_ids[i] and np.all(np.isfinite(activity[i]))
    ]
    if len(peers) < len(ids):
        return None
    options = list(itertools.permutations(peers, len(ids)))
    d = np.sum((activity[np.asarray(options)] - activity[list(ids)]) ** 2, axis=(1, 2))
    best = np.asarray(options)[np.isclose(d, np.min(d), rtol=0, atol=1e-12)]
    if not np.all(np.isfinite(changes[best])):
        return None
    return float(np.mean(changes[list(ids)])), float(np.mean(changes[best]))


def assess(cache, settle, manifest, model):
    _, keys = private_layouts(manifest)
    roster, names, _ = source(cache)
    events = calibration(cache, roster, names)
    w = json.loads(model.read_text())["weights"]
    stress = []
    for name, e in roster.items():
        if "_healthy-" in name:
            continue
        ticks, x = raw_window(cache, e, names)
        stress.append((ticks[-1], ticks[0], ticks, x, e, train_group(name, keys)))
    stress.sort(key=lambda r: r[0])
    ends = [r[0] for r in stress]
    sr = read_roster(settle)
    seen = set()
    results = []
    timings = []
    grouped = {}
    if len(stress) != 200 or len(sr) != 200:
        raise ValueError("incomplete chronological population")
    for ste in sr.values():
        st, sx = raw_window(settle, ste, names)
        j = bisect.bisect_left(ends, st[0]) - 1
        if j < 0 or j in seen:
            raise ValueError("invalid chronological matching")
        seen.add(j)
        end, start, times, x, e, g = stress[j]
        if not len(st) >= 4 or st[0] - end > 120 or st[-4] - st[0] < 30:
            raise ValueError("inadequate washout")
        if g is not None:
            continue
        if not np.array_equal(np.diff(times[-4:]), np.diff(st[-4:])):
            raise ValueError("scrape spacing not matched")
        timings.append([st[0] - end, st[-4] - st[0], st[-4] - end, st[-1] - st[-4]])
        ref = reference(events, start)
        ss = []
        for z in (x, sx):
            f, v, _ = features(ref, z[:, :, -4:])
            ss.append(score(f, v, w))
        lab = json.loads(data(cache, e, "labels"))
        y = np.array([s in lab["target_services"] for s in names])
        values = controls(ref, y, ss[0] - ss[1])
        if values is None:
            continue
        results.append(values)
        gid = tuple(np.flatnonzero(y))
        grouped.setdefault(gid, []).append(values[0] - values[1])
    if len(seen) != 200 or len(timings) != 100:
        raise ValueError("lost windows")
    a = np.array(results)
    d = a[:, 0] - a[:, 1]
    t = np.array(timings)
    means = np.array([np.mean(v) for v in grouped.values()])
    return {
        "matched_windows": len(a),
        "nonobserved_matches": len(timings) - len(a),
        "target_change_exceeds_control": int((d > 1e-12).sum()),
        "target_control_tied": int((np.abs(d) <= 1e-12).sum()),
        "median_target_minus_control_change": float(np.median(d)),
        "median_target_change": float(np.median(a[:, 0])),
        "median_matched_control_change": float(np.median(a[:, 1])),
        "groups_with_positive_mean_difference": int((means > 0).sum()),
        "groups": len(means),
        "time_columns": [
            "first_settle_after_last_active",
            "discarded_settle_prefix_seconds",
            "first_selected_settle_after_last_active",
            "selected_four_scrape_span",
        ],
        "min_seconds": t.min(axis=0).tolist(),
        "max_seconds": t.max(axis=0).tolist(),
        "active_settle_scrape_spacing_identical": True,
    }


if __name__ == "__main__":
    print(json.dumps(assess(*[Path(s) for s in sys.argv[1:]]), indent=2))
