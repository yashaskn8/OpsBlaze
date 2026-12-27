"""Grade all preregistered hourly forecast slots, separating prediction availability and paired accuracy."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from itertools import pairwise
from pathlib import Path

import numpy as np

from scripts.prepare_prsa_dev import origins
from scripts.project_prsa_evaluation import CHANNELS, HELD

METHODS = ("persistence", "incumbent", "candidate")
SCENARIOS = ("native", "gap_stress", "cold18")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def finite(x):
    return type(x) in (int, float) and math.isfinite(x)


def ratio(a, b):
    return a / b if b else None


def mean(xs):
    return sum(xs) / len(xs) if xs else None


def cond(a, b):
    return None if a is None or b is None else a - b


def score(source, predictions, truth, pin):
    raw = predictions.read_bytes()
    if digest(raw) != pin:
        raise ValueError("uncertified predictions")
    source_map = {}
    for line in source.read_bytes().splitlines():
        r = json.loads(line)
        seq = r["history"]
        s = [abs(v - u) for u, v in pairwise(seq) if v is not None and u is not None]
        source_map[r["station"], r["origin"], r["channel"]] = (
            seq,
            mean(s) if s and sum(s) > 0 else None,
        )
    origin = [x.isoformat() for x in origins(2016)]
    hrs = (1, 3, 6)
    expected = {(st, o, c) for st in HELD for o in origin for c in CHANNELS}
    if set(source_map) != expected:
        raise ValueError("bad history coverage")
    actual = {}
    for ln in truth.read_bytes().splitlines():
        z = json.loads(ln)
        k = z["station"], z["origin"], z["channel"], z["h"]
        if k in actual or (z["actual"] is not None and not finite(z["actual"])):
            raise ValueError("invalid future value")
        actual[k] = z["actual"]
    if set(actual) != {k + (h,) for k in expected for h in hrs}:
        raise ValueError("missing truth record")
    seen = set()
    rows = []
    cpu = {}
    for line in raw.splitlines():
        r = json.loads(line)
        st, o, c, h, sc = (
            r[x] for x in ("station", "origin", "channel", "h", "scenario")
        )
        key = st, o, c, h, sc
        if (
            key in seen
            or (st, o, c) not in expected
            or h not in hrs
            or sc not in SCENARIOS
        ):
            raise ValueError("incomplete/unknown scenario")
        seen.add(key)
        seq, scale = source_map[st, o, c]
        v = actual[st, o, c, h]
        if (scale is None) != (r["scale"] is None) or (
            scale is not None and not math.isclose(scale, r["scale"], rel_tol=1e-11)
        ):
            raise ValueError("future-informed or inconsistent scale")
        sub = (
            seq
            if sc == "native"
            else seq[-18:]
            if sc == "cold18"
            else [None if i % 11 == 5 or i >= 118 else x for i, x in enumerate(seq)]
        )
        last = next((x for x in reversed(sub) if x is not None), None)
        if (
            last != r["persistence"]["estimate"]
            or sum(x is not None for x in sub) != r["n_observed"]
        ):
            raise ValueError("stress population mismatch")
        cost = tuple(r[x + "_cpu_seconds"] for x in METHODS[1:])
        clock = (st, o, c, sc)
        if not all(finite(x) and x >= 0 for x in cost) or (
            clock in cpu and cpu[clock] != cost
        ):
            raise ValueError("duplicated or unbound process timing")
        cpu[clock] = cost
        out = {
            "station": st,
            "origin": o,
            "channel": c,
            "h": h,
            "scenario": sc,
            "actual": v,
        }
        for m in METHODS:
            p = r[m]
            est, lo, hi = p.get("estimate"), p.get("lower"), p.get("upper")
            if est is not None and not finite(est):
                raise ValueError("invalid estimate")
            if (lo is None) != (hi is None) or (
                lo is not None and (not finite(lo) or not finite(hi) or hi < lo)
            ):
                raise ValueError("invalid prediction interval")
            err = abs(est - v) if est is not None and v is not None else None
            width = hi - lo if lo is not None and v is not None else None
            wink = width + 20 * max(0, lo - v, v - hi) if width is not None else None
            out[m] = {
                "actual_error": err,
                "point": est is not None,
                "interval": lo is not None,
                "mase": err / scale if err is not None and scale is not None else None,
                "winkler": wink / scale
                if wink is not None and scale is not None
                else None,
                "width": width / scale
                if width is not None and scale is not None
                else None,
                "hit": int(lo <= v <= hi) if width is not None else None,
            }
        rows.append(out)
    if len(seen) != 6 * 26 * 11 * 3 * 3:
        raise ValueError("incomplete prediction output")
    primary = {}
    by_h = {}
    per_channel = {}
    per_station = {}

    def summary(rr):
        valid = [x for x in rr if x["actual"] is not None]
        stats = {}
        for m in METHODS:
            vs = [x[m] for x in valid]
            stats[m] = {
                "point_available_observed": sum(x["point"] for x in vs),
                "interval_available_observed": sum(x["interval"] for x in vs),
                "all_slot_point_issuance": sum(x[m]["point"] for x in rr),
                "all_slot_interval_issuance": sum(x[m]["interval"] for x in rr),
                "own": {
                    k: {
                        "n": sum(x[k] is not None for x in vs),
                        "mean": mean([x[k] for x in vs if x[k] is not None]),
                    }
                    for k in ("mase", "winkler", "width", "hit")
                },
            }
        common = {}
        for k in ("mase", "winkler", "width", "hit"):
            pairs = [
                (x["incumbent"][k], x["candidate"][k])
                for x in valid
                if x["incumbent"][k] is not None and x["candidate"][k] is not None
            ]
            a = mean([v[0] for v in pairs])
            b = mean([v[1] for v in pairs])
            common[k] = {
                "n": len(pairs),
                "incumbent": a,
                "candidate": b,
                "candidate_minus_incumbent": cond(b, a),
            }
            if k == "mase" and pairs:
                common[k]["history_scaled_rmse"] = {
                    m: float(np.sqrt(np.mean([v[i] ** 2 for v in pairs])))
                    for i, m in enumerate(METHODS[1:])
                }
        point_only = {}
        for m, n in [("incumbent", "candidate"), ("candidate", "incumbent")]:
            q = [x[m]["mase"] for x in valid if x[m]["point"] and not x[n]["point"]]
            point_only[m + "_only"] = {
                "n": len(q),
                "n_scale_eligible": sum(z is not None for z in q),
                "mase": mean([z for z in q if z is not None]),
            }
        return {
            "all_slots": len(rr),
            "absent_targets": len(rr) - len(valid),
            "observed_targets": len(valid),
            "methods": stats,
            "paired": common,
            "one_sided_point_forecasts": point_only,
        }

    for sc in SCENARIOS:
        rr = [x for x in rows if x["scenario"] == sc]
        primary[sc] = summary(rr)
        by_h[sc] = {str(h): summary([x for x in rr if x["h"] == h]) for h in hrs}
        per_station[sc] = {
            st: summary([x for x in rr if x["station"] == st])["paired"] for st in HELD
        }
        per_channel[sc] = {
            c: summary([x for x in rr if x["channel"] == c])["paired"] for c in CHANNELS
        }
        for k in ("mase", "winkler", "width", "hit"):
            clusters = np.zeros((len(HELD), len(origin), 2))
            for x in rr:
                u = x["incumbent"][k]
                v = x["candidate"][k]
                if u is not None and v is not None:
                    clusters[HELD.index(x["station"]), origin.index(x["origin"])] += [
                        v - u,
                        1,
                    ]
            rng = np.random.default_rng(20261227)
            B = 2000
            s, j = clusters.shape[:2]
            g = clusters[
                np.arange(s)[None, :, None], rng.integers(j, size=(B, s, j))
            ].sum(axis=(1, 2))
            site = clusters.sum(axis=1)[rng.integers(s, size=(B, s))].sum(axis=1)
            week = clusters.sum(axis=0)[rng.integers(j, size=(B, j))].sum(axis=1)

            def ci(t):
                return (
                    np.percentile(
                        t[t[:, 1] > 0, 0] / t[t[:, 1] > 0, 1], [2.5, 97.5]
                    ).tolist()
                    if np.any(t[:, 1] > 0)
                    else None
                )

            primary[sc]["paired"][k]["paired_delta_percentile_95"] = {
                "site_stratified_week": ci(g),
                "whole_site": ci(site),
                "calendar_week_all_sites": ci(week),
                "replicates": B,
            }
    return {
        "source": "UCI 501 DOI 10.24432/C5RK5G, CC BY 4.0, Song Chen. Six held stations, 2016 local hours.",
        "candidate_source": "bd9c412709da3f7addc8ef3dda79bf5b86a5f7e3",
        "incumbent_public": "65b81e3f7af367855e64201b6735d490c800125b",
        "history_sha256": digest(source.read_bytes()),
        "truth_sha256": digest(truth.read_bytes()),
        "sealed_prediction_sha256": pin,
        "all_slots": len(rows),
        "primary": primary,
        "by_horizon": by_h,
        "per_channel_paired": per_channel,
        "per_station_paired": per_station,
        "process_cost": {
            "unique_forecast_calls_per_arm": len(cpu),
            "incumbent_cpu_s": sum(v[0] for v in cpu.values()),
            "candidate_cpu_s": sum(v[1] for v in cpu.values()),
        },
        "interpretation": "MASE only where observed history has a positive adjacent-difference scale; interval issuance and conditional empirical coverage are distinct. No pooling raw errors in different physical units. Weekly and station resampling give sensitivity bounds, not external deployment claims. Cold18 changes input only, not target. All failed or abstained outputs remain in denominators.",
        "promotion_eligible": False,
        "external_production_acceptance": False,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for f in ("histories", "predictions", "truth"):
        p.add_argument(f, type=Path)
    p.add_argument("pin")
    a = p.parse_args()
    print(
        json.dumps(
            score(a.histories, a.predictions, a.truth, a.pin),
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
    )
