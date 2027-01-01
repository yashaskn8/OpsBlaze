"""Event-balanced, paired degradation ranking. Research only."""

from __future__ import annotations

import argparse
import hashlib
import json
import pickle
import time
from datetime import date, timedelta
from pathlib import Path
from dataclasses import dataclass

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import sklearn
from scipy.special import expit
from sklearn.ensemble import HistGradientBoostingClassifier

from scripts import genesis18_backblaze_fit as fit
from scripts import genesis19_backblaze_trial as old
from scripts import genesis20_warning_queue as warning
from scripts import genesis21_forecast as xxi
from scripts import genesis22_forecast_continuous as xxii
from scripts import genesis23_survival as xxiii
from scripts import genesis24_model_hazard as xxiv

B = 7
H = 3
QUOTA = 0.5
CHANNELS = (0, 3, 4, 8, 9, 10)
CONVENTIONAL = (0, 3, 8, 9)
PAIRS = 16
HIDDEN = 32
STEPS = 800
L2 = 0.005
BASE_SHA = "b9ab95475fc321d1bc3f1ebeedc0ec0f672283c1a92ff00cdeb7070336258e11"
PRIOR_SHA = "5b9ea799ad70dd60dfce903804931ca9c323977142ad8885d240a832dbe6e178"
TRAIN = ("january", "november", "december", "february")


def panel(cache):
    q = 3
    first = date.fromisoformat("2026-09-04")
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


def degradation(d, rows):
    """Bounded causal observed trajectories, no identity or inferred cause input."""
    raw, sn, md, day = (d[k] for k in ("raw", "sn", "model", "day"))
    r = np.asarray(rows, dtype=np.int64)
    cur = raw[r[:, None], CHANNELS]
    present = cur >= 0
    loglevel = np.log1p(np.maximum(cur, 0))
    live = np.ones_like(present)
    recent_exp = np.zeros_like(cur)
    recent = np.zeros_like(cur)
    earlier_exp = np.zeros_like(cur)
    earlier_sum = np.zeros_like(cur)
    count = np.zeros_like(cur)
    last = np.zeros_like(cur)
    onset = np.zeros_like(cur)
    reset = np.zeros_like(cur)
    for lag in range(1, 8):
        a = np.maximum(r - lag, 0)
        b = np.maximum(r - lag + 1, 0)
        contiguous = (
            (r >= lag) & (sn[a] == sn[b]) & (md[a] == md[b]) & (day[b] - day[a] == 1)
        )
        before = raw[a[:, None], CHANNELS]
        after = raw[b[:, None], CHANNELS]
        live &= contiguous[:, None] & (before >= 0) & (after >= 0)
        down = live & (after < before)
        reset = np.maximum(reset, down)
        live &= ~down
        positive = live & (after > before)
        growth = np.where(
            positive,
            np.log1p(np.maximum(after, 0)) - np.log1p(np.maximum(before, 0)),
            0,
        )
        last = np.where(positive & (last == 0), lag, last)
        count += positive
        if lag == 1:
            recent_exp = live.astype(np.float32)
            recent = growth
            onset = (positive & (before == 0)).astype(np.float32)
        else:
            w = np.float32(2 ** (-(lag - 2) / 3))
            earlier_exp += w * live
            earlier_sum += w * growth
    earlier = earlier_sum / np.maximum(earlier_exp, 1e-6)
    accel = np.where((recent_exp > 0) & (earlier_exp > 0), recent - earlier, 0)
    static = (cur > 0) & ((recent_exp + earlier_exp) > 0) & (count == 0)
    channels = np.stack(
        (
            loglevel,
            (~present).astype(np.float32),
            recent_exp,
            recent,
            earlier_exp,
            earlier,
            accel,
            count,
            last,
            onset,
            reset,
            static.astype(np.float32),
        ),
        axis=2,
    ).reshape(len(r), -1)
    # Cross-channel co-activation is descriptive telemetry, not verified fault origin.
    common = np.column_stack(
        (
            (count > 0).sum(1),
            (recent > 0).sum(1),
            onset.sum(1),
            static.sum(1),
            (~present).sum(1),
            reset.sum(1),
            recent.max(1),
            recent.sum(1),
            np.maximum(accel, 0).sum(1),
            earlier.max(1),
        )
    )
    age = raw[r, 1]
    temp = raw[r, 7]
    temp_ok = (temp > 0) & (temp < 110)
    prior = np.maximum(r - 1, 0)
    previous = raw[prior, 7]
    tp = (
        (r > 0)
        & (sn[prior] == sn[r])
        & (md[prior] == md[r])
        & (day[r] - day[prior] == 1)
        & temp_ok
        & (previous > 0)
        & (previous < 110)
    )
    context = np.column_stack(
        (
            np.log1p(np.maximum(age, 0)),
            age < 0,
            np.where(temp_ok, temp, 0),
            ~temp_ok,
            np.where(tp, temp - previous, 0),
            tp,
            np.log1p(np.maximum(d["cap"][r], 0)),
        )
    )
    return np.column_stack((channels, common, context)).astype(np.float32)


