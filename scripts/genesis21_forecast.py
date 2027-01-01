"""Predeclared model-conditional forecast comparison; never accepts test-label parameters."""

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

from scripts import genesis18_backblaze_alerts as al
from scripts import genesis18_backblaze_fit as fit
from scripts import genesis19_backblaze_trial as old
from scripts import genesis20_forecast as xx
from scripts import genesis20_warning_queue as warning
from scripts import genesis21_backblaze_conditional as cond

H = 3
PHASES = {
    "november": ("2025-11-17", 4),
    "december": ("2025-12-18", 4),
    "february": ("2026-02-10", 1),
}
BASE_SHA = "2574962246a80f11247cba8521891f55163f51a2e1c6629492c9ca4ed6d520c6"


def panel(cache, phase):
    start, q = PHASES[phase]
    first = date.fromisoformat(start)
    ds = [(first + timedelta(i)).isoformat() for i in range(14)]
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


def score(d, pop, m, table):
    rows = pop["rows"]
    a = np.empty(len(rows))
    b = np.empty(len(rows))
    g = np.empty(len(rows))
    lookup = cond.mapping(table, d)
    for start in range(0, len(rows), 32768):
        sl = slice(start, start + 32768)
        r = rows[sl]
        x = fit.features(d, r)
        p = m.predict_proba(x)[:, 1].clip(1e-7, 1 - 1e-7)
        a[sl] = np.log(p / (1 - p)) + np.log(0.2)
        b[sl] = cond.log_score(table, d, r, lookup)
        g[sl] = x[:, 46] + 0.5 * x[:, 47]
    return a, b, g


def evaluate(d, m, table, threshold):
    pop = fit.cohort(d, H)
    r = pop["rows"]
    ids_all = fit._index(d)[0]
    ids = ids_all[r]
    day = d["day"][r]
    y = pop["target"]
    lead = pop["lead"]
    events = ids_all[pop["events"]]
    ties = np.array(
        [
            int.from_bytes(hashlib.sha256(s.encode()).digest()[:8], "big")
            for s in d["serials"]
        ],
        np.uint64,
    )
    if len(np.unique(ties)) != len(ties):
        raise ValueError("ties not unique")
    ties = ties[d["sn"][r]]
    a, b, g = score(d, pop, m, table)
    p32 = expit(a).astype(np.float32)
    legacy = al.starts(p32 > threshold, ids, day, H)
    matched = np.bincount(day[legacy], minlength=d["days"])
    fixed = (np.bincount(day, minlength=d["days"]) * 0.5 / 1000).astype(int)
    out = {}
    hits = {}
    ledgers = {}
    out["legacy"], hits["legacy"] = warning.assess(ids, legacy, y, lead, events)
    ledgers["legacy"] = legacy
    for label, slots in (("matched", matched), ("fixed", fixed)):
        for kind, risk, hy in (
            ("risk", p32, False),
            ("oldhybrid", p32, True),
            ("pooled", b, False),
            ("blend", 0.5 * (a + b), False),
        ):
            key = label + "_" + kind
            issue = warning.queue(
                ids, day, ties, risk, g, slots, horizon=H, change_share=hy
            )
            if not np.array_equal(np.bincount(day[issue], minlength=d["days"]), slots):
                raise RuntimeError("unmatched warning count")
            out[key], hits[key] = warning.assess(ids, issue, y, lead, events)
            ledgers[key] = issue
    paired = {}
    for akey, bkey in (
        ("matched_blend", "matched_oldhybrid"),
        ("matched_blend", "matched_risk"),
        ("matched_pooled", "matched_oldhybrid"),
        ("fixed_blend", "fixed_risk"),
    ):
        delta = hits[akey].astype(int) - hits[bkey]
        paired[akey + "_minus_" + bkey] = {
            "gained": int((delta > 0).sum()),
            "lost": int((delta < 0).sum()),
            "paired95": np.quantile(
                np.random.default_rng(21)
                .choice(delta, (4000, len(delta)), replace=True)
                .mean(1),
                [0.025, 0.975],
            ).tolist()
            if len(delta)
            else None,
        }
    return {
        "first_failures": len(events),
        "eligible_failures": len(np.unique(ids[y == 1])),
        "origins_by_label": [int((y == i).sum()) for i in (-1, 0, 1)],
        "rows": len(d["day"]),
        "slots": {"matched": matched.tolist(), "fixed": fixed.tolist()},
        "methods": out,
        "paired": paired,
        "source_members": [
            {k: m[k] for k in ("member", "compressed_sha256", "rows", "zip_crc32")}
            for m in d["manifest"]
        ],
    }, ledgers


