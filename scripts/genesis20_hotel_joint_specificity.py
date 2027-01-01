"""Frozen C: diagnostic active-vs-settle workload-matched marginal contrast."""

import bisect
import json
import sys
from pathlib import Path

import numpy as np
from scipy.special import logsumexp
from scripts.genesis20_hotel_calibrated import calibration, raw_window, reference
from scripts.genesis20_hotel_joint import hypotheses
from scripts.genesis20_hotel_pressure_fit import (
    data,
    private_layouts,
    source,
    train_group,
)
from scripts.genesis20_hotel_settle_cache import read_roster
from scripts.genesis20_hotel_specificity import controls


def run(cache, settle, manifest, base, joint):
    _, keys = private_layouts(manifest)
    roster, names, _ = source(cache)
    events = calibration(cache, roster, names)
    base = json.loads(base.read_text())["weights"]
    joint = json.loads(joint.read_text())["weights"]
    ss = []
    for name, e in roster.items():
        if "_healthy-" in name:
            continue
        t, x = raw_window(cache, e, names)
        ss.append((t[-1], t[0], x, e, train_group(name, keys)))
    ss.sort(key=lambda a: a[0])
    ends = [a[0] for a in ss]
    seen = set()
    rows = []
    incomplete = 0
    train_count = 0

    def predict(a):
        if a is None:
            return None
        hs, m = a
        z = m @ joint
        weights = np.exp(z - logsumexp(z))
        marginal = np.zeros(len(names))
        for h, p in zip(hs, weights, strict=True):
            for i in h:
                marginal[i] += p
        best = np.where(z == z.max())[0]
        selected = hs[int(best[0])] if len(best) == 1 else None
        return marginal, selected

    for e in read_roster(settle).values():
        t, sx = raw_window(settle, e, names)
        j = bisect.bisect_left(ends, t[0]) - 1
        if j < 0 or j in seen:
            raise ValueError("invalid pair")
        seen.add(j)
        last, first, x, orig, g = ss[j]
        if len(t) < 4 or t[0] - last > 120 or t[-4] - t[0] < 30:
            raise ValueError("invalid washout")
        if g is not None:
            train_count += 1
            continue
        r = reference(events, first)
        a = predict(hypotheses(r, x[:, :, -4:], base))
        b = predict(hypotheses(r, sx[:, :, -4:], base))
        if a is None or b is None:
            incomplete += 1
            continue
        lab = json.loads(data(cache, orig, "labels"))
        y = np.array([n in lab["target_services"] for n in names])
        c = controls(r, y, a[0] - b[0])

        def hit(q, y):
            s, selected = q
            top = np.flatnonzero(s == s.max())
            return [
                int(len(top) == 1 and y[top[0]]),
                int(selected is not None and set(selected) == set(np.flatnonzero(y))),
                int(bool(selected)),
            ]

        rows.append([*hit(a, y), *hit(b, y), None if c is None else c[0] - c[1]])
    if len(seen) != 200 or train_count != 100 or len(rows) + incomplete != 100:
        raise ValueError("incomplete paired results")
    a = np.array([r[:6] for r in rows])
    d = np.array([r[6] for r in rows if r[6] is not None])
    return {
        "active_settle_pairs": 100,
        "paired_complete": len(rows),
        "abstained_pairs": incomplete,
        "columns": [
            "active_top1",
            "active_exact",
            "active_nonempty",
            "settle_prior_target_top1",
            "settle_prior_target_exact",
            "settle_nonempty",
        ],
        "counts": a.sum(axis=0).tolist(),
        "workload_matched_pairs": len(d),
        "target_marginal_change_gt_matched_peer": int((d > 0).sum()),
        "median_target_minus_matched_control_marginal_change": float(np.median(d)),
        "scope": "Previously evaluated placements, frozen model only. Marginal membership is not calibrated probability of physical harm.",
    }


if __name__ == "__main__":
    print(json.dumps(run(*[Path(x) for x in sys.argv[1:]]), indent=2))
