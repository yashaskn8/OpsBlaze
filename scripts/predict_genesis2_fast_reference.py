"""Development/reference audit and label-blind PSM low-latency study."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import time
import tracemalloc
from pathlib import Path

import numpy as np

from backend.evaluation.adaptive_local_evidence import AdaptiveLocalEvidence
from backend.evaluation.fast_conditional_reference import FastConditionalReference, immediate_hysteresis
from backend.evaluation.normal_subspace import MultivariateQuadDetector, NormalSubspace

DEV_SHA = "15dd612e90fbe24d9fcfded390e77841b1816a99bc5ac80a6d735dc354369c02"
HELD_SHA = "b92fd35a834fcd47fcf40349e9a7b30ada0413e56f3cacd7a09cb4132f3ba3eb"
METHODS = ("marginal", "dual_huber", "multivariate_quad", "adaptive_sequential",
           "fixed_conditional", "fast_reference", "fast_reference_gate")


def sha(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def causal_fill(values: np.ndarray, initial: np.ndarray) -> np.ndarray:
    """Forward fill without future row selection and retain every row."""
    a = np.asarray(values, dtype=np.float64)
    if a.ndim != 2 or initial.shape != (a.shape[1],) or not np.isfinite(initial).all() or np.isinf(a).any():
        raise ValueError("invalid fill matrix or initialization")
    observed = ~np.isnan(a)
    ix = np.arange(len(a), dtype=np.int64)[:, None]
    # Row zero of padded source is the supplied reference initialization.
    leading = np.maximum.accumulate(np.where(observed, ix + 1, 0), axis=0)
    return np.vstack([initial, a])[leading, np.arange(a.shape[1])[None, :]]


def _score_pair(name: str, fit: np.ndarray, cal: np.ndarray, test: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    if name == "marginal":
        model = NormalSubspace.fit(fit)
        return model.scores(cal)[:, 0], model.scores(test)[:, 0]
    if name == "dual_huber":
        model = NormalSubspace.fit(fit)
        return model.huber_drift_scores(cal), model.huber_drift_scores(test)
    if name == "multivariate_quad":
        model = MultivariateQuadDetector.fit(fit, cal_history=cal, n_regimes=4)
        return model.score(cal), model.score(test)
    if name == "adaptive_sequential":
        model = AdaptiveLocalEvidence.fit(fit)
        return model.scores(cal)[1], model.scores(test)[1]
    if name in ("fixed_conditional", "fast_reference", "fast_reference_gate"):
        model = FastConditionalReference.fit(fit)
        return model.score(cal, adaptive=name != "fixed_conditional"), model.score(test, adaptive=name != "fixed_conditional")
    raise ValueError("unknown frozen method")


def evaluate(name: str, fit: np.ndarray, cal: np.ndarray, test: np.ndarray):
    cs, ts = _score_pair(name, fit, cal, test)
    if cs.shape != (len(cal),) or ts.shape != (len(test),) or not np.isfinite(cs).all() or not np.isfinite(ts).all():
        raise ValueError("invalid score vectors")
    hi = float(np.quantile(cs, .99, method="higher"))
    lo = float(np.quantile(cs, .90, method="higher")) if name == "fast_reference_gate" else hi
    ca = immediate_hysteresis(cs, hi, lo)
    ta = immediate_hysteresis(ts, hi, lo)
    return cs, ts, ca, ta, hi, lo


def run(mode: str, source: Path, out: Path) -> str:
    if mode not in ("dev", "held"):
        raise ValueError("unknown protocol mode")
    expected = DEV_SHA if mode == "dev" else HELD_SHA
    if sha(source) != expected:
        raise ValueError("input pin mismatch")
    with np.load(source, allow_pickle=False) as f:
        if set(f.files) != {"train", "test"}:
            raise ValueError("need strictly label-stripped archive")
        train, test = (f[k] for k in ("train", "test"))
    expected_shape = ((33333, 25), (16667, 25)) if mode == "dev" else ((50000, 25), (50000, 25))
    if (train.shape, test.shape) != expected_shape:
        raise ValueError("incompatible predeclared row/feature roster")
    cut = (2 * len(train) // 3) if mode == "dev" else 33333
    prefix = train[:cut]
    if np.isnan(prefix[0]).any():
        # No look-ahead imputation at the first fitting row. Publisher
        # admission here explicitly guarantees an observed initial vector.
        raise ValueError("no observed initial fitting vector")
    fit = causal_fill(prefix, prefix[0].copy())
    initial = np.median(fit, axis=0)
    cal = causal_fill(train[cut:], initial)
    held = causal_fill(test, initial)
    out.mkdir(parents=True, exist_ok=False)
    arms, scores, flags = {}, [], []
    for name in METHODS:
        cpu_start, wall_start = time.process_time(), time.perf_counter()
        cs, ts, ca, ta, hi, lo = evaluate(name, fit, cal, held)
        cpu, wall = time.process_time() - cpu_start, time.perf_counter() - wall_start
        peak: int | None = None
        # Held measurements repeat exact fit/cal/test under tracing; DEV
        # selection only requires causal controls and untraced latency/burden.
        if mode == "held":
            tracemalloc.start()
            try:
                repeat = evaluate(name, fit, cal, held)
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
            for a, b in zip((cs, ts, ca, ta, hi, lo), repeat, strict=True):
                np.testing.assert_allclose(a, b, rtol=1e-11, atol=1e-11)
        arm = {
            "threshold": hi,
            "release_threshold": lo,
            "alert_policy": "immediate_hysteresis" if name == "fast_reference_gate" else "strict_greater",
            "calibration_alert_points": int(ca.sum()),
            "calibration_starts": int((ca & ~np.r_[False, ca[:-1]]).sum()),
            "test_alert_points": int(ta.sum()),
            "test_starts_without_truth": int((ta & ~np.r_[False, ta[:-1]]).sum()),
            "cpu_seconds_fit_cal_test_untraced": cpu,
            "wall_seconds_fit_cal_test_untraced": wall,
            "peak_traced_bytes_fit_cal_test_repeat": peak,
        }
        print(name, json.dumps(arm, sort_keys=True), flush=True)
        arms[name] = arm
        scores.append(ts)
        flags.append(ta)
    np.testing.assert_allclose(scores[-1], scores[-2], atol=1e-12, rtol=1e-12)
    target = out / "psm01.npz"
    with target.open("xb") as f:
        np.savez_compressed(f, scores=np.column_stack(scores), flags=np.column_stack(flags))
    body = {
        "source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "source_tree": subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"], text=True).strip(),
        "script_sha256": sha(Path(__file__)),
        "mode": mode,
        "publisher_revision": "948e61eb579815ff2a6bce721332d8220d59ca47",
        "label_access": False,
        "reference_scope": "publisher train normal-assumed, not verified normal; no training truth supplied",
        "evaluation_scope": ("publisher train later nominal reference-only development, no anomaly metric"
                             if mode == "dev" else "first 50000 chronological source test rows predeclared before labels; remainder not evaluated; one pooled 25-channel system"),
        "imputation": "raw NaNs forward-filled from previous seen values only; first fitting row fully observed; prior fitting median if leading calibration/test missing; no row discarded",
        "methods": list(METHODS),
        "column_order": list(METHODS),
        "calibration": "strict > q99 higher; gate has same high and q90 higher release, no cooldown or mandatory hold",
        "calibration_quantile": .99,
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
        "cases": {"psm01": {
            "input_sha256": expected,
            "prediction_sha256": sha(target),
            "fit_rows": len(fit), "calibration_rows": len(cal), "test_rows": len(held),
            "fit_missing_cells": int(np.isnan(prefix).sum()),
            "calibration_missing_cells": int(np.isnan(train[cut:]).sum()),
            "test_missing_cells": int(np.isnan(test).sum()),
            "channels": held.shape[1], "arms": arms}},
    }
    manifest = out / "manifest.json"
    manifest.write_text(json.dumps(body, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
    return sha(manifest)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("dev", "held"))
    p.add_argument("source", type=Path)
    p.add_argument("output", type=Path)
    a = p.parse_args()
    print(run(a.mode, a.source, a.output))
