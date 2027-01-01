"""Exact-model execution helper; historical serial-disjoint subset only.

Keep fitted prediction behavior, three-day warning queue and denominator
unchanged. Use only label-independent predefined serial partition when full
native history scoring cannot complete within the engineering budget.
"""

import argparse
import hashlib
import json
import pickle
from pathlib import Path
from time import perf_counter

import numpy as np

from scripts.genesis_forecast_landmark import (
    DEV,
    B,
    H,
    corrected_binary,
    fit,
    holdout_serial,
    prior,
    recorded_risk,
    survival,
    warning,
    xxii,
)


def subset_evaluate(d, models, work):
    if work.exists():
        raise ValueError("refusing overwrite of partial scoring ledger")
    work.mkdir(parents=True)
    pop = survival.strict_cohort(d)
    group = holdout_serial(d)
    all_rows = pop["rows"]
    take = group[d["sn"][all_rows]]
    rows = all_rows[take]
    ids_all = fit._index(d)[0]
    ids = ids_all[rows]
    day = d["day"][rows]
    y, lead = pop["target"][take], pop["lead"][take]
    event = pop["events"]
    event = event[group[d["sn"][event]]]
    all_ev = ids_all[event]
    target = all_ev[d["day"][event] >= B]
    digest = np.array(
        [
            int.from_bytes(hashlib.sha256(s.encode()).digest()[:8], "big")
            for s in d["serials"]
        ],
        np.uint64,
    )
    if len(np.unique(digest)) != len(digest):
        raise ValueError("tie collision")
    ties = digest[d["sn"][rows]]
    baseline = np.lib.format.open_memmap(
        work / "survival.npy", mode="w+", dtype=np.float32, shape=(len(rows),)
    )
    direct = np.lib.format.open_memmap(
        work / "direct.npy", mode="w+", dtype=np.float32, shape=(len(rows),)
    )
    adjusted = np.lib.format.open_memmap(
        work / "ascertained.npy", mode="w+", dtype=np.float32, shape=(len(rows),)
    )
    for a in range(0, len(rows), 32768):
        b = min(len(rows), a + 32768)
        z = survival.covariates(d, rows[a:b])
        x = np.column_stack((z, np.ones(len(z), np.float32)))
        base, _ = prior.common_tree_hazards(models["survival"], x)
        baseline[a:b] = survival.corrected_cumulative(base)
        p = corrected_binary(models["direct"].predict_proba(z)[:, 1])
        q = corrected_binary(models["unknown"].predict_proba(z)[:, 1])
        direct[a:b] = p
        adjusted[a:b] = recorded_risk(p, q)
        if b == len(rows) or (a // 32768) % 4 == 0:
            baseline.flush()
            direct.flush()
            adjusted.flush()
            (work / "progress.json").write_text(
                json.dumps({"scored": b, "total": len(rows)}) + "\n"
            )
            print("SCORED", b, "/", len(rows), flush=True)
    slots = (np.bincount(day, minlength=d["days"]) * 0.5 / 1000).astype(int)
    methods = {}
    hits = {}
    for name, score in (
        ("survival", baseline),
        ("direct", direct),
        ("ascertained", adjusted),
    ):
        issued = warning.queue(
            ids,
            day,
            ties,
            score,
            np.zeros_like(score),
            slots,
            horizon=H,
            change_share=False,
        )
        rec, hit = xxii.receipt(ids, day, issued, y, lead, target, all_ev, slots, B)
        methods[name] = rec
        hits[name] = hit
    return {
        "scope": "fixed predeclared serial-disjoint historical subset only",
        "origin_counts": [int((y == k).sum()) for k in (-1, 0, 1)],
        "target_events": len(target),
        "slots": slots.tolist(),
        "methods": methods,
        "paired": {
            m: {
                "gained": int((v & ~hits["survival"]).sum()),
                "lost": int((~v & hits["survival"]).sum()),
            }
            for m, v in hits.items()
            if m != "survival"
        },
    }


def main():
    from scripts.genesis34_compact_panel import load

    ap = argparse.ArgumentParser()
    ap.add_argument("--compact", type=Path, required=True)
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--block", choices=DEV, required=True)
    ap.add_argument("--manifest", type=Path, required=True)
    args = ap.parse_args()
    model_receipt = json.loads((args.work / "fit-receipt.json").read_text())
    parity = json.loads((args.work / "execution-parity.json").read_text())
    if (
        not parity["enabled"]
        or not parity["hazard_values_bitwise_equal"]
        or not parity["float32_risk_bitwise_equal"]
    ):
        raise ValueError("exact execution parity required")
    models = {}
    for name, meta in model_receipt["models"].items():
        p = args.work / (name + "-development.pkl")
        if fit.sha(p) != meta["sha256"]:
            raise ValueError("frozen model mismatch")
        models[name] = pickle.loads(p.read_bytes())
    path = args.compact / args.block
    record = json.loads((path / "complete.json").read_text())
    if any(
        fit.sha(path / (k + ".npy")) != v for k, v in record["field_hashes"].items()
    ):
        raise ValueError("compact historical cache hash mismatch")
    d = load(path)
    manifest = json.loads(args.manifest.read_text())
    if [r["compressed_sha256"] for r in d["manifest"]] != [
        r["compressed_sha256"] for r in manifest["train_sources"][args.block]
    ]:
        raise ValueError("historical source mismatch")
    t = perf_counter()
    result = subset_evaluate(d, models, args.work / (args.block + "-subset-ledger"))
    result["seconds"] = perf_counter() - t
    (args.work / (args.block + "-subset-receipt.json")).write_text(
        json.dumps(result, indent=2) + "\n"
    )
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
