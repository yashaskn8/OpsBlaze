"""Disclosed older-only matched conditional feature probe, no field promotion."""

import argparse
from pathlib import Path
import json
import hashlib
import time
import gc
import numpy as np
from scipy.special import expit
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, log_loss
from scripts import genesis23_survival as surv
from scripts.genesis34_compact_panel import load
from scripts.genesis34_temporal_precursor import (
    trajectory_features,
    build_reference,
    augment,
    AUG_DIM,
    STAT_DIM,
)

FIT = ("january", "november")
VALID = ("december", "february")
ORDER = FIT + VALID
NEG_TRAIN = 100000
SEED = 3401
C = 0.2
CLIP = 8.0
NEG = 0.025


def _prepare(compact, mat, work):
    y = np.load(mat / "labels.npy", mmap_mode="r")
    base = np.load(mat / "base.npy", mmap_mode="r")
    counts = json.loads((mat / "matrices.json").read_text())["risksets"]
    stats = np.lib.format.open_memmap(
        work / "stats.npy", mode="w+", dtype=np.float32, shape=(len(y), STAT_DIM)
    )
    mids = np.lib.format.open_memmap(
        work / "models.npy", mode="w+", dtype=np.int32, shape=(len(y),)
    )
    mapping = {}
    pos = 0
    slices = {}
    for i, name in enumerate(ORDER):
        d = load(compact / name)
        (rows, k, labels), risksets = surv.periods(d, seed=2301 + i)
        stop = pos + len(rows)
        if risksets != counts[name] or not np.array_equal(labels, y[pos:stop]):
            raise ValueError("compact risk-set mismatch " + name)
        sample = np.linspace(0, len(rows) - 1, 512, dtype=np.int64)
        if not np.array_equal(
            surv.covariates(d, rows[sample]), base[pos + sample, :78]
        ) or not np.array_equal(k, base[pos:stop, 78]):
            raise ValueError("compact covariate/order mismatch " + name)
        lut = []
        for m in d["models"]:
            if m not in mapping:
                mapping[m] = len(mapping)
            lut.append(mapping[m])
        mids[pos:stop] = np.asarray(lut, np.int32)[d["model"][rows]]
        for a in range(0, len(rows), 32768):
            b = min(len(rows), a + 32768)
            stats[pos + a : pos + b] = trajectory_features(d, rows[a:b])
        stats.flush()
        mids.flush()
        slices[name] = [pos, stop]
        pos = stop
        print(
            name,
            "exact labels/horizon/all rows + 512 covariate samples",
            stop,
            flush=True,
        )
        del d, rows, k, labels
        gc.collect()
    if pos != len(y):
        raise ValueError("matrix row census mismatch")
    (work / "prep.json").write_text(
        json.dumps({"slices": slices, "model_count": len(mapping)})
    )
    return y, base, stats, mids, slices


def _train_and_measure(y, base, stats, mids, slices, work):
    end = slices["november"][1]
    rng = np.random.default_rng(SEED)
    neg = np.flatnonzero(y[:end] == 0)
    pos = np.flatnonzero(y[:end] == 1)
    take = np.sort(np.r_[rng.choice(neg, NEG_TRAIN, replace=False), pos])
    neg_inclusion = NEG * NEG_TRAIN / len(neg)
    calibration = np.zeros(len(y), bool)
    # exact same fit sample, final hazard interval observed and known negative.
    calibration[take] = (y[take] == 0) & (base[take, 78] == 3)
    ref = build_reference(stats, mids, calibration)
    out = np.lib.format.open_memmap(
        work / "cues.npy", mode="w+", dtype=np.float32, shape=(len(y), AUG_DIM)
    )
    for start in range(0, len(y), 65536):
        stop = min(len(y), start + 65536)
        out[start:stop] = augment(stats[start:stop], mids[start:stop], ref)
    out.flush()
    result = {
        "training": {
            "panels": list(FIT),
            "rows": len(take),
            "positives": len(pos),
            "negative_inclusion": neg_inclusion,
            "calibration_rows": int(calibration.sum()),
            "reference_tables": len(ref),
            "coverage_train": np.isfinite(out[take]).mean(0).tolist(),
        },
        "validation": {},
        "scope": "older exposed training blocks only, conditional period metrics not issue episode accuracy",
    }
    models = {}

    def design_rows(ix, aug):
        b = np.asarray(base[ix], dtype=np.float64)
        if aug:
            b = np.column_stack((b, np.asarray(out[ix], dtype=np.float64)))
        return b

    for label, aug in (("base", False), ("trajectory", True)):
        x = design_rows(take, aug)
        train_mean = np.nanmean(x, axis=0)
        train_std = np.nanstd(x, axis=0)
        train_mean = np.where(np.isfinite(train_mean), train_mean, 0)
        train_std = np.where(
            np.isfinite(train_std) & (train_std > 1e-6), train_std, 1.0
        )

        def standardize(z, train_mean=train_mean, train_std=train_std):
            q = (z - train_mean) / train_std
            # Unknown cue = neutral centered contribution, not a healthy value.
            return np.clip(np.where(np.isfinite(q), q, 0.0), -CLIP, CLIP)

        est = LogisticRegression(C=C, max_iter=600, tol=1e-6).fit(
            standardize(x), y[take]
        )
        models[label] = (est, train_mean, train_std)
        result["training"][label + "_iterations"] = est.n_iter_.tolist()
        del x
        for panel in VALID:
            lo, hi = slices[panel]
            risk = np.empty(hi - lo, np.float64)
            for a in range(lo, hi, 65536):
                b = min(hi, a + 65536)
                risk[a - lo : b - lo] = expit(
                    est.decision_function(standardize(design_rows(slice(a, b), aug)))
                    + np.log(neg_inclusion)
                )
            truth = np.asarray(y[lo:hi])
            weight = np.where(truth == 1, 1.0, 1 / NEG)
            order = np.argsort(-risk, kind="stable")
            cutoff = weight.sum() * 0.0005
            selected = order[np.cumsum(weight[order]) <= cutoff]
            result["validation"].setdefault(panel, {})[label] = {
                "weighted_ap": float(
                    average_precision_score(truth, risk, sample_weight=weight)
                ),
                "weighted_logloss": float(
                    log_loss(truth, risk, sample_weight=weight, labels=[0, 1])
                ),
                "weighted_brier": float(
                    brier_score_loss(truth, risk, sample_weight=weight)
                ),
                "top_half_per_1000_weighted_positive_periods": int(
                    truth[selected].sum()
                ),
                "top_weight": float(weight[selected].sum()),
                "estimated_positive_mass": float(risk @ weight),
                "actual_positive_periods": int(truth.sum()),
                "coverage": np.isfinite(out[lo:hi]).mean(0).tolist(),
                "prediction_sha256": hashlib.sha256(risk.tobytes()).hexdigest(),
            }
        print(label, result["training"][label + "_iterations"], flush=True)
        (work / "probe.json").write_text(json.dumps(result, indent=2))
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("compact", type=Path)
    p.add_argument("matrices", type=Path)
    p.add_argument("work", type=Path)
    args = p.parse_args()
    args.work.mkdir(parents=True, exist_ok=True)
    st = time.monotonic()
    result = _train_and_measure(
        *_prepare(args.compact, args.matrices, args.work), args.work
    )
    result["elapsed_seconds"] = time.monotonic() - st
    (args.work / "probe.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))
