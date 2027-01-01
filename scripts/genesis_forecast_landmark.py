"""Observed three-day landmark failure risk; censor/return-aware research only.

The existing survival model censors first observation gap. Its evaluation
endpoint instead credits every dated failure within H, including a failure
after a gap. Model that same observable endpoint directly. Unknown outcomes
are excluded from the failure classifier, not counted as healthy.
Factor recorded failure risk into conditional known-outcome failure risk
and probability the endpoint is ascertained. Neither is latent physical
failure risk. No production activation, no new dates acquired.
"""

import argparse
import hashlib
import json
import pickle
from pathlib import Path
from time import perf_counter

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier

from scripts import genesis18_backblaze_fit as fit
from scripts import genesis19_backblaze_trial as old
from scripts import genesis20_warning_queue as warning
from scripts import genesis21_forecast as xxi
from scripts import genesis22_forecast_continuous as xxii
from scripts import genesis23_survival as survival
from scripts import genesis24_model_hazard as prior
from scripts import genesis26_competing_observation as gap

H = 3
B = 7
NEG = 0.025
TRAIN = ("january", "november")
DEV = ("december", "february")
SEED = 3101
PARAMS = prior.PARAMS.copy()
ASCERTAIN_PARAMS = {
    "max_depth": 4,
    "max_iter": 80,
    "learning_rate": 0.07,
    "l2_regularization": 5,
    "random_state": 3101,
}


def load_panel(cache, block, manifest):
    d = old.panel(cache, "train") if block == "january" else xxi.panel(cache, block)
    if [r["compressed_sha256"] for r in d["manifest"]] != [
        r["compressed_sha256"] for r in manifest["train_sources"][block]
    ]:
        raise ValueError("historical source mismatch")
    return d


def holdout_serial(d):
    """One stable, label-independent 20% partition across historical panels."""
    return np.array(
        [
            int.from_bytes(
                hashlib.sha256(("landmark-dev-v1:" + s).encode()).digest()[:8], "big"
            )
            % 5
            == 0
            for s in d["serials"]
        ],
        dtype=bool,
    )


def sample_known(y, rng, neg=NEG):
    y = np.asarray(y)
    if np.any(~np.isin(y, [-1, 0, 1])) or not 0 < neg <= 1:
        raise ValueError("invalid landmark label or sampling rate")
    # Every dated failure is included; unresolved excluded entirely.
    return (y == 1) | ((y == 0) & (rng.random(len(y)) < neg))


def sample_unresolved(y, rng, neg=NEG):
    y = np.asarray(y)
    if np.any(~np.isin(y, [-1, 0, 1])) or not 0 < neg <= 1:
        raise ValueError("invalid ascertainment label or sampling rate")
    # First class is unresolved endpoint, never a physical-failure label.
    return (y < 0) | ((y >= 0) & (rng.random(len(y)) < neg))


def corrected_binary(p, neg=NEG):
    p = np.asarray(p, np.float64)
    if not np.isfinite(p).all() or np.any((p < 0) | (p > 1)) or not 0 < neg <= 1:
        raise ValueError("invalid sampled probabilities")
    return p * neg / (1 - p + p * neg)


def recorded_risk(failure_given_known, unknown):
    f = np.asarray(failure_given_known, np.float64)
    q = np.asarray(unknown, np.float64)
    if (
        f.shape != q.shape
        or not np.isfinite(f).all()
        or not np.isfinite(q).all()
        or np.any((f < 0) | (f > 1) | (q < 0) | (q > 1))
    ):
        raise ValueError("invalid landmark factor probabilities")
    return f * (1 - q)


def features(d, rows, offset=None):
    width = 78 if offset is None else 79
    x = np.empty((len(rows), width), np.float32)
    for a in range(0, len(rows), 32768):
        b = min(len(rows), a + 32768)
        x[a:b, :78] = survival.covariates(d, rows[a:b])
        if offset is not None:
            x[a:b, 78] = offset[a:b]
    return x


def training_block(d, i, *, holdout=True):
    split = holdout_serial(d)
    (r, k, y), meta = survival.periods(d, seed=2301 + i)
    eligible = ~split[d["sn"][r]] if holdout else np.ones(len(r), bool)
    base = (features(d, r[eligible], k[eligible]), y[eligible])
    p = survival.strict_cohort(d)
    eligible = ~split[d["sn"][p["rows"]]] if holdout else np.ones(len(p["rows"]), bool)
    rows, y = p["rows"][eligible], p["target"][eligible]
    rnd = np.random.default_rng(SEED + i)
    fk = sample_known(y, rnd)
    un = sample_unresolved(y, rnd)
    direct = (features(d, rows[fk]), y[fk])
    asc = (features(d, rows[un]), (y[un] < 0).astype(np.int8))
    positives = rows[y == 1]
    audit = {
        "train_origins": len(y),
        "known_positive_origins": len(positives),
        "dated_positive_after_prior_gap": int(
            gap.observed_gap_truth(d, positives).sum()
        ),
        "known_negative_origins": int((y == 0).sum()),
        "unresolved_origins": int((y < 0).sum()),
        "survival_sample_rows": len(base[1]),
        "survival_sample_positives": int(base[1].sum()),
        "direct_sample_rows": len(direct[1]),
        "direct_sample_positives": int(direct[1].sum()),
        "ascertainment_sample_rows": len(asc[1]),
        "ascertainment_sample_unresolved": int(asc[1].sum()),
        "holdout_devices": int(split.sum()) if holdout else 0,
    }
    return (base, direct, asc), audit, meta


