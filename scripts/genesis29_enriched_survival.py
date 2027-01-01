"""Expanded physical telemetry survival evidence; offline research only."""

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
import sklearn
from sklearn.ensemble import HistGradientBoostingClassifier

from scripts import genesis18_backblaze_fit as fit
from scripts import genesis19_backblaze_trial as old
from scripts import genesis20_warning_queue as warning
from scripts import genesis22_forecast_continuous as xxii
from scripts import genesis23_survival as xxiii
from scripts import genesis24_model_hazard as xxiv
from scripts import genesis29_enriched_acquire as acquire

EXTRA = acquire.EXTRA
N_RAW = len(acquire.RAW_IDS)
B = 7
H = 3
QUOTA = 0.5
BASE_SHA = "b9ab95475fc321d1bc3f1ebeedc0ec0f672283c1a92ff00cdeb7070336258e11"
PRIOR_SHA = "5b9ea799ad70dd60dfce903804931ca9c323977142ad8885d240a832dbe6e178"
TRAIN = {
    "january": ("2025-01-01", 20, 1),
    "november": ("2025-11-17", 14, 4),
    "december": ("2025-12-18", 14, 4),
    "february": ("2026-02-10", 14, 1),
}
EXTRA_DIM = len(EXTRA) * 8


def panel(cache, first_date, n, q):
    first = date.fromisoformat(first_date)
    ds = [(first + timedelta(i)).isoformat() for i in range(n)]
    url = f"https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data/data_Q{q}_{first.year}.zip"
    req = [
        "date",
        "serial_number",
        "model",
        "capacity_gb",
        "failure",
        *fit.SMART_COLS,
        *EXTRA,
    ]
    tables = []
    manifest = []
    for day in ds:
        p = cache / (day + ".parquet")
        m = json.loads((cache / (day + ".json")).read_text())
        if (
            m["url"] != url
            or m.get("extra_schema") != list(EXTRA)
            or Path(m["member"]).name != day + ".csv"
            or fit.sha(p) != m["parquet_sha256"]
        ):
            raise ValueError("source mismatch")
        t = pq.read_table(p, columns=req, use_threads=False)
        acquire.validate_member_rows(t, day, capacity="capacity_gb")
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
    extra = np.empty((len(day), len(EXTRA)), np.float32)
    for i, k in enumerate(EXTRA):
        extra[:, i] = t[k].to_numpy()[ix]
    return {
        "extra": extra,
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


def units(a):
    """Vendor measurements are observations: log raw, scale normalized without thresholds."""
    x = np.maximum(a, 0).astype(np.float32, copy=True)
    x[:, :N_RAW] = np.log1p(x[:, :N_RAW])
    x[:, N_RAW:] /= 100
    return x


def extra_features(d, rows):
    """Eight values per added channel: levels, missing, lag/available pairs, own extrema/exposure."""
    v = d["extra"]
    r = np.asarray(rows, dtype=np.int64)
    raw = v[r]
    present = raw >= 0
    cur = units(raw)
    ids, first, keys = fit._index(d)
    start = first[ids[r]]
    changes = []
    valids = []
    for lag in (1, 3):
        sought = keys[r] - lag
        other = np.searchsorted(keys, sought)
        okay = (keys[other] == sought) & (other >= start)
        p = v[other]
        valid = okay[:, None] & present & (p >= 0)
        changes.append(np.where(valid, cur - units(p), 0))
        valids.append(valid.astype(np.float32))
    low = cur.copy()
    high = cur.copy()
    exposure = np.zeros_like(cur)
    alive = present.copy()
    sn, model, day = (d[k] for k in ("sn", "model", "day"))
    for lag in range(1, 8):
        a = np.maximum(r - lag, 0)
        b = np.maximum(r - lag + 1, 0)
        contiguous = (
            (r >= lag)
            & (sn[a] == sn[b])
            & (model[a] == model[b])
            & (day[b] == day[a] + 1)
        )
        before, after = v[a], v[b]
        alive &= contiguous[:, None] & (before >= 0) & (after >= 0)
        q = units(before)
        low = np.where(alive, np.minimum(low, q), low)
        high = np.where(alive, np.maximum(high, q), high)
        exposure += alive
    # Raw counters may reset; do not infer physical degradation from either direction.
    excursion = cur - low
    excursion[:, N_RAW:] = high[:, N_RAW:] - cur[:, N_RAW:]
    return np.stack(
        (
            cur,
            (~present).astype(np.float32),
            changes[0],
            valids[0],
            changes[1],
            valids[1],
            excursion,
            exposure,
        ),
        axis=2,
    ).reshape(len(r), EXTRA_DIM)


def native_split(y, random_state=23):
    """Mirror sklearn1.8 HGB's implicit stratified validation indices."""
    from sklearn.model_selection import train_test_split

    if sklearn.__version__ != "1.8.0" or len(y) <= 11112:
        raise ValueError("explicit split qualification scope")
    seed = np.random.RandomState(random_state).randint(
        np.iinfo(np.uint32).max, dtype="u8"
    )
    return train_test_split(
        np.arange(len(y), dtype=np.int64), test_size=0.1, stratify=y, random_state=seed
    )


def matrix_checkpoint(cache, prior, work):
    """Preallocate disk-backed float64 candidate and compact float32 baseline."""
    work.mkdir(parents=True, exist_ok=True)
    manifest = work / "matrices.json"
    paths = {k: work / (k + ".npy") for k in ("base", "rich", "labels")}
    if manifest.exists():
        record = json.loads(manifest.read_text())
        if record["source_sha256"] != fit.sha(Path(__file__)) or any(
            fit.sha(paths[k]) != v for k, v in record["matrix_sha256"].items()
        ):
            raise ValueError("private matrix checkpoint mismatch")
        return paths, record
    if any(q.exists() for q in paths.values()):
        raise RuntimeError(
            "partial private matrix checkpoint; preserve and use new path"
        )
    n = sum(
        int(q["observed_failures"]) + int(q["selected_negative_periods"])
        for p in prior["training_risk_sets"].values()
        for q in p
    )
    base = np.lib.format.open_memmap(
        paths["base"], mode="w+", dtype=np.float32, shape=(n, 79)
    )
    rich = np.lib.format.open_memmap(
        paths["rich"], mode="w+", dtype=np.float64, shape=(n, 79 + EXTRA_DIM)
    )
    labels = np.lib.format.open_memmap(
        paths["labels"], mode="w+", dtype=np.int8, shape=(n,)
    )
    source = {}
    projections = {}
    risksets = {}
    coverage = {}
    pos = 0
    for i, (name, dates) in enumerate(TRAIN.items()):
        previous = prior["train_sources"][name]
        required = [Path(m["member"]).stem for m in previous]
        for attempt in range(300):
            pending = [
                day
                for day in required
                if not (cache / (day + ".json")).is_file()
                or not (cache / (day + ".parquet")).is_file()
            ]
            if not pending:
                break
            if attempt == 0 or attempt % 30 == 0:
                print(
                    "WAITING FOR HISTORICAL PROJECTION", name, len(pending), flush=True
                )
            time.sleep(2)
        if pending:
            raise RuntimeError("historical projection checkpoint incomplete: " + name)
        d = panel(cache, *dates)
        if [m["compressed_sha256"] for m in d["manifest"]] != [
            m["compressed_sha256"] for m in previous
        ]:
            raise ValueError("historical source mismatch")
        (rows, k, y), counts = xxiii.periods(d, seed=2301 + i)
        if counts != prior["training_risk_sets"][name]:
            raise ValueError("old sampled risk-set mismatch")
        all_present = np.zeros(len(EXTRA), np.int64)
        pos_present = np.zeros_like(all_present)
        lag_present = np.zeros_like(all_present)
        for a in range(0, len(rows), 32768):
            b = min(len(rows), a + 32768)
            r = rows[a:b]
            x = np.empty((len(r), 79), np.float32)
            x[:, :78] = xxiii.covariates(d, r)
            x[:, 78] = k[a:b]
            z = extra_features(d, r)
            dst = slice(pos + a, pos + b)
            base[dst] = x
            rich[dst, :79] = x
            rich[dst, 79:] = z
            labels[dst] = y[a:b]
            block = z.reshape(len(z), len(EXTRA), 8)
            all_present += (block[:, :, 1] == 0).sum(0)
            pos_present += (block[y[a:b] == 1, :, 1] == 0).sum(0)
            lag_present += (block[:, :, 3] > 0).sum(0)
        pos += len(y)
        source[name] = previous
        projections[name] = [
            {
                k: m[k]
                for k in (
                    "member",
                    "compressed_sha256",
                    "parquet_sha256",
                    "rows",
                    "extra_schema",
                )
            }
            for m in d["manifest"]
        ]
        risksets[name] = counts
        coverage[name] = {
            "rows": len(y),
            "extra_present": all_present.tolist(),
            "positive_extra_present": pos_present.tolist(),
            "any_observed_lag1": lag_present.tolist(),
        }
        print(name, len(y), int(y.sum()), "mapped", pos, "/", n, flush=True)
        base.flush()
        rich.flush()
        labels.flush()
        del d, rows, k, y, block, x, z
    if pos != n:
        raise ValueError("matrix extent mismatch")
    base.flush()
    rich.flush()
    labels.flush()
    del base, rich, labels
    record = {
        "source_sha256": fit.sha(Path(__file__)),
        "source": source,
        "projections": projections,
        "risksets": risksets,
        "coverage": coverage,
        "matrix_sha256": {k: fit.sha(v) for k, v in paths.items()},
    }
    old.write_exact(manifest, record)
    print("PRIVATE DISK MATRIX CHECKPOINT", fit.sha(manifest), flush=True)
    return paths, record


def fit_pair(cache, prior, work):
    paths, record = matrix_checkpoint(cache, prior, work)
    x = np.load(paths["base"], mmap_mode="r", allow_pickle=False)
    y = np.load(paths["labels"], mmap_mode="r", allow_pickle=False)
    baseline = HistGradientBoostingClassifier(**xxiv.PARAMS).fit(
        np.asarray(x), np.asarray(y)
    )
    digest = hashlib.sha256(pickle.dumps(baseline, protocol=5)).hexdigest()
    if digest != BASE_SHA:
        raise ValueError("strong baseline exact model mismatch: " + digest)
    sample = np.random.default_rng(2901).choice(len(x), 4096, replace=False)
    p = xxiv.qualify_optimizer(baseline, x[sample])
    print("EXACT STRONG BASELINE", digest, p, flush=True)
    del x
    full = np.load(paths["rich"], mmap_mode="r", allow_pickle=False)
    tr, va = native_split(np.asarray(y))
    split_paths = {k: work / (k + ".npy") for k in ("train_split", "validation_split")}
    split_manifest = work / "split.json"
    indices_sha = hashlib.sha256(tr.tobytes() + va.tobytes()).hexdigest()
    if split_manifest.exists():
        saved = json.loads(split_manifest.read_text())
        if saved["indices_sha256"] != indices_sha or any(
            fit.sha(split_paths[k]) != v for k, v in saved["split_sha256"].items()
        ):
            raise ValueError("private split checkpoint mismatch")
    else:
        if any(v.exists() for v in split_paths.values()):
            raise RuntimeError("partial split checkpoint; preserve")
        for key, ix in (("train_split", tr), ("validation_split", va)):
            dest = np.lib.format.open_memmap(
                split_paths[key],
                mode="w+",
                dtype=np.float64,
                shape=(len(ix), full.shape[1]),
            )
            for start in range(0, len(ix), 32768):
                end = min(len(ix), start + 32768)
                dest[start:end] = full[ix[start:end]]
            dest.flush()
            del dest
        saved = {
            "indices_sha256": indices_sha,
            "split_sha256": {k: fit.sha(v) for k, v in split_paths.items()},
            "training_rows": len(tr),
            "validation_rows": len(va),
            "method": "exact native sklearn1.8 implicit stratification indices; explicit disk-backed train/validation",
        }
        old.write_exact(split_manifest, saved)
    sample_rich = np.asarray(full[sample]).copy()
    del full
    train = np.load(split_paths["train_split"], mmap_mode="r", allow_pickle=False)
    val = np.load(split_paths["validation_split"], mmap_mode="r", allow_pickle=False)
    print("DISK-BACKED EXPLICIT EXACT VALIDATION SPLIT", len(tr), len(va), flush=True)
    candidate = HistGradientBoostingClassifier(**xxiv.PARAMS).fit(
        np.asarray(train), y[tr], X_val=np.asarray(val), y_val=y[va]
    )
    del train, val, y, tr, va
    p2 = xxiv.qualify_optimizer(candidate, sample_rich)
    return (
        baseline,
        candidate,
        record["source"],
        record["projections"],
        record["risksets"],
        record["coverage"],
        {"baseline": p, "enriched": p2},
        saved,
    )


def evaluate(d, base, rich, parity):
    pop = xxiii.strict_cohort(d)
    rows = pop["rows"]
    ids_all = fit._index(d)[0]
    ids = ids_all[rows]
    day = d["day"][rows]
    y = pop["target"]
    lead = pop["lead"]
    eps = ids_all[pop["events"]]
    target = eps[d["day"][pop["events"]] >= B]
    tie = np.array(
        [
            int.from_bytes(hashlib.sha256(s.encode()).digest()[:8], "big")
            for s in d["serials"]
        ],
        np.uint64,
    )
    if len(np.unique(tie)) != len(tie):
        raise ValueError("tie key collision")
    tie = tie[d["sn"][rows]]
    a = np.empty(len(rows), np.float32)
    b = np.empty_like(a)
    extra_avail = np.zeros(len(EXTRA), np.int64)
    positive_avail = np.zeros_like(extra_avail)
    for i in range(0, len(rows), 32768):
        j = min(len(rows), i + 32768)
        r = rows[i:j]
        x = np.empty((len(r), 79), np.float32)
        x[:, :78] = xxiii.covariates(d, r)
        x[:, 78] = 1
        extra = extra_features(d, r)
        a[i:j] = xxiv.forecast(base, x, parity["baseline"]["enabled"])
        b[i:j] = xxiv.forecast(
            rich, np.column_stack((x, extra)), parity["enriched"]["enabled"]
        )
        observed = extra.reshape(len(r), len(EXTRA), 8)[:, :, 1] == 0
        extra_avail += observed.sum(0)
        positive_avail += observed[y[i:j] == 1].sum(0)
        if i % (32768 * 16) == 0:
            print("ORIGINS SCORED", j, "/", len(rows), flush=True)
    slots = (np.bincount(day, minlength=d["days"]) * QUOTA / 1000).astype(int)
    methods = {}
    hits = {}
    ledgers = {}
    for label, risk in (("survival_baseline", a), ("enriched_survival", b)):
        issue = warning.queue(
            ids,
            day,
            tie,
            risk,
            np.zeros_like(risk),
            slots,
            horizon=H,
            change_share=False,
        )
        methods[label], hits[label] = xxii.receipt(
            ids, day, issue, y, lead, target, eps, slots, B
        )
        ledgers[label] = issue
    delta = hits["enriched_survival"].astype(int) - hits["survival_baseline"]
    return {
        "rows": len(d["day"]),
        "all_panel_events": len(eps),
        "target_events": len(target),
        "target_eligible": int(np.isin(target, np.unique(ids[y == 1])).sum()),
        "origin_labels": [int((y == k).sum()) for k in (-1, 0, 1)],
        "slots": slots.tolist(),
        "methods": methods,
        "paired": {
            "gained": int((delta > 0).sum()),
            "lost": int((delta < 0).sum()),
            "paired95": np.quantile(
                np.random.default_rng(29)
                .choice(delta, (4000, len(delta)), replace=True)
                .mean(1),
                [0.025, 0.975],
            ).tolist()
            if len(delta)
            else None,
        },
        "extra_coverage": {
            "channels": list(EXTRA),
            "all_eligible_observed": extra_avail.tolist(),
            "known_positive_observed": positive_avail.tolist(),
        },
        "source_members": [
            {k: m[k] for k in ("member", "compressed_sha256", "rows", "zip_crc32")}
            for m in d["manifest"]
        ],
    }, ledgers


def main():
    ap = argparse.ArgumentParser()
    for key in (
        "historical_cache",
        "historical_freeze",
        "receipts",
        "gate",
        "evaluation_cache",
        "private_ledgers",
        "matrix_cache",
    ):
        ap.add_argument("--" + key.replace("_", "-"), type=Path, required=True)
    args = ap.parse_args()
    args.receipts.mkdir(parents=True, exist_ok=True)
    if args.gate.exists():
        raise RuntimeError("stale evaluator gate")
    if fit.sha(args.historical_freeze) != PRIOR_SHA:
        raise ValueError("prior freeze identity")
    prior = json.loads(args.historical_freeze.read_text())
    t = time.perf_counter()
    base, rich, source, projections, risksets, coverage, parity, allocation = fit_pair(
        args.historical_cache, prior, args.matrix_cache
    )
    freeze = {
        "baseline": BASE_SHA,
        "candidate": hashlib.sha256(pickle.dumps(rich, protocol=5)).hexdigest(),
        "mechanism": "same exact conditional hazard risk set and complexity; actual additional raw+normalized source evidence",
        "extra_channels": list(EXTRA),
        "extra_features_per_channel": 8,
        "train_sources": source,
        "private_projection_receipts": projections,
        "risksets": risksets,
        "older_extra_coverage": coverage,
        "pre_roll": "2026-07-04..10",
        "evaluation": "2026-07-11..20",
        "primary": "enriched survival vs exact prior survival, fixed actual 0.5 issues per 1000 origins",
        "parity": parity,
        "private_allocation_receipt": allocation,
        "fit_wall_seconds": time.perf_counter() - t,
        "versions": {
            "numpy": np.__version__,
            "pyarrow": pa.__version__,
            "sklearn": sklearn.__version__,
        },
        "source_sha256": {
            Path(x.__file__).name: fit.sha(Path(x.__file__))
            for x in (fit, old, warning, xxii, xxiii, xxiv, acquire)
        }
        | {Path(__file__).name: fit.sha(Path(__file__))},
    }
    fr = args.receipts / "freeze.json"
    old.write_exact(fr, freeze)
    digest = fit.sha(fr)
    print("FROZEN WAITING FOR EVALUATOR", digest, parity, flush=True)
    for _ in range(150):
        if args.gate.is_file():
            break
        time.sleep(2)
    if not args.gate.is_file() or args.gate.read_text().strip() != digest:
        raise RuntimeError("no exact evaluator gate; July not opened")
    t = time.perf_counter()
    d = panel(args.evaluation_cache, "2026-07-04", 17, 3)
    out, ledgers = evaluate(d, base, rich, parity)
    out["freeze_sha256"] = digest
    out["eval_wall_seconds"] = time.perf_counter() - t
    old.write_exact(args.receipts / "july.json", out)
    args.private_ledgers.mkdir(exist_ok=True, parents=True)
    for k, v in ledgers.items():
        np.save(args.private_ledgers / (k + ".npy"), v)
    print(json.dumps(out["methods"], indent=2), out["paired"], flush=True)


if __name__ == "__main__":
    main()
