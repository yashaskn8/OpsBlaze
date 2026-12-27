"""Independent matching, physical-time scale audit, and archive/week-cluster comparison."""

import argparse
import hashlib
import json
import math
from collections import Counter, defaultdict
from datetime import datetime
from itertools import pairwise
from pathlib import Path

import numpy as np

HISTORY = "1faffe1bbc778a379b78c9b59c1b33916f7c49941fe2f87262c9f526e9fa4cf4"
TRUTH = "ebd865af2cc18fd7afb84656181456a1d15b25fe3f011db965a39024dfe44995"
MS = ("incumbent", "candidate", "persistence")
SC = ("native", "gap_stress", "cold18")


def raw(path, pin):
    b = path.read_bytes()
    if hashlib.sha256(b).hexdigest() != pin:
        raise ValueError("identity differs from preregistered archive or prediction")
    return b


def keyed(b, keys):
    out = {}
    for line in b.splitlines():
        r = json.loads(line)
        key = tuple(r[k] for k in keys)
        if key in out:
            raise ValueError("duplicate key")
        out[key] = r
    return out


def avg(vals):
    return sum(vals) / len(vals) if vals else None


def valid(x):
    return type(x) in (float, int) and math.isfinite(x)


def number_or_null(x):
    if x is not None and not valid(x):
        raise ValueError("invalid measurement")
    return x


def bounds(channel, p):
    if p is None:
        return None
    if channel != "T1":
        p = max(0, p)
    if channel == "RH_1":
        p = min(100, p)
    return p


def ci(ds_pairs):
    groups = defaultdict(list)
    for (ds, o), vals in ds_pairs.items():
        groups[ds].append((sum(vals), len(vals)))
    if not groups:
        return None
    rng = np.random.default_rng(20261227)
    draws = np.zeros((2000, 2))
    for v in groups.values():
        a = np.array(v, float)
        draws += a[rng.integers(len(a), size=(2000, len(a)))].sum(axis=1)
    return {
        "per_dataset_week_counts": {s: len(v) for s, v in groups.items()},
        "replicates": 2000,
        "percentile95": np.quantile(draws[:, 0] / draws[:, 1], [0.025, 0.975]).tolist(),
    }


def stats(rows, raw_units, uncertainty):
    av = [x for x in rows if x["y"] is not None]
    result = {}
    for name in MS:
        result[name] = {
            "issued_points": sum(x[name]["point"] for x in rows),
            "issued_intervals": sum(x[name]["interval"] for x in rows),
            "points_with_observed_target": sum(x[name]["point"] for x in av),
            "intervals_with_observed_target": sum(x[name]["interval"] for x in av),
        }
    comps = {}
    for base in ("incumbent", "persistence"):
        ms = {}
        for metric in ("abs", "sq", "mase", "hit", "width", "winkler"):
            if metric in ("abs", "sq") and not raw_units:
                continue
            vals = [
                (x[base][metric], x["candidate"][metric], x["dataset"], x["week"])
                for x in av
                if x[base][metric] is not None and x["candidate"][metric] is not None
            ]
            aa = avg([a for a, b, d, w in vals])
            bb = avg([b for a, b, d, w in vals])
            if metric == "sq":
                aa = math.sqrt(aa) if aa is not None else None
                bb = math.sqrt(bb) if bb is not None else None
            record = {
                "n": len(vals),
                base: aa,
                "candidate": bb,
                "delta": bb - aa if aa is not None else None,
            }
            if uncertainty and metric in ("mase", "winkler", "hit", "width"):
                cluster = defaultdict(list)
                for a, b, d, w in vals:
                    cluster[d, w].append(b - a)
                record["paired_week_block"] = ci(cluster)
            ms[{"abs": "mae", "sq": "rmse"}.get(metric, metric)] = record
        comps["candidate_vs_" + base] = ms
    return {
        "fixed_slots": len(rows),
        "observed_targets": len(av),
        "missing_targets": len(rows) - len(av),
        "scale_unavailable_observed": sum(x["scale"] is None for x in av),
        "methods": result,
        "paired": comps,
    }


