"""Frozen HGB continuous feature history vs artificial mid-stream cold start.

No target labels enter either ranker or daily issue quota. The pre-roll uses
the same real quota for both; notification cooldown is not reset at the
evaluation boundary. Every issued warning is charged.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pickle
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from scipy.special import expit

from scripts import genesis18_backblaze_fit as fit
from scripts import genesis19_backblaze_trial as old
from scripts import genesis20_forecast as xx
from scripts import genesis20_warning_queue as warning

B = 3
H = 3
QUOTA = 0.5
BASELINE = "b8c81667bec39e5052dbaeeaf60ebd38bfc131c80574629cba358fae78eb0a22"
HISTORY = "2574962246a80f11247cba8521891f55163f51a2e1c6629492c9ca4ed6d520c6"


def panel(cache):
    q = 2
    first = date.fromisoformat("2026-06-07")
    ds = [(first + timedelta(i)).isoformat() for i in range(17)]
    url = f"https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data/data_Q{q}_{first.year}.zip"
    req = ["date", "serial_number", "model", "capacity_gb", "failure", *fit.SMART_COLS]
    tables = []
    manifest = []
    for day in ds:
        p = cache / (day + ".parquet")
        m = json.loads((cache / (day + ".json")).read_text())
        if (
            m["url"] != url
            or Path(m["member"]).name != day + ".csv"
            or fit.sha(p) != m["parquet_sha256"]
        ):
            raise ValueError("source mismatch")
        t = pq.read_table(p, columns=req, use_threads=False)
        if (
            len(t) != m["rows"]
            or any(c.null_count for c in t.columns)
            or not pc.all(pc.equal(t["date"], day)).as_py()
            or pc.sum(t["failure"]).as_py() != m["failures"]
        ):
            raise ValueError("member content mismatch")
        tables.append(t)
        manifest.append(m)
    t = pa.concat_tables(tables)
    del tables
    dt, sn, md = [pc.dictionary_encode(t[k]).combine_chunks() for k in req[:3]]
    day = np.array([ds.index(v) for v in dt.dictionary.to_pylist()], dtype=np.int16)[
        dt.indices.to_numpy()
    ]
    serials = sn.indices.to_numpy()
    ix = np.lexsort((day, serials))
    raw = np.empty((len(day), 11), np.float32)
    for i, k in enumerate(fit.SMART_COLS):
        raw[:, i] = t[k].to_numpy()[ix]
    return {
        "day": day[ix],
        "sn": serials[ix],
        "model": md.indices.to_numpy()[ix],
        "raw": raw,
        "cap": t["capacity_gb"].to_numpy()[ix],
        "failure": t["failure"].to_numpy()[ix],
        "serials": sn.dictionary.to_pylist(),
        "models": md.dictionary.to_pylist(),
        "days": len(ds),
        "manifest": manifest,
    }


def cold_view(d, boundary):
    """Keep source rows and outcome identity; split only feature-memory epochs."""
    day = d["day"]
    ids = fit._index(d)[0]
    change = np.r_[
        True, (ids[1:] != ids[:-1]) | ((day[1:] >= boundary) & (day[:-1] < boundary))
    ]
    cold_ids = np.cumsum(change, dtype=np.int32) - 1
    first = np.flatnonzero(change).astype(np.int32)
    # fits the existing pinned 32-day calendar indexed representation
    return d | {"index": (cold_ids, first, cold_ids * 32 + day)}


def score(d, rows, model, boundary=B):
    cold = cold_view(d, boundary)
    wr = np.empty(len(rows), np.float32)
    cr = np.empty_like(wr)
    wg = np.empty_like(wr)
    cg = np.empty_like(wr)

    def for_features(x):
        p = model.predict_proba(x)[:, 1].clip(1e-7, 1 - 1e-7)
        return expit(np.log(p / (1 - p)) + np.log(0.2)).astype(np.float32), x[
            :, 46
        ] + 0.5 * x[:, 47]

    for start in range(0, len(rows), 32768):
        end = min(len(rows), start + 32768)
        at = rows[start:end]
        x = fit.features(d, at)
        z = for_features(x)
        wr[start:end], wg[start:end] = z
        cr[start:end], cg[start:end] = z
        post = np.flatnonzero(d["day"][at] >= boundary)
        if len(post):
            q = for_features(fit.features(cold, at[post]))
            cr[start + post], cg[start + post] = q
    return wr, wg, cr, cg


def receipt(ids, day, issued, y, lead, target_events, all_events, slots, boundary):
    """Charge pre-roll notifications and prior-window outcomes without false recall."""
    pos = issued[y[issued] == 1]
    if not np.isin(ids[pos], all_events).all():
        raise ValueError("positive outside first-failure census")
    credited = pos[np.isin(ids[pos], target_events)]
    prior = pos[~np.isin(ids[pos], target_events)]
    hit, first = np.unique(ids[credited], return_index=True)
    # Issue queue is chronological, so the first occurrence is earliest.
    prehits = int(np.count_nonzero(day[credited[first]] < boundary))
    count = np.bincount(day[issued], minlength=len(slots))
    if not np.array_equal(count, slots):
        raise ValueError("realized workload mismatch")
    return {
        "issued": len(issued),
        "preboundary_issues": int((day[issued] < boundary).sum()),
        "known_false": int((y[issued] == 0).sum()),
        "unresolved": int((y[issued] < 0).sum()),
        "prior_window_positive_notifications": len(prior),
        "duplicate_target_notifications": len(credited) - len(hit),
        "target_first_failures": len(target_events),
        "target_hits": len(hit),
        "target_hits_from_preboundary_issue": prehits,
        "unconditional_recall": len(hit) / len(target_events)
        if len(target_events)
        else None,
        "target_precision_lower": len(hit) / len(issued) if len(issued) else None,
        "lead_days": [int((lead[credited[first]] == k).sum()) for k in (1, 2, 3)],
    }, np.isin(target_events, hit)


def evaluate(d, model):
    pop = fit.cohort(d, H)
    rows = pop["rows"]
    ids_all = fit._index(d)[0]
    ids = ids_all[rows]
    day = d["day"][rows]
    events = ids_all[pop["events"]]
    target_events = events[d["day"][pop["events"]] >= B]
    y, lead = pop["target"], pop["lead"]
    tie_map = np.array(
        [
            int.from_bytes(hashlib.sha256(s.encode()).digest()[:8], "big")
            for s in d["serials"]
        ],
        np.uint64,
    )
    if len(np.unique(tie_map)) != len(tie_map):
        raise ValueError("tie collision")
    ties = tie_map[d["sn"][rows]]
    slots = (np.bincount(day, minlength=d["days"]) * QUOTA / 1000).astype(int)
    wr, wg, cr, cg = score(d, rows, model)
    pre = day < B
    if not (np.array_equal(wr[pre], cr[pre]) and np.array_equal(wg[pre], cg[pre])):
        raise ValueError("preboundary scores differ")
    methods = {}
    hits = {}
    ledgers = {}
    for label, change in (("hybrid", True), ("risk", False)):
        for name, r, g in (("continuous", wr, wg), ("cold", cr, cg)):
            k = label + "_" + name
            issue = warning.queue(
                ids, day, ties, r, g, slots, horizon=H, change_share=change
            )
            methods[k], hits[k] = receipt(
                ids, day, issue, y, lead, target_events, events, slots, B
            )
            ledgers[k] = issue
        a, c = ledgers[label + "_continuous"], ledgers[label + "_cold"]
        if not np.array_equal(a[day[a] < B], c[day[c] < B]):
            raise ValueError("preboundary issue or state mismatch")
    paired = {}
    for label in ("hybrid", "risk"):
        delta = hits[label + "_continuous"].astype(int) - hits[label + "_cold"]
        paired[label] = {
            "gained": int((delta > 0).sum()),
            "lost": int((delta < 0).sum()),
            "paired95": np.quantile(
                np.random.default_rng(22)
                .choice(delta, (4000, len(delta)), replace=True)
                .mean(1),
                [0.025, 0.975],
            ).tolist()
            if len(delta)
            else None,
        }
    changed = (wr != cr) | (wg != cg)
    return {
        "rows": len(d["day"]),
        "all_panel_events": len(events),
        "target_events": len(target_events),
        "target_eligible": int(np.isin(target_events, np.unique(ids[y == 1])).sum()),
        "origin_labels": [int((y == i).sum()) for i in (-1, 0, 1)],
        "fixed_slots_per_day": slots.tolist(),
        "changed_scores_by_day": np.bincount(
            day[changed], minlength=d["days"]
        ).tolist(),
        "methods": methods,
        "paired": paired,
        "source_members": [
            {k: m[k] for k in ("member", "compressed_sha256", "rows", "zip_crc32")}
            for m in d["manifest"]
        ],
    }, ledgers


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=("freeze", "evaluate"), required=True)
    ap.add_argument("--receipts", required=True, type=Path)
    ap.add_argument("--historical-freeze", required=True, type=Path)
    ap.add_argument("--train-cache", type=Path)
    ap.add_argument("--evaluation-cache", type=Path)
    ap.add_argument("--expected-freeze")
    ap.add_argument("--private-ledgers", type=Path)
    args = ap.parse_args()
    args.receipts.mkdir(parents=True, exist_ok=True)
    if fit.sha(args.historical_freeze) != HISTORY:
        raise ValueError("historical freeze mismatch")
    frozen = {
        "expected_refit_hgb_sha256": BASELINE,
        "fit": "2025-01-01..20",
        "pre_roll": "2026-06-07..09",
        "evaluation": "2026-06-10..23",
        "horizon_days": H,
        "quota_per_1000_issue_origins": QUOTA,
        "primary": "hybrid_continuous minus hybrid_cold",
        "secondary": "risk_continuous minus risk_cold",
        "alarm_state": "never reset at boundary",
        "source_sha256": {
            Path(x.__file__).name: fit.sha(Path(x.__file__))
            for x in (fit, old, xx, warning)
        }
        | {Path(__file__).name: fit.sha(Path(__file__))},
    }
    fr = args.receipts / "freeze.json"
    if args.phase == "freeze":
        old.write_exact(fr, frozen)
        print("FROZEN", fit.sha(fr), flush=True)
        return
    if (
        not args.expected_freeze
        or fit.sha(fr) != args.expected_freeze
        or json.loads(fr.read_text()) != frozen
    ):
        raise RuntimeError("outside freeze identity mismatch")
    manifest = json.loads(args.historical_freeze.read_text())
    d = old.panel(args.train_cache, "train")
    if [r["compressed_sha256"] for r in d["manifest"]] != [
        r["compressed_sha256"] for r in manifest["sources"]["train"]
    ]:
        raise ValueError("January source mismatch")
    m = xx.hgb(d)
    del d
    if hashlib.sha256(pickle.dumps(m, protocol=5)).hexdigest() != BASELINE:
        raise ValueError("original HGB refit mismatch")
    print("EXACT EXPECTED MODEL REPRODUCED", flush=True)
    d = panel(args.evaluation_cache)
    out, ledgers = evaluate(d, m)
    out["freeze_sha256"] = args.expected_freeze
    out["model_identity_verified"] = BASELINE
    old.write_exact(args.receipts / "q2.json", out)
    if args.private_ledgers:
        args.private_ledgers.mkdir(parents=True, exist_ok=True)
        for k, v in ledgers.items():
            np.save(args.private_ledgers / (k + ".npy"), v)
    print(json.dumps(out["methods"], indent=2), flush=True)


if __name__ == "__main__":
    main()
