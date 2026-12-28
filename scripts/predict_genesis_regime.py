"""Frozen normal-only comparison on label-stripped SMD transfers, no score tuning."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import time
import tracemalloc
from pathlib import Path

import numpy as np

from backend.evaluation.normal_subspace import MultivariateQuadDetector, NormalSubspace
from backend.evaluation.regime_conditional import RegimeConditionalInnovation
from backend.evaluation.temporal_residual_tail import TemporalResidualTail

METHODS = ("marginal", "dual_huber", "multivariate_quad", "temporal_residual_tail", "regime_conditional")
PINS = {
    "s1": "29188c6590761a433ea3d1352bb18711af1f81f5adc13a4159bf5376d7fca441",
    "s2": "4d232bd46e434d8bb6cb1a3f1b579c9dfded09bbdd657669c45910c3cbeeac55",
    "s3": "8b7089fa19ee823f3b5aa234acbc80580968deebf444e9429ccceb1933606dd9",
}


def sha(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def evaluate(name: str, train: np.ndarray, cal: np.ndarray, test: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    if name == "marginal":
        model = NormalSubspace.fit(train)
        return model.scores(cal)[:, 0], model.scores(test)[:, 0]
    if name == "dual_huber":
        model = NormalSubspace.fit(train)
        return model.huber_drift_scores(cal), model.huber_drift_scores(test)
    if name == "multivariate_quad":
        model = MultivariateQuadDetector.fit(train, cal_history=cal, n_regimes=4)
        return model.score(cal), model.score(test)
    if name == "temporal_residual_tail":
        model = TemporalResidualTail.fit(train)
        return model.scores(cal), model.scores(test)
    if name == "regime_conditional":
        model = RegimeConditionalInnovation.fit(train)
        return model.score(cal), model.score(test)
    raise ValueError("unrecognized frozen method")


def run(directory: Path, output: Path) -> str:
    output.mkdir(exist_ok=False, parents=True)
    manifest = {}
    for sid, expected in PINS.items():
        path = directory / f"{sid}.npz"
        if sha(path) != expected:
            raise ValueError("input pin mismatch")
        with np.load(path, allow_pickle=False) as data:
            if set(data.files) != {"train", "test"}:
                raise ValueError("expected label-stripped transfer")
            train, test = (np.asarray(data[key], dtype=np.float64) for key in ("train", "test"))
        cut = 2 * len(train) // 3
        fit, cal = train[:cut], train[cut:]
        comparisons = {}
        scores, flags = [], []
        for arm in METHODS:
            # Untraced fit + calibration + evaluation CPU, then identical
            # repeat with memory instrumentation. No label ever enters this script.
            cpu_started = time.process_time()
            wall_started = time.perf_counter()
            cal_score, test_score = evaluate(arm, fit, cal, test)
            cpu = time.process_time() - cpu_started
            wall = time.perf_counter() - wall_started
            tracemalloc.start()
            try:
                cal_repeat, test_repeat = evaluate(arm, fit, cal, test)
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
            np.testing.assert_allclose(cal_repeat, cal_score, atol=1e-11, rtol=1e-11)
            np.testing.assert_allclose(test_repeat, test_score, atol=1e-11, rtol=1e-11)
            if (cal_score.shape != (len(cal),) or test_score.shape != (len(test),)
                    or not np.isfinite(cal_score).all() or not np.isfinite(test_score).all()):
                raise ValueError("invalid prediction vector")
            threshold = float(np.quantile(cal_score, .99, method="higher"))
            alert = test_score > threshold
            comparisons[arm] = {
                "threshold": threshold,
                "calibration_alert_points": int((cal_score > threshold).sum()),
                "test_alert_points": int(alert.sum()),
                "cpu_seconds_fit_cal_test_untraced": cpu,
                "wall_seconds_fit_cal_test_untraced": wall,
                "peak_traced_bytes_fit_cal_test_repeat": peak,
            }
            scores.append(test_score)
            flags.append(alert)
        target = output / f"{sid}.npz"
        with target.open("xb") as f:
            np.savez_compressed(f, scores=np.column_stack(scores), flags=np.column_stack(flags))
        manifest[sid] = {
            "input_sha256": expected,
            "prediction_sha256": sha(target),
            "fit_rows": len(fit),
            "calibration_rows": len(cal),
            "test_rows": len(test),
            "channels": test.shape[1],
            "arms": comparisons,
        }
    body = {
        "source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "source_tree": subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"], text=True).strip(),
        "script_sha256": sha(Path(__file__)),
        "methods": list(METHODS),
        "column_order": list(METHODS),
        "calibration": "first 2/3 publisher normal training fit; remaining 1/3 calibration. q99 higher, strictly greater than threshold; per-method unchanged independent segment reset. Quad uses calibration only to combine components and set alert threshold.",
        "calibration_quantile": .99,
        "label_access": False,
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
        "cases": manifest,
    }
    target = output / "manifest.json"
    target.write_text(json.dumps(body, sort_keys=True, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return sha(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(run(args.inputs, args.output))
