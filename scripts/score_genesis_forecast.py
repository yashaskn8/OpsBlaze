"""Independent target-week paired scoring for a frozen chronological forecast."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np


def grade(data, predictions, *, selected="online_raw", seed=20261228):
    s = data["series"]
    start, dev, stride = data["calibration_end"], data["dev_end"], data["stride"]
    horizons = (1, 3, 6)
    ordered = [
        (o, h)
        for o in range(start, len(s), stride)
        for h in horizons
        if o + h - 1 < len(s)
    ]
    if start % stride or predictions["protocol"]["score_start"] != start:
        raise ValueError("misaligned frozen origins")
    expected = set(ordered)
    models = {}
    for r in predictions["rows"]:
        k = (r["origin"], r["horizon"])
        saved = models.setdefault(r["method"], {})
        if k not in expected or k in saved:
            raise ValueError("unknown or duplicate origin")
        vals = [r[j] for j in ("estimate", "lower", "upper")]
        if not all(v is None for v in vals) and (
            any(v is None or not np.isfinite(v) for v in vals)
            or not vals[1] <= vals[0] <= vals[2]
        ):
            raise ValueError("partial, invalid or unordered interval")
        saved[k] = vals
    if not {selected, "opsblaze_incumbent", "opsblaze_guarded_direct"} <= models.keys():
        raise ValueError("missing selected method or required comparator")
    if any(set(m) != expected for m in models.values()):
        raise ValueError("missing prediction rows")
    truth = {k: s[k[0] + k[1] - 1] for k in ordered if s[k[0] + k[1] - 1] is not None}
    keys = [k for k in truth if all(m[k][0] is not None for m in models.values())]
    if not keys:
        raise ValueError("no joint answers")
    scale = np.mean(
        [
            abs(s[i] - s[i - 1])
            for i in range(1, dev)
            if s[i] is not None and s[i - 1] is not None
        ]
    )
    hh = np.array([h for o, h in keys])
    yt = np.array([truth[k] for k in keys])
    groups = np.array([(o + h - 1 - start) // 168 for o, h in keys])
    methods = {}
    loss = {}
    for name, m in models.items():
        pred, lo, hi = np.array([m[k] for k in keys]).T
        err = np.abs(yt - pred)
        w = hi - lo
        ins = w + 20 * np.maximum.reduce([lo - yt, yt - hi, np.zeros_like(yt)])
        ok = (yt >= lo) & (yt <= hi)
        loss[name] = np.column_stack([err, ins])

        def stats(mask, err=err, w=w, ins=ins, ok=ok):
            return {
                "n": int(mask.sum()),
                "mae": float(err[mask].mean()),
                "rmse": float(np.sqrt((err[mask] ** 2).mean())),
                "mase": float(err[mask].mean() / scale),
                "winkler90": float(ins[mask].mean()),
                "coverage90": float(ok[mask].mean()),
                "mean_width": float(w[mask].mean()),
            }

        methods[name] = {
            "answer_count": sum(m[k][0] is not None for k in truth),
            "all": stats(np.ones(len(yt), bool)),
            "by_horizon": {str(h): stats(hh == h) for h in horizons},
        }
    ids = np.unique(groups)
    rng = np.random.default_rng(seed)
    indices = rng.integers(0, len(ids), (4000, len(ids)))
    counts = np.array([(groups == g).sum() for g in ids])
    denom = counts[indices].sum(axis=1)[:, None]
    ci = {}
    for name in models:
        if name == selected:
            continue
        diff = loss[selected] - loss[name]
        sums = np.array([diff[groups == g].sum(axis=0) for g in ids])
        bounds = np.quantile(
            sums[indices].sum(axis=1) / denom, [0.025, 0.975], axis=0
        ).T.tolist()
        ci[name] = {"delta_mae_95": bounds[0], "delta_winkler90_95": bounds[1]}
    return {
        "target_slots": len(ordered),
        "observed_targets": len(truth),
        "jointly_answered": len(keys),
        "candidate_preselected": selected,
        "training_lag1_mae_scale": float(scale),
        "methods": methods,
        "selected_minus_comparator_target_week_bootstrap": ci,
        "bootstrap_blocks": len(ids),
        "bootstrap_replicates": 4000,
        "costs": predictions["costs"],
        "limits": "One measured series, not service telemetry. Target-week blocks resampled within this chronology, not sites. CPU timings for adaptive family are joint; costs of baselines not equivalent to standalone candidate-only timings.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("predictions", type=Path)
    args = parser.parse_args()
    output = grade(
        json.loads(args.data.read_text()), json.loads(args.predictions.read_text())
    )
    output.update(
        frozen_predictions_sha256=hashlib.sha256(
            args.predictions.read_bytes()
        ).hexdigest(),
        input_sha256=hashlib.sha256(args.data.read_bytes()).hexdigest(),
    )
    print(json.dumps(output, indent=2, sort_keys=True, allow_nan=False))