def hard_pools(d, negatives):
    """Fixed training-only high static/active conventional error negative pools."""
    raw = d["raw"]
    r = negatives.astype(np.int64, copy=False)
    values = raw[r[:, None], CONVENTIONAL]
    level = np.log1p(np.maximum(values, 0)).sum(1)
    prev = np.maximum(r - 1, 0)
    p = raw[prev[:, None], CONVENTIONAL]
    valid = (
        (r > 0)
        & (d["sn"][prev] == d["sn"][r])
        & (d["model"][prev] == d["model"][r])
        & (d["day"][r] - d["day"][prev] == 1)
    )
    delta = np.where(
        valid[:, None] & (p >= 0) & (values >= 0),
        np.maximum(np.log1p(np.maximum(values, 0)) - np.log1p(np.maximum(p, 0)), 0),
        0,
    ).sum(1)
    n = min(len(r), max(64, min(2048, int(0.005 * len(r)))))
    if n == 0:
        return r, r

    def greatest(score):
        # Stable cutoff with row-index tie breaks; never use test or actor identity.
        kth = np.partition(score, len(score) - n)[len(score) - n]
        idx = np.flatnonzero(score >= kth)
        take = idx[np.lexsort((r[idx], -score[idx]))[:n]]
        return r[take]

    return greatest(level), greatest(2 * delta + 0.25 * level)


def paired_training(d, seed):
    """Same-date positives vs actual verified-negative origins; one vote per failure."""
    pop = xxiii.strict_cohort(d)
    rows = pop["rows"]
    y = pop["target"]
    positive = rows[y == 1]
    neg = rows[y == 0]
    if not len(positive) or not len(neg):
        raise ValueError("both risk classes required")
    day = d["day"]
    ids = fit._index(d)[0]
    counts = np.bincount(ids[positive], minlength=len(fit._index(d)[1]))
    rng = np.random.default_rng(seed)
    positives = []
    negatives = []
    weights = []
    for t in np.unique(day[positive]):
        a = positive[day[positive] == t]
        b = neg[day[neg] == t]
        if not len(b):
            raise ValueError("positive date lacks verified controls")
        level, active = hard_pools(d, b)
        draw = np.column_stack(
            (
                rng.choice(b, (len(a), 8), replace=True),
                rng.choice(level, (len(a), 4), replace=True),
                rng.choice(active, (len(a), 4), replace=True),
            )
        )
        positives.extend(np.repeat(a, PAIRS))
        negatives.extend(draw.ravel())
        weights.extend(np.repeat(1 / counts[ids[a]], PAIRS))
    pos = np.asarray(positives, np.int64)
    neg = np.asarray(negatives, np.int64)
    w = np.asarray(weights, np.float32)

    def features(r):
        unique, ix = np.unique(r, return_inverse=True)
        return degradation(d, unique)[ix]

    return (
        features(pos),
        features(neg),
        w,
        {
            "pairs": len(pos),
            "positive_origins": len(positive),
            "unique_positive_events": int(np.count_nonzero(counts)),
            "verified_negative_origins": len(rows[y == 0]),
            "censored_origins": int((y < 0).sum()),
            "negative_unique_selected": len(np.unique(neg)),
        },
    )


@dataclass
class Ranker:
    mean: np.ndarray
    std: np.ndarray
    matrix: np.ndarray
    bias: np.ndarray
    coeff: np.ndarray

    def normalize(self, x):
        return np.clip((x - self.mean) / self.std, -8, 8)

    def predict(self, x):
        return (
            np.tanh(self.normalize(x) @ self.matrix + self.bias) @ self.coeff
        ).astype(np.float32)

    def digest(self):
        h = hashlib.sha256()
        for a in (self.mean, self.std, self.matrix, self.bias, self.coeff):
            h.update(np.asarray(a.shape, dtype="<i8").tobytes())
            h.update(np.asarray(a, dtype="<f4").tobytes())
        return h.hexdigest()


