"""Model-aware longitudinal hazard trial; research only, no product activation."""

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
from sklearn.ensemble import HistGradientBoostingClassifier

from scripts import genesis18_backblaze_fit as fit
from scripts import genesis19_backblaze_trial as old
from scripts import genesis20_warning_queue as warning
from scripts import genesis21_forecast as xxi
from scripts import genesis22_forecast_continuous as xxii
from scripts import genesis23_survival as xxiii

B = 7
H = 3
QUOTA = 0.5
BASE_SHA = "b9ab95475fc321d1bc3f1ebeedc0ec0f672283c1a92ff00cdeb7070336258e11"
PRIOR_SHA = "5b9ea799ad70dd60dfce903804931ca9c323977142ad8885d240a832dbe6e178"
TRAIN = ("january", "november", "december", "february")
CHANNELS = (0, 3, 4, 8, 9, 10, 1, 7)
LOW = (1, 7)
MIN_MODEL_NEG = 1000
MIN_SENSOR_NEG = 100
PARAMS = dict(
    max_depth=5, max_iter=120, learning_rate=0.065, l2_regularization=5, random_state=23
)


def panel(cache):
    q = 3
    first = date.fromisoformat("2026-08-04")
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


@dataclass
class TailDistribution:
    values: np.ndarray
    cumulative: np.ndarray

    @classmethod
    def fit(cls, values):
        unique, count = np.unique(values, return_counts=True)
        return cls(unique, np.cumsum(count, dtype=np.int64))

    def tails(self, values, lower=False):
        if not len(self.values):
            return np.full(len(values), np.nan, np.float32)
        n = self.cumulative[-1]
        if lower:
            p = np.searchsorted(self.values, values, side="right")
            mass = np.where(p > 0, self.cumulative[np.maximum(p - 1, 0)], 0)
        else:
            p = np.searchsorted(self.values, values, side="left")
            mass = n - np.where(p > 0, self.cumulative[np.maximum(p - 1, 0)], 0)
        return (-np.log10((mass + 1) / (n + 1))).astype(np.float32)


@dataclass
class Reference:
    names: tuple
    retained: np.ndarray
    global_tails: tuple
    by_model: dict

    def digest(self):
        h = hashlib.sha256(json.dumps(self.names, separators=(",", ":")).encode())
        h.update(np.asarray(self.retained, dtype="<i8").tobytes())
        for tails in (
            self.global_tails,
            *[self.by_model[k] for k in sorted(self.by_model)],
        ):
            for t in tails:
                if t is None:
                    h.update(b"none")
                    continue
                h.update(np.asarray([len(t.values)], dtype="<i8").tobytes())
                h.update(np.asarray(t.values, dtype="<f4").tobytes())
                h.update(np.asarray(t.cumulative, dtype="<i8").tobytes())
        return h.hexdigest()


def build_reference(x, y, md, names):
    neg = y == 0
    model_count = np.bincount(md[neg], minlength=len(names))
    retained = np.flatnonzero(model_count >= MIN_MODEL_NEG)
    # Deterministically retain the 254 best-supported model categories;
    # all other/new models are missing categories, with pooled reference.
    retained = retained[np.lexsort((retained, -model_count[retained]))[:254]]
    retained = np.sort(retained)

    def group(ix, require=0):
        records = []
        for j in CHANNELS:
            value = x[ix, j][x[ix, 11 + j] == 0]
            records.append(
                TailDistribution.fit(value) if len(value) >= require else None
            )
        return tuple(records)

    pooled = group(np.flatnonzero(neg))
    per = {
        int(k): group(np.flatnonzero(neg & (md == k)), MIN_SENSOR_NEG) for k in retained
    }
    return Reference(tuple(names), retained, pooled, per)


def augment(x, md, ref):
    n = len(x)
    z = np.empty((n, 91), np.float32)
    z[:, :79] = x
    # Tail cases respect missingness; never reinterpret absent attributes as zero.
    for k in np.unique(md):
        group = np.flatnonzero(md == k)
        tables = ref.by_model.get(int(k), ref.global_tails)
        for f, j in enumerate(CHANNELS):
            t = tables[f] if tables[f] is not None else ref.global_tails[f]
            value = x[group, j]
            valid = x[group, 11 + j] == 0
            s = t.tails(value)
            z[group, 79 + f] = np.where(valid, s, np.nan)
            if j in LOW:
                s = t.tails(value, lower=True)
                z[group, 87 + LOW.index(j)] = np.where(valid, s, np.nan)
    coverage = np.zeros(n, np.float32)
    for i, j in enumerate((0, 3, 8, 9)):
        coverage += (x[:, 11 + j] > 0) * (1 << i)
    z[:, 89] = coverage
    z[:, 90] = np.where(np.isin(md, ref.retained), md, np.nan)
    return z


def lookup(ref, d):
    known = {name: i for i, name in enumerate(ref.names)}
    return np.array([known.get(name, -1) for name in d["models"]], np.int32)


