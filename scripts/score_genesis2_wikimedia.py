"""Score the locked aggregate demand transfer, with explicit point/interval support."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np

from scripts.score_genesis_forecast import grade

ARMS = {
    "persistence",
    "frozen",
    "periodic",
    "equal",
    "online",
    "online_raw",
    "online_aci",
    "online_adaptive",
    "opsblaze_incumbent",
    "opsblaze_guarded_direct",
    "seasonal_naive",
}


def support_grade(series, rows, start, end, *, arms=ARMS):
    roster = {}
    expected = {
        (o, h)
        for o in range(start, end, 6)
        if o > 0
        for h in (1, 3, 6)
        if o + h - 1 < end
    }
    for r in rows:
        bucket = roster.setdefault(r["method"], {})
        k = (r["origin"], r["horizon"])
        if k not in expected or k in bucket:
            raise ValueError("duplicate or out-of-scope origin")
        point, lo, hi = (r[j] for j in ("estimate", "lower", "upper"))
        if (lo is None) != (hi is None) or (point is None and lo is not None):
            raise ValueError("partial interval or interval without point")
        if any(x is not None and not np.isfinite(x) for x in (point, lo, hi)):
            raise ValueError("nonfinite prediction")
        if lo is not None and not lo <= point <= hi:
            raise ValueError("unordered interval")
        bucket[k] = r
    if set(roster) != arms or any(set(m) != expected for m in roster.values()):
        raise ValueError("unmatched method or origin roster")
    truth = {
        k: series[k[0] + k[1] - 1]
        for k in expected
        if series[k[0] + k[1] - 1] is not None
    }
    all_points = [
        k for k in truth if all(v[k]["estimate"] is not None for v in roster.values())
    ]
    all_intervals = [
        k
        for k in truth
        if all(
            v[k][j] is not None
            for v in roster.values()
            for j in ("estimate", "lower", "upper")
        )
    ]
    methods = {}
    for name, v in roster.items():
        pts = [k for k in truth if v[k]["estimate"] is not None]
        full = [k for k in pts if v[k]["lower"] is not None]

        def mae(keys, v=v):
            return (
                float(np.mean([abs(v[k]["estimate"] - truth[k]) for k in keys]))
                if keys
                else None
            )

        def wink(keys, v=v):
            return (
                float(
                    np.mean(
                        [
                            v[k]["upper"]
                            - v[k]["lower"]
                            + 20
                            * max(v[k]["lower"] - truth[k], truth[k] - v[k]["upper"], 0)
                            for k in keys
                        ]
                    )
                )
                if keys
                else None
            )

        methods[name] = {
            "point_support": len(pts),
            "full_interval_support": len(full),
            "partial_point_only": len(pts) - len(full),
            "supported_mae": mae(pts),
            "common_point_mae": mae(all_points),
            "supported_winkler": wink(full),
            "common_interval_winkler": wink(all_intervals),
        }
    return {
        "slots": len(expected),
        "observed": len(truth),
        "common_points": len(all_points),
        "common_intervals": len(all_intervals),
        "methods": methods,
    }


def score(input_path, prediction_path, provenance_path, source, pin):
    def digest(p):
        return hashlib.sha256(p.read_bytes()).hexdigest()

    if digest(prediction_path) != pin:
        raise ValueError("prediction pin mismatch")
    d = json.loads(input_path.read_text())
    raw = json.loads(prediction_path.read_text())
    prov = json.loads(provenance_path.read_text())
    if digest(input_path) != prov["prepared_sha256"] or raw[
        "standalone_parity_slots"
    ] != len(d["series"]):
        raise ValueError("input or parity coverage mismatch")
    held = support_grade(
        d["series"], raw["rows"], d["calibration_end"], len(d["series"])
    )
    cold = support_grade(d["series"], raw["cold_rows"], 6, 168)
    clean = {
        **raw,
        "rows": [
            {**r, "estimate": None, "lower": None, "upper": None}
            if r["lower"] is None
            else r
            for r in raw["rows"]
        ],
    }
    g = grade(d, clean)
    g.update(
        source_revision=source,
        prediction_sha256=pin,
        input_sha256=digest(input_path),
        provenance=prov,
        standalone_parity_slots=raw["standalone_parity_slots"],
        held_point_and_partial_support=held,
        cold=cold,
        protocol=raw["protocol"],
        limits="One public page-view demand proxy, not direct CPU or incident telemetry; timestamp UTC chronologically ordered. Target-week block resampling within one series only; CPU costs include actual stream updates; same-core concurrent process limited wall-time comparability.",
    )
    return g


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for n in ("input", "predictions", "provenance"):
        p.add_argument(n, type=Path)
    p.add_argument("source")
    p.add_argument("pin")
    a = p.parse_args()
    print(
        json.dumps(
            score(a.input, a.predictions, a.provenance, a.source, a.pin),
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
    )
