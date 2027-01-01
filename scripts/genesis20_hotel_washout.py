import bisect
import json
import sys
from pathlib import Path

import numpy as np
from scripts.genesis20_hotel_calibrated import calibration, raw_window, reference
from scripts.genesis20_hotel_pressure import features, score, select
from scripts.genesis20_hotel_pressure_fit import (
    data,
    private_layouts,
    source,
    train_group,
)
from scripts.genesis20_hotel_settle_cache import read_roster


def assess(p, sdir, manifest, model):
    _, keys = private_layouts(manifest)
    roster, names, _ = source(p)
    pB = json.loads(model.read_text())
    cal = calibration(p, roster, names)
    # Pair using timestamps only. All 200 interventions and all 200 subsequent
    # settles must be accounted for exactly once, even where traces are missing.
    stress = []
    for name, e in roster.items():
        if "_healthy-" in name:
            continue
        ticks, x = raw_window(p, e, names)
        stress.append((ticks[-1], ticks[0], x, e, train_group(name, keys)))
    stress.sort(key=lambda r: r[0])
    ends = [r[0] for r in stress]
    settles = read_roster(sdir)
    used = set()
    rows = []
    if len(stress) != 200 or len(settles) != 200:
        raise ValueError("incomplete source")
    for e in settles.values():
        t, sx = raw_window(sdir, e, names)
        j = bisect.bisect_left(ends, t[0]) - 1
        if j < 0 or j in used:
            raise ValueError("non-unique chronological pair")
        used.add(j)
        end, start, x, orig, g = stress[j]
        if len(t) < 4 or t[0] - end > 120 or t[-4] - t[0] < 30:
            raise ValueError("temporal mismatch or no washout")
        if g is not None:
            continue
        ref = reference(cal, start)
        two = []
        for z in (x, sx):
            m, v, _ = features(ref, z[:, :, -4:])
            s = score(m, v, pB["weights"])
            two.append((s, select(s, pB["threshold"])))
        lab = json.loads(data(p, orig, "labels"))
        y = np.array([s in lab["target_services"] for s in names])
        pair = []
        for s, selected in two:
            best = np.flatnonzero(s == np.nanmax(s))
            hit = int(len(best) == 1 and y[best[0]])
            pair.extend(
                (
                    hit,
                    int(np.array_equal(selected, y)),
                    int(selected.any()),
                    float(np.max(s[y])),
                )
            )
        rows.append(pair)
    if len(used) != 200 or len(rows) != 100:
        raise ValueError("missed windows")
    a = np.array(rows)
    delta = a[:, 3] - a[:, 7]
    return {
        "groups": 10,
        "paired_stress_settle": len(rows),
        "declared": "retrospective timed 4-scrape exposed-layout test; post-stress residuals may persist",
        "active_stress": {
            "top1": int(a[:, 0].sum()),
            "exact": int(a[:, 1].sum()),
            "nonempty": int(a[:, 2].sum()),
        },
        "post_stress_settle": {
            "prior_target_top1": int(a[:, 4].sum()),
            "prior_target_exact": int(a[:, 5].sum()),
            "nonempty": int(a[:, 6].sum()),
        },
        "target_score_higher_during_stress": int((delta > 0).sum()),
        "target_score_equal": int((delta == 0).sum()),
        "median_stress_minus_settle_target_score": float(np.median(delta)),
    }


if __name__ == "__main__":
    print(json.dumps(assess(*[Path(arg) for arg in sys.argv[1:]]), indent=2))