def native_hazards(model, z):
    out = np.empty((len(z), H))
    x = z.copy()
    for k in range(H):
        x[:, 78] = k + 1
        out[:, k] = model.predict_proba(x)[:, 1]
    return out


def common_tree_hazards(model, z):
    """Use the exact sklearn 1.8 tree predictions; reuse trees not splitting by delay.

    Preserve per-tree floating addition order for all three hazard offsets.
    Training-time categorical preprocessing remaps numerical columns after
    categorical columns. Categorical horizon is refused rather than guessed.
    """
    if sklearn.__version__ != "1.8.0" or model.n_trees_per_iteration_ != 1:
        raise ValueError("unsupported exact optimizer scope")
    x = z.copy()
    x[:, 78] = 1
    data = model._preprocess_X(x, reset=False)
    cat = model.is_categorical_
    if cat is not None and cat[78]:
        raise ValueError("categorical delay")
    offset = 78 if cat is None else int(cat.sum() + np.count_nonzero(~cat[:78]))
    if not np.all(data[:, offset] == 1):
        raise ValueError("delay not preserved")
    variants = [data]
    for k in (2, 3):
        other = data.copy()
        other[:, offset] = k
        variants.append(other)
    bits, fmap = model._bin_mapper.make_known_categories_bitsets()
    raw = [
        np.zeros((len(z), 1), dtype=model._baseline_prediction.dtype, order="F")
        for _ in range(3)
    ]
    for t in raw:
        t += model._baseline_prediction
    dependent = 0
    for tree_row in model._predictors:
        t = tree_row[0]
        uses = np.any((t.nodes["is_leaf"] == 0) & (t.nodes["feature_idx"] == offset))
        dependent += int(uses)
        if uses:
            for k in range(3):
                raw[k][:, 0] += t.predict(variants[k], bits, fmap, 1)
        else:
            p = t.predict(data, bits, fmap, 1)
            for k in range(3):
                raw[k][:, 0] += p
    return np.column_stack([model._loss.predict_proba(t)[:, 1] for t in raw]), dependent


def qualify_optimizer(model, x):
    t = time.perf_counter()
    expected = native_hazards(model, x)
    native_s = time.perf_counter() - t
    t = time.perf_counter()
    try:
        actual, dep = common_tree_hazards(model, x)
        optimized_s = time.perf_counter() - t
        exact = np.array_equal(actual, expected)
        risk_exact = np.array_equal(
            xxiii.corrected_cumulative(actual).astype(np.float32),
            xxiii.corrected_cumulative(expected).astype(np.float32),
        )
        return {
            "rows": len(x),
            "trees": len(model._predictors),
            "offset_dependent_trees": dep,
            "hazard_values_bitwise_equal": bool(exact),
            "float32_risk_bitwise_equal": bool(risk_exact),
            "native_seconds": native_s,
            "optimized_seconds": optimized_s,
            "enabled": bool(exact and risk_exact),
        }
    except (ValueError, TypeError, AttributeError) as err:
        return {"rows": len(x), "enabled": False, "reason": type(err).__name__}


def forecast(model, z, fast):
    hazards = common_tree_hazards(model, z)[0] if fast else native_hazards(model, z)
    return xxiii.corrected_cumulative(hazards).astype(np.float32)


def fit_architectures(cache, prior):
    chunks = []
    targets = []
    models = []
    vocab = {}
    source = {}
    ledger = {}
    for i, name in enumerate(TRAIN):
        d = old.panel(cache, "train") if name == "january" else xxi.panel(cache, name)
        saved = prior["train_sources"][name]
        if [a["compressed_sha256"] for a in d["manifest"]] != [
            a["compressed_sha256"] for a in saved
        ]:
            raise ValueError("historical source mismatch")
        local = np.array(
            [vocab.setdefault(n, len(vocab)) for n in d["models"]], np.int32
        )
        (rows, k, y), counts = xxiii.periods(d, seed=2301 + i)
        if counts != prior["training_risk_sets"][name]:
            raise ValueError("historical risk-set mismatch")
        x = np.empty((len(rows), 79), np.float32)
        for start in range(0, len(rows), 32768):
            end = min(len(rows), start + 32768)
            x[start:end, :78] = xxiii.covariates(d, rows[start:end])
            x[start:end, 78] = k[start:end]
        chunks.append(x)
        targets.append(y)
        models.append(local[d["model"][rows]])
        source[name] = saved
        ledger[name] = counts
        print(name, len(y), int(y.sum()), flush=True)
        del d, x, y, rows, k
    x = np.concatenate(chunks)
    y = np.concatenate(targets)
    md = np.concatenate(models)
    del chunks, targets, models
    base = HistGradientBoostingClassifier(**PARAMS).fit(x, y)
    digest = hashlib.sha256(pickle.dumps(base, protocol=5)).hexdigest()
    if digest != BASE_SHA:
        raise ValueError("strong survival baseline fingerprint mismatch: " + digest)
    print("EXACT SURVIVAL BASELINE", digest, flush=True)
    # Fit reference only on older sampled verified negatives, never final cohort.
    names = tuple(vocab)
    ref = build_reference(x, y, md, names)
    sample = np.random.default_rng(2401).choice(
        len(x), min(4096, len(x)), replace=False
    )
    base_parity = qualify_optimizer(base, x[sample])
    z = augment(x, md, ref)
    del x, md
    cat = np.zeros(91, bool)
    cat[89:91] = True
    candidate = HistGradientBoostingClassifier(**PARAMS, categorical_features=cat).fit(
        z, y
    )
    candidate_parity = qualify_optimizer(candidate, z[sample])
    del z, y
    return (
        base,
        candidate,
        ref,
        source,
        ledger,
        {"baseline": base_parity, "candidate": candidate_parity},
    )