def gradients(p, n, w, params, l2=L2):
    a, b, c = params
    hp = np.tanh(p @ a + b)
    hn = np.tanh(n @ a + b)
    delta = (hp - hn) @ c
    norm = w / max(float(w.sum()), 1e-12)
    g = -expit(-delta) * norm
    dp = (g[:, None] * c) * (1 - hp * hp)
    dn = -(g[:, None] * c) * (1 - hn * hn)
    loss = float(
        np.dot(norm, np.logaddexp(0, -delta))
        + 0.5 * l2 * (np.sum(a * a) + np.sum(c * c))
    )
    return loss, [
        p.T @ dp + n.T @ dn + l2 * a,
        dp.sum(0) + dn.sum(0),
        (hp - hn).T @ g + l2 * c,
    ]


def train_ranker(p, n, w, steps=STEPS):
    mean = ((p.mean(0, dtype=np.float64) + n.mean(0, dtype=np.float64)) * 0.5).astype(
        np.float32
    )
    variance = (
        np.mean((p - mean) ** 2, axis=0, dtype=np.float64)
        + np.mean((n - mean) ** 2, axis=0, dtype=np.float64)
    ) * 0.5
    std = np.maximum(0.05, np.sqrt(variance)).astype(np.float32)
    p = np.clip((p - mean) / std, -8, 8).astype(np.float32)
    n = np.clip((n - mean) / std, -8, 8).astype(np.float32)
    rng = np.random.default_rng(25025)
    a = (rng.standard_normal((p.shape[1], HIDDEN)) * np.sqrt(1 / p.shape[1])).astype(
        np.float32
    )
    b = np.zeros(HIDDEN, np.float32)
    c = (rng.standard_normal(HIDDEN) * 0.05).astype(np.float32)
    params = [a, b, c]
    m = [np.zeros_like(q) for q in params]
    v = [np.zeros_like(q) for q in params]
    initial = gradients(p, n, w, params)[0]
    for t in range(1, steps + 1):
        ix = rng.integers(0, len(p), 256)
        _, g = gradients(p[ix], n[ix], w[ix], params)
        for j, par in enumerate(params):
            m[j] = 0.9 * m[j] + 0.1 * g[j]
            v[j] = 0.999 * v[j] + 0.001 * g[j] * g[j]
            par -= (
                0.0025 * (m[j] / (1 - 0.9**t)) / (np.sqrt(v[j] / (1 - 0.999**t)) + 1e-8)
            )
    final = gradients(p, n, w, params)[0]
    return Ranker(mean, std, a, b, c), {
        "steps": steps,
        "initial_pair_loss": initial,
        "final_pair_loss": final,
        "fitted_pair_ordering": float(
            np.average((np.tanh(p @ a + b) @ c) > (np.tanh(n @ a + b) @ c), weights=w)
        ),
    }


def fit_both(cache, prior):
    xx = []
    yy = []
    pairp = []
    pairn = []
    pairw = []
    source = {}
    ledger = {}
    pair_meta = {}
    for i, name in enumerate(TRAIN):
        d = old.panel(cache, "train") if name == "january" else xxi.panel(cache, name)
        saved = prior["train_sources"][name]
        if [m["compressed_sha256"] for m in d["manifest"]] != [
            m["compressed_sha256"] for m in saved
        ]:
            raise ValueError("historical source mismatch")
        x, y, counts = xxiii.training_block(d, 2301 + i)
        if counts != prior["training_risk_sets"][name]:
            raise ValueError("historical survival risk-set mismatch")
        a, b, w, meta = paired_training(d, 2501 + i)
        xx.append(x)
        yy.append(y)
        pairp.append(a)
        pairn.append(b)
        pairw.append(w)
        source[name] = saved
        ledger[name] = counts
        pair_meta[name] = meta
        print(name, len(y), int(y.sum()), meta, flush=True)
        del d, x, y, a, b, w
    x = np.concatenate(xx)
    y = np.concatenate(yy)
    del xx, yy
    base = HistGradientBoostingClassifier(**xxiv.PARAMS).fit(x, y)
    digest = hashlib.sha256(pickle.dumps(base, protocol=5)).hexdigest()
    if digest != BASE_SHA:
        raise ValueError("prior survival baseline mismatch")
    sample = np.random.default_rng(2502).choice(len(x), 4096, replace=False)
    parity = xxiv.qualify_optimizer(base, x[sample])
    del x, y
    print("EXACT SURVIVAL BASELINE", digest, parity, flush=True)
    p = np.concatenate(pairp)
    n = np.concatenate(pairn)
    w = np.concatenate(pairw)
    del pairp, pairn, pairw
    ranker, meta = train_ranker(p, n, w)
    return base, ranker, source, ledger, pair_meta, meta, parity


