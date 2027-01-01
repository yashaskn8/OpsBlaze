"""Pre-stress experimental deployment profile. Development placement fit only.
No group or label is supplied to the counter transform, scorer, or cut.
"""

import json
import sys
import warnings
from pathlib import Path

import numpy as np
from scripts import genesis20_hotel_pressure as candidate
from scripts.genesis20_hotel_pressure_fit import (
    data,
    incumbent,
    private_layouts,
    source,
    train_group,
)


def raw_window(cache, e, names):
    text = data(cache, e, "cgroup")
    times = [int(line.split(",", 1)[0]) for line in text.splitlines()[1:]]
    if times != sorted(set(times)):
        raise ValueError("overlapping or unordered scrapes")
    return times, incumbent.array(incumbent.counters(text), names)


def calibration(cache, roster, names):
    # A real operator must supply these known-no-stress calibration events.
    # Role flags/time are available to the reference selector, never to scoring.
    events = []
    for folder, e in roster.items():
        if "_healthy-" not in folder:
            continue
        t, x = raw_window(cache, e, names)
        events.append((t[-1], x))
    return sorted(events, key=lambda ev: ev[0])


def reference(events, start):
    prior = [x for t, x in events if t < start]
    if not prior:
        raise ValueError("no earlier certified no-stress reference")
    return prior[-1]


def sham(x):
    # Two central scrapes excluded: 30s source rate window, 15s sample spacing.
    k = x.shape[-1] // 2
    if k < 4 or x.shape[-1] - k - 1 < 3:
        raise ValueError("short healthy pin")
    return x[:, :, : k - 1], x[:, :, k + 1 :]


def metrics(s, y):
    best = set(np.flatnonzero(s == np.nanmax(s)))
    n = y.sum()
    return [
        int(len(best) == 1 and bool(y[list(best)].any())),
        int(
            all(np.isfinite(s[i]) and (s >= s[i]).sum() <= n for i in np.flatnonzero(y))
        ),
    ]


def fit_b(cache, manifest, model):
    groups, keys = private_layouts(manifest)
    roster, names, _ = source(cache)
    events = calibration(cache, roster, names)
    rows = []
    for folder, e in roster.items():
        g = train_group(folder, keys)
        if g is None:
            continue
        times, x = raw_window(cache, e, names)
        is_healthy = "_healthy-" in folder
        if is_healthy:
            r, x = sham(x)
        else:
            r = reference(events, times[0])
        m, v, _ = candidate.features(r, x)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            incumbent_s = incumbent.diagnose(r, x)["joint"]
            incset = incumbent.select(incumbent_s)
        truth = (
            set()
            if is_healthy
            else set(json.loads(data(cache, e, "labels"))["target_services"])
        )
        if truth and truth != set(g.split("+")):
            raise ValueError("split inconsistency")
        y = np.array([s in truth for s in names])
        rows.append((m, v, y, g, incumbent_s, incset))
    if len(rows) != 110 or sum(r[2].any() for r in rows) != 100:
        raise ValueError("missing development rows")
    held = []
    for g in groups:
        w = candidate.fit([r[:4] for r in rows if r[3] != g])
        held.extend(
            (candidate.score(m, v, w), y, base, sel)
            for m, v, y, group, base, sel in rows
            if group == g
        )
    budget = sum(bool(sel) for _, y, _, sel in held if not y.any())

    def objective(t):
        exact = f1 = false = 0
        for s, y, _, _ in held:
            got = candidate.select(s, t)
            if y.any():
                exact += int(np.array_equal(got, y))
                f1 += 2 * np.count_nonzero(y & got) / (got.sum() + y.sum())
            else:
                false += int(got.any())
        return (false <= budget, exact, round(float(f1), 8), -false, t)

    pooled = np.concatenate([s[np.isfinite(s)] for s, _, _, _ in held])
    grid = np.unique(
        np.r_[
            np.quantile(pooled, np.arange(51) / 50), np.nextafter(pooled.max(), np.inf)
        ]
    )
    _, ex, _, negfa, t = max(objective(float(c)) for c in grid)
    w = candidate.fit([r[:4] for r in rows])
    payload = {
        "weights": w.tolist(),
        "threshold": t,
        "estimator": "same signed-pressure regularized ridge as A",
        "training_layout_count": len(groups),
        "healthy_reference": "latest earlier known healthy calibration, timestamp order only",
        "negative_control": "each healthy pin first 5 vs last 6 of 13, two intervening samples excluded",
        "threshold_selection_oof": {
            "dev_stress": 100,
            "dev_sham": 10,
            "incumbent_false_alarms": budget,
            "B_false_alarms": -negfa,
            "B_exact": ex,
            "B_top1_oracle_cardinality_ceiling": np.sum(
                [metrics(s, y) for s, y, _, _ in held if y.any()], axis=0
            ).tolist(),
            "incumbent_top1_oracle_cardinality_ceiling": np.sum(
                [metrics(b, y) for _, y, b, _ in held if y.any()], axis=0
            ).tolist(),
        },
    }
    model.write_text(json.dumps(payload, sort_keys=True, indent=2) + "\n")
    print(json.dumps(payload["threshold_selection_oof"], sort_keys=True))


if __name__ == "__main__":
    fit_b(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