def evaluate(d, base, model, ref, parity):
    pop = xxiii.strict_cohort(d)
    rows = pop["rows"]
    allids = fit._index(d)[0]
    ids = allids[rows]
    day = d["day"][rows]
    y = pop["target"]
    lead = pop["lead"]
    events = allids[pop["events"]]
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
    b = np.empty(len(rows), np.float32)
    r = np.empty_like(b)
    mapping = lookup(ref, d)
    for i in range(0, len(rows), 32768):
        j = min(len(rows), i + 32768)
        at = rows[i:j]
        x = np.empty((len(at), 79), np.float32)
        x[:, :78] = xxiii.covariates(d, at)
        x[:, 78] = 1
        z = augment(x, mapping[d["model"][at]], ref)
        b[i:j] = forecast(base, x, parity["baseline"]["enabled"])
        r[i:j] = forecast(model, z, parity["candidate"]["enabled"])
        if i % (32768 * 16) == 0:
            print("ORIGINS SCORED", j, "/", len(rows), flush=True)
    slots = (np.bincount(day, minlength=d["days"]) * QUOTA / 1000).astype(int)
    methods = {}
    hits = {}
    ledgers = {}
    for label, p in (("survival_baseline", b), ("model_aware", r)):
        issue = warning.queue(
            ids, day, tie, p, np.zeros_like(p), slots, horizon=H, change_share=False
        )
        methods[label], hits[label] = xxii.receipt(
            ids, day, issue, y, lead, target, events, slots, B
        )
        ledgers[label] = issue
    delta = hits["model_aware"].astype(int) - hits["survival_baseline"]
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
                np.random.default_rng(24)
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
        raise RuntimeError("stale evaluator gate")
    if fit.sha(args.historical_freeze) != PRIOR_SHA:
        raise ValueError("prior survival identity")
    prior = json.loads(args.historical_freeze.read_text())
    started = time.perf_counter()
    base, model, ref, source, ledger, parity = fit_architectures(
        args.historical_cache, prior
    )
    frozen = {
        "baseline": BASE_SHA,
        "model": hashlib.sha256(pickle.dumps(model, protocol=5)).hexdigest(),
        "reference": ref.digest(),
        "method": "native categorical model/coverage and negative-only relative-tail survival",
        "train": source,
        "training_risk_sets": ledger,
        "pre_roll": "2026-08-04..10",
        "evaluation": "2026-08-11..20",
        "model_versions": {
            "numpy": np.__version__,
            "sklearn": sklearn.__version__,
            "pyarrow": pa.__version__,
        },
        "fixed_daily_issues_per_1000": QUOTA,
        "prespecified_primary": "model_aware vs exact survival_baseline",
        "optimizer_parity": parity,
        "fit_wall_seconds": time.perf_counter() - started,
        "source_sha256": {
            Path(x.__file__).name: fit.sha(Path(x.__file__))
            for x in (fit, old, warning, xxi, xxii, xxiii)
        }
        | {Path(__file__).name: fit.sha(Path(__file__))},
    }
    fr = args.receipts / "freeze.json"
    old.write_exact(fr, frozen)
    digest = fit.sha(fr)
    print("FROZEN WAITING FOR EVALUATOR", digest, parity, flush=True)
    for _ in range(150):
        if args.gate.is_file():
            break
        time.sleep(2)
    if not args.gate.is_file() or args.gate.read_text().strip() != digest:
        raise RuntimeError("no matching evaluator gate; evaluation not opened")
    start = time.perf_counter()
    d = panel(args.evaluation_cache)
    out, ledgers = evaluate(d, base, model, ref, parity)
    out["freeze_sha256"] = digest
    out["eval_wall_seconds"] = time.perf_counter() - start
    old.write_exact(args.receipts / "august.json", out)
    args.private_ledgers.mkdir(parents=True, exist_ok=True)
    for k, v in ledgers.items():
        np.save(args.private_ledgers / (k + ".npy"), v)
    print(json.dumps(out["methods"], indent=2), out["paired"], flush=True)


if __name__ == "__main__":
    main()