def evaluate(d, base, model, parity):
    pop = xxiii.strict_cohort(d)
    rows = pop["rows"]
    ids_all = fit._index(d)[0]
    ids = ids_all[rows]
    day = d["day"][rows]
    y = pop["target"]
    lead = pop["lead"]
    events = ids_all[pop["events"]]
    target = events[d["day"][pop["events"]] >= B]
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
    for i in range(0, len(rows), 32768):
        j = min(len(rows), i + 32768)
        at = rows[i:j]
        x = np.empty((len(at), 79), np.float32)
        x[:, :78] = xxiii.covariates(d, at)
        x[:, 78] = 1
        a[i:j] = xxiv.forecast(base, x, parity["enabled"])
        b[i:j] = model.predict(degradation(d, at))
        if i % (32768 * 16) == 0:
            print("ORIGINS SCORED", j, "/", len(rows), flush=True)
    slots = (np.bincount(day, minlength=d["days"]) * QUOTA / 1000).astype(int)
    methods = {}
    hits = {}
    ledgers = {}
    for label, risk in (("survival_baseline", a), ("paired_degradation", b)):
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
            ids, day, issue, y, lead, target, events, slots, B
        )
        ledgers[label] = issue
    delta = hits["paired_degradation"].astype(int) - hits["survival_baseline"]
    return {
        "rows": len(d["day"]),
        "all_panel_events": len(events),
        "target_events": len(target),
        "target_eligible": int(np.isin(target, np.unique(ids[y == 1])).sum()),
        "origin_labels": [int((y == k).sum()) for k in (-1, 0, 1)],
        "slots": slots.tolist(),
        "methods": methods,
        "paired": {
            "gained": int((delta > 0).sum()),
            "lost": int((delta < 0).sum()),
            "paired95": np.quantile(
                np.random.default_rng(25)
                .choice(delta, (4000, len(delta)), replace=True)
                .mean(1),
                [0.025, 0.975],
            ).tolist()
            if len(delta)
            else None,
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
    ):
        ap.add_argument("--" + key.replace("_", "-"), type=Path, required=True)
    args = ap.parse_args()
    args.receipts.mkdir(parents=True, exist_ok=True)
    if args.gate.exists():
        raise ValueError("stale evaluator gate")
    if fit.sha(args.historical_freeze) != PRIOR_SHA:
        raise ValueError("prior survival identity")
    prior = json.loads(args.historical_freeze.read_text())
    start = time.perf_counter()
    base, model, source, ledger, pairs, meta, parity = fit_both(
        args.historical_cache, prior
    )
    freeze = {
        "baseline": BASE_SHA,
        "ranker": model.digest(),
        "method": "event-balanced same-date pairwise ranking, 8 random+4 level+4 active verified negative controls",
        "train_sources": source,
        "training_risk_sets": ledger,
        "pairs": pairs,
        "pair_fit": meta,
        "pre_roll": "2026-09-04..10",
        "evaluation": "2026-09-11..20",
        "primary": "paired_degradation versus exact survival_baseline, fixed actual issue count 0.5/1000",
        "optimizer_parity": parity,
        "fit_wall_seconds": time.perf_counter() - start,
        "model_versions": {
            "numpy": np.__version__,
            "sklearn": sklearn.__version__,
            "pyarrow": pa.__version__,
        },
        "source_sha256": {
            Path(x.__file__).name: fit.sha(Path(x.__file__))
            for x in (fit, old, warning, xxi, xxii, xxiii, xxiv)
        }
        | {Path(__file__).name: fit.sha(Path(__file__))},
    }
    fr = args.receipts / "freeze.json"
    old.write_exact(fr, freeze)
    digest = fit.sha(fr)
    print("FROZEN WAITING FOR EVALUATOR", digest, meta, parity, flush=True)
    for _ in range(150):
        if args.gate.is_file():
            break
        time.sleep(2)
    if not args.gate.exists() or args.gate.read_text().strip() != digest:
        raise RuntimeError("no matching evaluator gate; no September read")
    start = time.perf_counter()
    d = panel(args.evaluation_cache)
    out, ledgers = evaluate(d, base, model, parity)
    out["freeze_sha256"] = digest
    out["eval_wall_seconds"] = time.perf_counter() - start
    old.write_exact(args.receipts / "september.json", out)
    args.private_ledgers.mkdir(exist_ok=True, parents=True)
    for k, v in ledgers.items():
        np.save(args.private_ledgers / (k + ".npy"), v)
    print(json.dumps(out["methods"], indent=2), out["paired"], flush=True)


if __name__ == "__main__":
    main()