def score(hist, pred, truth, pin):
    fields = ("dataset", "origin", "channel")
    hh = keyed(raw(hist, HISTORY), fields)
    pr = keyed(raw(pred, pin), fields + ("h", "scenario"))
    kt = {k + (h,) for k in hh for h in (1, 3, 6)}
    if (
        len(hh) != 145
        or {k + (s,) for k in kt for s in SC} != set(pr)
        or len(pr) != 1305
    ):
        raise ValueError("incomplete sealed predictions; do not open truth")
    ys = keyed(raw(truth, TRUTH), fields + ("h",))
    if set(ys) != kt:
        raise ValueError("invalid outcomes roster")
    rows = []
    cost = {}
    method_counts = Counter()
    sem = hashlib.sha256()
    for key, v in sorted(pr.items()):
        ds, o, c, h, s = key
        seq = hh[key[:3]]["history"]
        diffs = [
            abs(a - b) for a, b in pairwise(seq) if a is not None and b is not None
        ]
        scale = avg(diffs) if sum(diffs) > 0 else None
        if scale != v["scale"]:
            raise ValueError("inconsistent history scale")
        sub = (
            seq
            if s == "native"
            else seq[-18:]
            if s == "cold18"
            else [None if i % 11 == 5 or i >= 358 else a for i, a in enumerate(seq)]
        )
        if (
            sum(a is not None for a in sub) != v["n_observed"]
            or bounds(c, next((a for a in reversed(sub) if a is not None), None))
            != v["persistence"]["estimate"]
        ):
            raise ValueError("unmatched stress input or persistence")
        y = number_or_null(ys[key[:4]]["actual"])
        week = datetime.fromisoformat(o).date().isocalendar()[:2]
        row = {
            "dataset": ds,
            "channel": c,
            "scenario": s,
            "origin": o,
            "h": h,
            "scale": scale,
            "y": y,
            "week": week,
        }
        ct = tuple(v[m + "_cpu_seconds"] for m in MS[:2])
        ck = ds, o, c, s
        if any(not valid(a) or a < 0 for a in ct) or (ck in cost and cost[ck] != ct):
            raise ValueError("invalid cost binding")
        cost[ck] = ct
        symbolic = {k: a for k, a in v.items() if not k.endswith("_cpu_seconds")}
        sem.update(
            json.dumps(
                symbolic, sort_keys=True, allow_nan=False, separators=(",", ":")
            ).encode()
            + b"\n"
        )
        method_counts[
            str(
                v["candidate"].get(
                    "method", v["candidate"].get("method_used", "not_reported")
                )
            )
        ] += 1
        for m in MS:
            p = v[m]
            est, lo, hi = (number_or_null(p[k]) for k in ("estimate", "lower", "upper"))
            if (
                (lo is None) != (hi is None)
                or lo is not None
                and (hi < lo or est is None)
            ):
                raise ValueError("invalid interval")
            err = abs(est - y) if est is not None and y is not None else None
            hit = int(lo <= y <= hi) if lo is not None and y is not None else None
            w = hi - lo if hit is not None else None
            wink = w + 20 * max(0, lo - y, y - hi) if w is not None else None
            row[m] = {
                "point": est is not None,
                "interval": lo is not None,
                "abs": err,
                "sq": err * err if err is not None else None,
                "mase": err / scale if scale and err is not None else None,
                "width": w / scale if scale and w is not None else None,
                "winkler": wink / scale if scale and wink is not None else None,
                "hit": hit,
            }
        rows.append(row)
    overall = {
        s: stats([x for x in rows if x["scenario"] == s], False, True) for s in SC
    }
    groups = defaultdict(list)
    for row in rows:
        for keys in (
            ("dataset", "scenario"),
            ("dataset", "scenario", "h"),
            ("dataset", "channel", "scenario", "h"),
        ):
            key = "/".join(str(row[k]) for k in keys)
            groups[key].append(row)
    subgroups = {
        k: stats(rr, len({x["channel"] for x in rr}) == 1, k.count("/") == 1)
        for k, rr in groups.items()
    }
    return {
        "base_public": "7d1e950f3bfcc6b3f8ba281b72876cfacef26a6e",
        "candidate_source": "17724401db86c57eab05ebc9ac743a45cd4d3e12",
        "preregistered": "8e1594afbd2993352d9f275ec93eaab3b0debbc4",
        "actual_sealed_prediction_sha256": pin,
        "semantic_sha256": sem.hexdigest(),
        "archives": {
            "traffic": "b99aeabcbd6cc86f642da3a79d90883425798f58abd3b3302da2fa19dda73768",
            "appliances": "2fccf354445d886e7917620b0195db1f3e3e34d5a067a93b844694a4c561255a",
        },
        "held_history_sha256": HISTORY,
        "held_truth_sha256": TRUTH,
        "all_slots": len(rows),
        "unique_targets": len(ys),
        "overall": overall,
        "grouped_by_dataset_scenario_horizon_channel": subgroups,
        "candidate_method_counts": dict(method_counts),
        "cost": {
            "calls_per_arm": len(cost),
            **{
                m + "_cpu_s": sum(v[i] for v in cost.values())
                for i, m in enumerate(MS[:2])
            },
        },
        "limits": "One traffic station and one building; appliance targets share measurement times. Raw MAE/RMSE only available within a single physical channel. Week-block CIs are sensitivity intervals, not external validity. Issuance, conditional coverage, and proper interval scores are distinct. Three scenarios share each future target. An interval score cannot be computed for a missing interval.",
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for f in ("history", "predictions", "truth"):
        p.add_argument(f, type=Path)
    p.add_argument("pin")
    a = p.parse_args()
    print(
        json.dumps(
            score(a.history, a.predictions, a.truth, a.pin),
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
    )