def main():
    ap = argparse.ArgumentParser()
    for key in ("train_cache", "historical_freeze", "receipts"):
        ap.add_argument("--" + key.replace("_", "-"), required=True, type=Path)
    ap.add_argument("--phase", choices=("freeze", "exposed", "february"), required=True)
    ap.add_argument("--november-cache", type=Path)
    ap.add_argument("--december-cache", type=Path)
    ap.add_argument("--february-cache", type=Path)
    ap.add_argument("--expected-freeze")
    ap.add_argument("--private-ledgers", type=Path)
    args = ap.parse_args()
    args.receipts.mkdir(parents=True, exist_ok=True)
    history = json.loads(args.historical_freeze.read_text())
    if fit.sha(args.historical_freeze) != BASE_SHA:
        raise ValueError("calibration mismatch")
    d = old.panel(args.train_cache, "train")
    if [r["compressed_sha256"] for r in d["manifest"]] != [
        r["compressed_sha256"] for r in history["sources"]["train"]
    ]:
        raise ValueError("January mismatch")
    m = xx.hgb(d)
    t = cond.fit_table(d)
    del d
    original = hashlib.sha256(pickle.dumps(m, protocol=5)).hexdigest()
    if original != "b8c81667bec39e5052dbaeeaf60ebd38bfc131c80574629cba358fae78eb0a22":
        raise ValueError("original model not reproduced")
    receipt = {
        "hgb": original,
        "conditional": t.digest(),
        "candidate": "0.5 frozen HGB logodds + 0.5 event-balanced conditional logrank",
        "secondary": "conditional only",
        "train": "2025-01-01..20",
        "calibration": "frozen May2025 legacy threshold only; new policies exactly slot-limited",
        "threshold": history["cuts"]["hgb"]["thresholds"]["1.0"],
        "february": "2026-02-10..23",
        "source": {
            Path(x.__file__).name: fit.sha(Path(x.__file__))
            for x in (cond, fit, al, old, xx, warning)
        }
        | {Path(__file__).name: fit.sha(Path(__file__))},
    }
    fr = args.receipts / "freeze.json"
    if args.phase in ("freeze", "exposed"):
        old.write_exact(fr, receipt)
        print("FROZEN", fit.sha(fr), flush=True)
    if args.phase == "freeze":
        return
    if args.phase == "february" and (
        not args.expected_freeze
        or fit.sha(fr) != args.expected_freeze
        or json.loads(fr.read_text()) != receipt
    ):
        raise RuntimeError("outside model/policy freeze mismatch")
    phases = ("november", "december") if args.phase == "exposed" else ("february",)
    for name in phases:
        d = panel(getattr(args, name + "_cache"), name)
        out, ledgers = evaluate(d, m, t, receipt["threshold"])
        out.update(
            phase=name, freeze_sha256=fit.sha(fr), historical_exposed=name != "february"
        )
        old.write_exact(args.receipts / (name + ".json"), out)
        if args.private_ledgers:
            args.private_ledgers.mkdir(parents=True, exist_ok=True)
            for k, v in ledgers.items():
                np.save(args.private_ledgers / (name + "_" + k + ".npy"), v)
        print(
            name,
            [(k, r["unique_hits"], r["issued"]) for k, r in out["methods"].items()],
            out["paired"],
            flush=True,
        )
        del d, out, ledgers


if __name__ == "__main__":
    main()
