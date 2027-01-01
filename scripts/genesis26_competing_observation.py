"""First-observation interruption competing-risk trial; research only.

Observed continuity is a separate hazard, never a physical failure label.
Dates outside administrative follow-up are not gaps.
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
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import average_precision_score

from scripts import genesis18_backblaze_fit as fit
from scripts import genesis19_backblaze_trial as old
from scripts import genesis20_warning_queue as warning
from scripts import genesis21_forecast as xxi
from scripts import genesis22_forecast_continuous as xxii
from scripts import genesis23_survival as xxiii
from scripts import genesis24_model_hazard as xxiv

B = 7
H = 3
NEG = 0.025
QUOTA = 0.5
BASE_SHA = "b9ab95475fc321d1bc3f1ebeedc0ec0f672283c1a92ff00cdeb7070336258e11"
PRIOR_SHA = "5b9ea799ad70dd60dfce903804931ca9c323977142ad8885d240a832dbe6e178"
TRAIN = ("january", "november", "december", "february")
GAP_PARAMS = dict(
    max_depth=4, max_iter=80, learning_rate=0.07, l2_regularization=5, random_state=26
)


def panel(cache):
    q = 1
    first = date.fromisoformat("2026-03-04")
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


def first_failures(d):
    ids, first, _ = fit._index(d)
    day = d["day"]
    when = np.full(len(first), 32767, np.int16)
    fail = np.flatnonzero(d["failure"] == 1)
    np.minimum.at(when, ids[fail], day[fail])
    return ids, when


def observation_periods(d, sampling=NEG, seed=2601):
    """At-risk periods until first observed failure, gap or administrative end."""
    ids, when = first_failures(d)
    day = d["day"]
    r = np.flatnonzero(day < when[ids]).astype(np.int32)
    alive = np.ones(len(r), bool)
    rng = np.random.default_rng(seed)
    parts = []
    counts = []
    for k in range(1, H + 1):
        eligible = alive & (day[r] + k < d["days"])
        at = r[eligible]
        end = np.minimum(at + k, len(day) - 1)
        present = (
            (at + k < len(day)) & (ids[end] == ids[at]) & (day[end] == day[at] + k)
        )
        observed_failure = present & (day[end] == when[ids[at]])
        gap = ~present
        take = gap | (rng.random(len(at)) < sampling)
        parts.append(
            (
                at[take],
                np.full(np.count_nonzero(take), k, np.int8),
                gap[take].astype(np.int8),
            )
        )
        counts.append(
            {
                "offset": k,
                "risk_periods": len(at),
                "first_gap": int(gap.sum()),
                "observed_failure": int(observed_failure.sum()),
                "observed_no_failure": int((present & ~observed_failure).sum()),
                "selected_observed": int((take & present).sum()),
            }
        )
        # Do not regard panel end as a missing observation.
        alive[~eligible] = False
        alive[np.flatnonzero(eligible)] = present & ~observed_failure
    return tuple(np.concatenate([q[i] for q in parts]) for i in range(3)), counts


def observed_gap_truth(d, rows):
    """Independent endpoint: first gap before observed first failure or H."""
    ids, when = first_failures(d)
    day = d["day"]
    r = np.asarray(rows, dtype=np.int64)
    if np.any(day[r] + H >= d["days"]) or np.any(day[r] >= when[ids[r]]):
        raise ValueError("gap evaluation requires proper pre-event fully dated horizon")
    alive = np.ones(len(r), bool)
    gap = np.zeros(len(r), bool)
    for k in range(1, H + 1):
        end = np.minimum(r + k, len(day) - 1)
        present = (r + k < len(day)) & (ids[end] == ids[r]) & (day[end] == day[r] + k)
        failure = present & (day[end] == when[ids[r]])
        gap |= alive & ~present
        alive &= present & ~failure
    return gap


def sampled_hazard(p, neg=NEG):
    p = np.asarray(p, np.float64)
    if (
        p.ndim != 2
        or p.shape[1] != H
        or not np.isfinite(p).all()
        or np.any((p < 0) | (p > 1))
        or not 0 < neg <= 1
    ):
        raise ValueError("invalid sampled hazard")
    return p * neg / (1 - p + p * neg)


def incidence(failure, gap):
    """Conditional gap precedes conditional failure on observed endpoints."""
    f = np.asarray(failure, np.float64)
    g = np.asarray(gap, np.float64)
    if (
        f.shape != g.shape
        or f.ndim != 2
        or f.shape[1] != H
        or not np.isfinite(f).all()
        or not np.isfinite(g).all()
        or np.any((f < 0) | (f > 1) | (g < 0) | (g > 1))
    ):
        raise ValueError("invalid conditional hazards")
    s = np.ones(len(f))
    hit = np.zeros(len(f))
    leave = np.zeros(len(f))
    for k in range(H):
        leave += s * g[:, k]
        hit += s * (1 - g[:, k]) * f[:, k]
        s *= (1 - g[:, k]) * (1 - f[:, k])
    if not np.allclose(hit + leave + s, 1, rtol=1e-13, atol=1e-13):
        raise ValueError("competing risk mass not conserved")
    return hit, leave, s


def gap_training(d, seed):
    (r, k, y), meta = observation_periods(d, seed=seed)
    x = np.empty((len(r), 79), np.float32)
    for i in range(0, len(r), 32768):
        j = min(len(r), i + 32768)
        x[i:j, :78] = xxiii.covariates(d, r[i:j])
        x[i:j, 78] = k[i:j]
    # Show missing-path positives in the original observed-failure endpoint.
    pop = xxiii.strict_cohort(d)
    positive = pop["rows"][pop["target"] == 1]
    gaps = observed_gap_truth(d, positive)
    audit = {
        "positive_origins": len(positive),
        "dated_failure_with_prior_gap": int(gaps.sum()),
        "continuous_dated_failure_origins": int((~gaps).sum()),
        "unresolved_origins": int((pop["target"] < 0).sum()),
    }
    return x, y, meta, audit


def fit_both(cache, prior):
    aa = []
    ab = []
    ga = []
    gb = []
    sources = {}
    risk_record = {}
    gap_record = {}
    audits = {}
    for i, name in enumerate(TRAIN):
        d = old.panel(cache, "train") if name == "january" else xxi.panel(cache, name)
        history = prior["train_sources"][name]
        if [m["compressed_sha256"] for m in d["manifest"]] != [
            m["compressed_sha256"] for m in history
        ]:
            raise ValueError("historical source mismatch")
        x, y, counts = xxiii.training_block(d, 2301 + i)
        if counts != prior["training_risk_sets"][name]:
            raise ValueError("historical risk-set mismatch")
        q, z, meta, audit = gap_training(d, 2601 + i)
        aa.append(x)
        ab.append(y)
        ga.append(q)
        gb.append(z)
        sources[name] = history
        risk_record[name] = counts
        gap_record[name] = meta
        audits[name] = audit
        print(
            name,
            "failure sampled",
            len(y),
            int(y.sum()),
            "gap sampled",
            len(z),
            int(z.sum()),
            audit,
            flush=True,
        )
        del d, x, y, q, z
    x = np.concatenate(aa)
    y = np.concatenate(ab)
    del aa, ab
    baseline = HistGradientBoostingClassifier(**xxiv.PARAMS).fit(x, y)
    if hashlib.sha256(pickle.dumps(baseline, protocol=5)).hexdigest() != BASE_SHA:
        raise ValueError("prior strong baseline mismatch")
    sample = np.random.default_rng(26021).choice(len(x), 4096, replace=False)
    p = xxiv.qualify_optimizer(baseline, x[sample])
    del x, y
    print("EXACT SURVIVAL BASELINE", BASE_SHA, p, flush=True)
    q = np.concatenate(ga)
    z = np.concatenate(gb)
    del ga, gb
    model = HistGradientBoostingClassifier(**GAP_PARAMS).fit(q, z)
    sample = np.random.default_rng(26022).choice(len(q), 4096, replace=False)
    p2 = xxiv.qualify_optimizer(model, q[sample])
    del q, z
    return (
        baseline,
        model,
        sources,
        risk_record,
        gap_record,
        audits,
        {"failure": p, "gap": p2},
    )


def hazard(model, x, qualified):
    return (
        xxiv.common_tree_hazards(model, x)[0]
        if qualified
        else xxiv.native_hazards(model, x)
    )


def evaluate(d, base, gap_model, parity):
    pop = xxiii.strict_cohort(d)
    rows = pop["rows"]
    allids = fit._index(d)[0]
    ids = allids[rows]
    day = d["day"][rows]
    y = pop["target"]
    lead = pop["lead"]
    eps = allids[pop["events"]]
    target = eps[d["day"][pop["events"]] >= B]
    ties = np.array(
        [
            int.from_bytes(hashlib.sha256(s.encode()).digest()[:8], "big")
            for s in d["serials"]
        ],
        np.uint64,
    )
    if len(np.unique(ties)) != len(ties):
        raise ValueError("tie collision")
    ties = ties[d["sn"][rows]]
    orig = np.empty(len(rows), np.float32)
    risk = np.empty_like(orig)
    drop = np.empty_like(orig)
    for i in range(0, len(rows), 32768):
        j = min(len(rows), i + 32768)
        at = rows[i:j]
        x = np.empty((len(at), 79), np.float32)
        x[:, :78] = xxiii.covariates(d, at)
        x[:, 78] = 1
        f = hazard(base, x, parity["failure"]["enabled"])
        g = hazard(gap_model, x, parity["gap"]["enabled"])
        orig[i:j] = xxiii.corrected_cumulative(f).astype(np.float32)
        hit, leave, _ = incidence(sampled_hazard(f), sampled_hazard(g))
        risk[i:j] = hit.astype(np.float32)
        drop[i:j] = leave.astype(np.float32)
        if i % (16 * 32768) == 0:
            print("ORIGINS SCORED", j, "/", len(rows), flush=True)
    truth = observed_gap_truth(d, rows)
    if not np.array_equal((y < 0), truth & (y != 1)):
        raise ValueError("gap and strict forecast endpoint disagree")
    rate = float(truth.mean())
    bs = float(np.mean((drop - truth) ** 2))
    diagnostics = {
        "any_first_gap_origins": int(truth.sum()),
        "dated_positive_despite_first_gap": int((truth & (y == 1)).sum()),
        "continuous_dated_positive": int((~truth & (y == 1)).sum()),
        "gap_average_precision": float(average_precision_score(truth, drop))
        if truth.any()
        else None,
        "gap_base_rate": rate,
        "gap_brier": bs,
        "constant_rate_brier": rate * (1 - rate),
        "gap_mean_prediction": float(drop.mean()),
    }
    slots = (np.bincount(day, minlength=d["days"]) * QUOTA / 1000).astype(int)
    methods = {}
    hits = {}
    ledgers = {}
    for label, score in (("survival_baseline", orig), ("competing_observation", risk)):
        issue = warning.queue(
            ids,
            day,
            ties,
            score,
            np.zeros_like(score),
            slots,
            horizon=H,
            change_share=False,
        )
        methods[label], hits[label] = xxii.receipt(
            ids, day, issue, y, lead, target, eps, slots, B
        )
        methods[label]["actual_first_gap_issues"] = int(truth[issue].sum())
        methods[label]["mean_predicted_first_gap"] = (
            float(drop[issue].mean()) if len(issue) else None
        )
        ledgers[label] = issue
    delta = hits["competing_observation"].astype(int) - hits["survival_baseline"]
    return {
        "rows": len(d["day"]),
        "all_panel_events": len(eps),
        "target_events": len(target),
        "target_eligible": int(np.isin(target, np.unique(ids[y == 1])).sum()),
        "origin_labels": [int((y == k).sum()) for k in (-1, 0, 1)],
        "slots": slots.tolist(),
        "gap_diagnostics": diagnostics,
        "methods": methods,
        "paired": {
            "gained": int((delta > 0).sum()),
            "lost": int((delta < 0).sum()),
            "paired95": np.quantile(
                np.random.default_rng(26)
                .choice(delta, (4000, len(delta)), replace=True)
                .mean(1),
                [0.025, 0.975],
            ).tolist()
            if len(delta)
            else None,
        },
        "source_members": [
            {k: r[k] for k in ("member", "compressed_sha256", "rows", "zip_crc32")}
            for r in d["manifest"]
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
    ):
        ap.add_argument("--" + key.replace("_", "-"), type=Path, required=True)
    args = ap.parse_args()
    args.receipts.mkdir(parents=True, exist_ok=True)
    if args.gate.exists():
        raise RuntimeError("stale evaluator gate")
    if fit.sha(args.historical_freeze) != PRIOR_SHA:
        raise ValueError("prior survival identity")
    prior = json.loads(args.historical_freeze.read_text())
    start = time.perf_counter()
    base, model, source, risksets, gapsets, audits, parity = fit_both(
        args.historical_cache, prior
    )
    freeze = {
        "baseline": BASE_SHA,
        "gap_model": hashlib.sha256(pickle.dumps(model, protocol=5)).hexdigest(),
        "method": "conditional observed failure hazard + conditional first observation-gap hazard cumulative incidence",
        "train_sources": source,
        "failure_risk_sets": risksets,
        "gap_risk_sets": gapsets,
        "historical_gap_audit": audits,
        "gap_model_parameters": GAP_PARAMS,
        "negative_sampling": NEG,
        "pre_roll": "2026-03-04..10",
        "evaluation": "2026-03-11..20",
        "scope": "fresh March after all training before already-exposed later months; Q4 not published",
        "fixed_daily_slots_per_1000": QUOTA,
        "primary": "competing_observation versus exact survival_baseline",
        "optimizer_parity": parity,
        "fit_wall_seconds": time.perf_counter() - start,
        "source_sha256": {
            Path(x.__file__).name: fit.sha(Path(x.__file__))
            for x in (fit, old, warning, xxi, xxii, xxiii, xxiv)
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
        raise RuntimeError("no exact evaluator gate; March not opened")
    t = time.perf_counter()
    d = panel(args.evaluation_cache)
    out, ledgers = evaluate(d, base, model, parity)
    out["freeze_sha256"] = digest
    out["eval_wall_seconds"] = time.perf_counter() - t
    old.write_exact(args.receipts / "march.json", out)
    args.private_ledgers.mkdir(exist_ok=True, parents=True)
    for k, v in ledgers.items():
        np.save(args.private_ledgers / (k + ".npy"), v)
    print(
        json.dumps(out["methods"], indent=2),
        out["paired"],
        out["gap_diagnostics"],
        flush=True,
    )


if __name__ == "__main__":
    main()
