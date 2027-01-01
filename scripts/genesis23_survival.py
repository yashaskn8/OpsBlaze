"""Longitudinal sampled-risk-set discrete survival forecast; research only.

All hazard features originate on the issue day. Training follows a dated
observed risk period only until a gap/censor or the first failure. No June
2026 history enters either fitting or evaluation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pickle
import time
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from scipy.special import expit
from sklearn.ensemble import HistGradientBoostingClassifier

from scripts import genesis18_backblaze_alerts as al
from scripts import genesis18_backblaze_fit as fit
from scripts import genesis19_backblaze_trial as old
from scripts import genesis20_forecast as xx
from scripts import genesis20_warning_queue as warning
from scripts import genesis21_forecast as xxi
from scripts import genesis22_forecast_continuous as xxii
from scripts.genesis19_backblaze_state import state_features

H = 3
B = 7
NEG = 0.025
LEGACY = "b8c81667bec39e5052dbaeeaf60ebd38bfc131c80574629cba358fae78eb0a22"
HISTORY = "2574962246a80f11247cba8521891f55163f51a2e1c6629492c9ca4ed6d520c6"
TRAIN = ("january", "november", "december", "february")


def panel(cache):
    q = 2
    first = date.fromisoformat("2026-04-01")
    ds = [(first + timedelta(i)).isoformat() for i in range(21)]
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


def periods(d, *, sampling=NEG, seed=2301):
    """Actual consecutive observation risk sets including partial follow-up."""
    ids, first, _ = fit._index(d)
    day = d["day"]
    failures = np.flatnonzero(d["failure"] == 1)
    when = np.full(len(first), 32767, np.int16)
    np.minimum.at(when, ids[failures], day[failures])
    row = np.flatnonzero(day < when[ids]).astype(np.int32)
    rng = np.random.default_rng(seed)
    parts = []
    counts = []
    for k in range(1, H + 1):
        end = np.minimum(row + k, len(day) - 1)
        valid = (
            (row + k < len(day))
            & (ids[end] == ids[row])
            & (day[end] == day[row] + k)
            & (day[end] <= when[ids[row]])
        )
        at = row[valid]
        due = end[valid]
        positive = day[due] == when[ids[at]]
        take = positive | (rng.random(len(at)) < sampling)
        parts.append(
            (
                at[take],
                np.full(np.count_nonzero(take), k, np.int8),
                positive[take].astype(np.int8),
            )
        )
        counts.append(
            {
                "hazard_day": k,
                "observed_periods": len(at),
                "observed_failures": int(positive.sum()),
                "selected_negative_periods": int((take & ~positive).sum()),
            }
        )
    return tuple(np.concatenate([p[i] for p in parts]) for i in range(3)), counts


def covariates(d, rows):
    # Remove historical panel-entry age/growth features (columns 49/50).
    x = fit.features(d, rows)
    return np.column_stack((x[:, :49], state_features(d, rows))).astype(np.float32)


def training_block(d, seed):
    (rows, offset, labels), counts = periods(d, seed=seed)
    x = np.empty((len(rows), 79), np.float32)
    for start in range(0, len(rows), 32768):
        end = min(len(rows), start + 32768)
        x[start:end, :78] = covariates(d, rows[start:end])
        x[start:end, 78] = offset[start:end]
    return x, labels, counts


def corrected_cumulative(sample_hazards, negative_fraction=NEG):
    """Recover rankable 3-day risk via corrected conditional hazard product."""
    p = np.asarray(sample_hazards, dtype=np.float64)
    if (
        p.ndim != 2
        or p.shape[1] != H
        or np.any(~np.isfinite(p))
        or np.any((p < 0) | (p > 1))
        or not 0 < negative_fraction <= 1
    ):
        raise ValueError("invalid sample hazard")
    # Positive inclusion 1; negative inclusion NEG, so true odds = sample odds*NEG.
    h = (p * negative_fraction) / (1 - p + p * negative_fraction)
    return -np.expm1(np.log1p(-np.minimum(h, 1 - np.finfo(float).eps)).sum(axis=1))


def scores(d, pop, baseline, model):
    rows = pop["rows"]
    p0 = np.empty(len(rows), np.float32)
    g = np.empty_like(p0)
    risk = np.empty_like(p0)
    for start in range(0, len(rows), 32768):
        stop = min(len(rows), start + 32768)
        r = rows[start:stop]
        x = fit.features(d, r)
        p = baseline.predict_proba(x)[:, 1].clip(1e-7, 1 - 1e-7)
        p0[start:stop] = expit(np.log(p / (1 - p)) + np.log(0.2)).astype(np.float32)
        g[start:stop] = x[:, 46] + 0.5 * x[:, 47]
        z = np.empty((len(r), 79), np.float32)
        z[:, :78] = np.column_stack((x[:, :49], state_features(d, r)))
        hazards = np.empty((len(r), H))
        for k in range(1, H + 1):
            z[:, 78] = k
            hazards[:, k - 1] = model.predict_proba(z)[:, 1]
        risk[start:stop] = corrected_cumulative(hazards)
    return p0, g, risk


def strict_cohort(d):
    """Preserve observed failure targets; reject false negatives from clipped end-of-array lookahead."""
    pop = fit.cohort(d, H)
    y = pop["target"].copy()
    y[(y == 0) & (pop["rows"] + H >= len(d["day"]))] = -1
    return pop | {"target": y}


def measure(d, baseline, model, threshold):
    pop = strict_cohort(d)
    rows = pop["rows"]
    ids_all = fit._index(d)[0]
    ids = ids_all[rows]
    day = d["day"][rows]
    y = pop["target"]
    lead = pop["lead"]
    events = ids_all[pop["events"]]
    target = events[d["day"][pop["events"]] >= B]
    ties = np.array(
        [
            int.from_bytes(hashlib.sha256(s.encode()).digest()[:8], "big")
            for s in d["serials"]
        ],
        np.uint64,
    )
    if len(np.unique(ties)) != len(ties):
        raise ValueError("tie key collision")
    ties = ties[d["sn"][rows]]
    p, g, r = scores(d, pop, baseline, model)
    legacy = al.starts(p > threshold, ids, day, H)
    matched = np.bincount(day[legacy], minlength=d["days"])
    fixed = (np.bincount(day, minlength=d["days"]) * 0.5 / 1000).astype(int)
    methods = {}
    hits = {}
    ledgers = {}
    methods["legacy"], hits["legacy"] = xxii.receipt(
        ids, day, legacy, y, lead, target, events, matched, B
    )
    ledgers["legacy"] = legacy
    for label, slots in (("matched", matched), ("fixed", fixed)):
        for name, risk, hy in (
            ("risk", p, False),
            ("hybrid", p, True),
            ("survival", r, False),
        ):
            k = label + "_" + name
            issue = warning.queue(
                ids, day, ties, risk, g, slots, horizon=H, change_share=hy
            )
            methods[k], hits[k] = xxii.receipt(
                ids, day, issue, y, lead, target, events, slots, B
            )
            ledgers[k] = issue
    paired = {}
    for schedule, base in (
        ("matched", "hybrid"),
        ("matched", "risk"),
        ("fixed", "hybrid"),
        ("fixed", "risk"),
    ):
        delta = hits[schedule + "_survival"].astype(int) - hits[schedule + "_" + base]
        paired[schedule + "_survival_minus_" + base] = {
            "gained": int((delta > 0).sum()),
            "lost": int((delta < 0).sum()),
            "paired95": np.quantile(
                np.random.default_rng(23)
                .choice(delta, (4000, len(delta)), replace=True)
                .mean(1),
                [0.025, 0.975],
            ).tolist()
            if len(delta)
            else None,
        }
    return {
        "rows": len(d["day"]),
        "all_panel_events": len(events),
        "target_events": len(target),
        "target_eligible": int(np.isin(target, np.unique(ids[y == 1])).sum()),
        "origin_labels": [int((y == i).sum()) for i in (-1, 0, 1)],
        "slots": {"matched": matched.tolist(), "fixed": fixed.tolist()},
        "methods": methods,
        "paired": paired,
        "source_members": [
            {k: m[k] for k in ("member", "compressed_sha256", "rows", "zip_crc32")}
            for m in d["manifest"]
        ],
    }, ledgers


def main():
    ap = argparse.ArgumentParser()
    for key in (
        "january_cache",
        "november_cache",
        "december_cache",
        "february_cache",
        "historical_freeze",
        "prior_receipts",
        "receipts",
        "gate",
        "evaluation_cache",
        "private_ledgers",
    ):
        ap.add_argument("--" + key.replace("_", "-"), type=Path, required=True)
    args = ap.parse_args()
    args.receipts.mkdir(parents=True, exist_ok=True)
    if args.gate.exists():
        raise RuntimeError("refusing stale evaluator gate")
    if fit.sha(args.historical_freeze) != HISTORY:
        raise ValueError("calibration identity")
    legacy = json.loads(args.historical_freeze.read_text())
    buffers = []
    targets = []
    source = {}
    receipts = {}
    for i, name in enumerate(TRAIN):
        cache = getattr(args, name + "_cache")
        d = old.panel(cache, "train") if name == "january" else xxi.panel(cache, name)
        prior = (
            legacy["sources"]["train"]
            if name == "january"
            else json.loads((args.prior_receipts / (name + ".json")).read_text())[
                "source_members"
            ]
        )
        if [m["compressed_sha256"] for m in d["manifest"]] != [
            m["compressed_sha256"] for m in prior
        ]:
            raise ValueError("historical training member mismatch")
        source[name] = [
            {k: m[k] for k in ("member", "compressed_sha256", "rows", "zip_crc32")}
            for m in d["manifest"]
        ]
        if name == "january":
            baseline = xx.hgb(d)
            if hashlib.sha256(pickle.dumps(baseline, protocol=5)).hexdigest() != LEGACY:
                raise ValueError("original HGB refit mismatch")
            print("EXACT HGB REPRODUCED", flush=True)
        x, y, record = training_block(d, 2301 + i)
        del d
        buffers.append(x)
        targets.append(y)
        receipts[name] = record
        print(name, len(y), int(y.sum()), flush=True)
    x = np.concatenate(buffers)
    y = np.concatenate(targets)
    del buffers, targets
    candidate = HistGradientBoostingClassifier(
        max_depth=5,
        max_iter=120,
        learning_rate=0.065,
        l2_regularization=5,
        random_state=23,
    ).fit(x, y)
    del x, y
    frozen = {
        "legacy": LEGACY,
        "fit_sha256": hashlib.sha256(pickle.dumps(candidate, protocol=5)).hexdigest(),
        "method": "sampled discrete hazard k1..3; exact observed risk periods; sample odds correction, survival product",
        "negative_sampling_fraction": NEG,
        "features": "49 frozen base columns + 29 bounded trailing state + hazard day",
        "train_sources": source,
        "training_risk_sets": receipts,
        "pre_roll": "2026-04-01..07",
        "evaluation": "2026-04-08..21",
        "primary": "matched_survival versus matched_hybrid",
        "all_preroll_issues_charged": True,
        "threshold": legacy["cuts"]["hgb"]["thresholds"]["1.0"],
        "source_sha256": {
            Path(x.__file__).name: fit.sha(Path(x.__file__))
            for x in (fit, al, old, xx, warning, xxi, xxii)
        }
        | {
            Path(__file__).name: fit.sha(Path(__file__)),
            "genesis19_backblaze_state.py": fit.sha(
                Path(state_features.__code__.co_filename)
            ),
        },
    }
    fr = args.receipts / "freeze.json"
    old.write_exact(fr, frozen)
    digest = fit.sha(fr)
    print("FROZEN WAITING FOR EVALUATOR", digest, flush=True)
    for _ in range(150):
        if args.gate.is_file():
            break
        time.sleep(2)
    if not args.gate.is_file() or args.gate.read_text().strip() != digest:
        raise RuntimeError(
            "no matching independent evaluator gate; did not open final cohort"
        )
    d = panel(args.evaluation_cache)
    out, ledgers = measure(d, baseline, candidate, frozen["threshold"])
    out["freeze_sha256"] = digest
    old.write_exact(args.receipts / "april.json", out)
    args.private_ledgers.mkdir(exist_ok=True, parents=True)
    for k, v in ledgers.items():
        np.save(args.private_ledgers / (k + ".npy"), v)
    print(json.dumps(out["methods"], indent=2), flush=True)


if __name__ == "__main__":
    main()