def fit_models(cache, manifest, *, work, blocks=TRAIN, holdout=True):
    """Fit identical model families on historical, never evaluation dates."""
    if tuple(blocks) not in (TRAIN, TRAIN + DEV):
        raise ValueError("unsupported historical fitting scope")
    work.mkdir(parents=True, exist_ok=True)
    audits = {}
    paths = {k: [] for k in ("survival", "direct", "unknown")}
    all_start = perf_counter()
    for i, name in enumerate(blocks):
        d = load_panel(cache, name, manifest)
        data, audit, meta = training_block(d, i, holdout=holdout)
        # Validate exact old seed full sampled risk counts before split.
        if meta != manifest["training_risk_sets"][name]:
            # Full historical path seeds fixed order Jan Nov Dec Feb.
            raise ValueError("survival training risk set mismatch")
        audits[name] = audit
        for nm, (x, y) in zip(paths, data, strict=True):
            q = work / (name + "-" + nm + "-X.npy")
            r = work / (name + "-" + nm + "-y.npy")
            np.save(q, x, allow_pickle=False)
            np.save(r, y, allow_pickle=False)
            paths[nm].append((q, r))
        del d, data
        print("STAGED", name, audit, flush=True)
    fitted = fit_staged(paths)
    return fitted, audits, perf_counter() - all_start


def fit_staged(paths):
    """Consume shared historical staging without reloading raw panels."""
    fitted = {}
    for name, pairs in paths.items():
        # Only one HGB matrix/model fit in memory at once.
        x = np.concatenate([np.load(a, mmap_mode="r") for a, b in pairs])
        y = np.concatenate([np.load(b, mmap_mode="r") for a, b in pairs])
        start = perf_counter()
        fitted[name] = HistGradientBoostingClassifier(
            **(ASCERTAIN_PARAMS if name == "unknown" else PARAMS)
        ).fit(x, y)
        print("FIT", name, len(y), int(y.sum()), perf_counter() - start, flush=True)
        del x, y
    return fitted


def score(d, rows, models):
    base = np.empty(len(rows), np.float32)
    direct = np.empty_like(base)
    product = np.empty_like(base)
    for a in range(0, len(rows), 32768):
        b = min(len(rows), a + 32768)
        z = survival.covariates(d, rows[a:b])
        x = np.empty((len(z), 79), np.float32)
        x[:, :78] = z
        x[:, 78] = 1
        f = prior.native_hazards(models["survival"], x)
        base[a:b] = survival.corrected_cumulative(f)
        p = corrected_binary(models["direct"].predict_proba(z)[:, 1])
        q = corrected_binary(models["unknown"].predict_proba(z)[:, 1])
        direct[a:b] = p
        product[a:b] = recorded_risk(p, q)
    return {"survival": base, "direct": direct, "ascertained": product}


def evaluation(d, models):
    pop = survival.strict_cohort(d)
    rows = pop["rows"]
    ids_all = fit._index(d)[0]
    ids = ids_all[rows]
    day = d["day"][rows]
    y, lead = pop["target"], pop["lead"]
    events = pop["events"]
    all_events = ids_all[events]
    group = holdout_serial(d)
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
    scores = score(d, rows, models)
    result = {}
    for tag, subset, ev in (
        ("forward_all", np.ones(len(rows), bool), np.ones(len(events), bool)),
        ("serial_disjoint", group[d["sn"][rows]], group[d["sn"][events]]),
    ):
        target = all_events[ev & (d["day"][events] >= B)]
        all_ev = all_events[ev]
        sl = np.flatnonzero(subset)
        slots = (np.bincount(day[sl], minlength=d["days"]) * 0.5 / 1000).astype(int)
        methods = {}
        hits = {}
        for method, risk in scores.items():
            issued = warning.queue(
                ids[sl],
                day[sl],
                ties[sl],
                risk[sl],
                np.zeros(len(sl), np.float32),
                slots,
                horizon=H,
                change_share=False,
            )
            rec, h = xxii.receipt(
                ids[sl], day[sl], issued, y[sl], lead[sl], target, all_ev, slots, B
            )
            methods[method] = rec
            hits[method] = h
        result[tag] = {
            "methods": methods,
            "slots": slots.tolist(),
            "target_events": len(target),
            "paired": {
                m: {
                    "gained": int((h & ~hits["survival"]).sum()),
                    "lost": int((~h & hits["survival"]).sum()),
                }
                for m, h in hits.items()
                if m != "survival"
            },
            "labeled_origin_counts": [int((y[sl] == k).sum()) for k in (-1, 0, 1)],
        }
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--manifest", type=Path, required=True)
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()
    manifest = json.loads(args.manifest.read_text())
    models, audit, seconds = fit_models(args.cache, manifest, work=args.work)
    model_path = args.work / "landmark-development.pkl"
    model_path.write_bytes(pickle.dumps(models, protocol=5))
    receipt = {
        "source_sha256": fit.sha(Path(__file__)),
        "fit_blocks": list(TRAIN),
        "fit_audit": audit,
        "fit_seconds": seconds,
        "model_sha256": fit.sha(model_path),
        "development": {},
    }
    args.output.write_text(json.dumps(receipt, indent=2) + "\n")
    for block in DEV:
        d = load_panel(args.cache, block, manifest)
        receipt["development"][block] = evaluation(d, models)
        args.output.write_text(json.dumps(receipt, indent=2) + "\n")
        del d
        print("DEVELOPMENT EVALUATED", block, flush=True)


if __name__ == "__main__":
    main()
