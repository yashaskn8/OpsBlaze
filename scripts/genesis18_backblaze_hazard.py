"""Directional, bounded degradation contrasts. No model names enter the learner."""

from __future__ import annotations

import numpy as np
from scipy.special import expit
from sklearn.linear_model import LogisticRegression

from scripts.genesis18_backblaze_fit import ERR_IDX, _index, cohort, features


def profile(d: dict) -> dict:
    """Median and interquartile temperature range, one training observation per device."""
    rows = _index(d)[1]
    temp = d["raw"][rows, 7]
    md = d["model"][rows]
    result = {}
    for mid, model in enumerate(d["models"]):
        sample = temp[(md == mid) & (temp > 0) & (temp < 110)]
        if len(sample) >= 100:
            lo, center, hi = np.percentile(sample, [25, 50, 75]).tolist()
            result[model] = (center, max(hi - lo, 2.0))
    return result


def trajectory(x: np.ndarray, thermal: np.ndarray) -> np.ndarray:
    """Separate persistent damage from newly active and simultaneous error counters."""
    e = x[:, ERR_IDX]
    a, b = x[:, 22 + ERR_IDX], x[:, 33 + ERR_IDX]
    growth = np.maximum(a, 0)
    background = np.maximum(b - a, 0)
    z = np.column_stack(
        [
            (e > 0),
            np.minimum(e, 6),
            (a > 0),
            (b > 0),
            np.log1p(growth),
            np.log1p(background),
            (a < 0),
            (a > 0).sum(axis=1) >= 2,
            (e > 0).sum(axis=1) >= 2,
            (a > 0).any(axis=1) & (background > 0).any(axis=1),
            np.log1p(x[:, 50]),
            np.minimum(x[:, 1], 12) / 10,
        ]
    ).astype(np.float32)
    # Avoid interpreting the magnitude of a packed vendor-specific timeout counter.
    extras = np.array([2, 4, 5, 6, 10])
    change = x[:, 22 + extras] > 0
    temp = np.expm1(x[:, 7])
    center, scale = thermal.T
    dev = np.where(
        (scale > 0) & (temp > 0) & (temp < 110),
        (temp - center) / np.maximum(1, scale),
        0,
    )
    return np.column_stack(
        [
            z,
            change,
            x[:, 33 + extras] > 0,
            x[:, 11 + extras],
            np.clip(dev, -4, 4),
            np.abs(x[:, 29]).clip(0, 1),
            x[:, 23] < 0,
            change.sum(axis=1) >= 2,
            change.any(axis=1) & (e > 0).any(axis=1),
        ]
    ).astype(np.float32)


def augment(bundle: dict) -> None:
    """Independent case-control design. Randomly thin only *rows* with verified negatives."""
    d = bundle["data"]
    bundle["profiles"] = profile(d)
    lut = np.array([bundle["profiles"].get(m, (0, 0)) for m in d["models"]])
    for h, model in bundle["models"].items():
        pop = cohort(d, h)
        target = pop["target"]
        draw = np.random.default_rng(1800 + h).random(len(target)) < 0.04
        take = (target == 1) | ((target == 0) & draw)
        idx = pop["rows"][take]
        x = features(d, idx)
        z = trajectory(x, lut[d["model"][idx]])
        for key, count in (("damage", 33), ("trajectories", z.shape[1])):
            model[key] = LogisticRegression(C=0.25, max_iter=250).fit(
                z[:, :count], target[take]
            )


def predict(
    d: dict, model: dict, profiles: dict, pop: dict, *, development=False
) -> dict:
    """Score in blocks without allocating a full-panel feature matrix."""
    rows = pop["rows"]
    names = ["damage", "trajectories", "growth", "age", "prevalence", "logistic", "hgb"]
    if development:
        names = names[:3]
    result = {key: np.empty(len(rows), dtype=np.float32) for key in names}
    lut = np.array([profiles.get(m, (0, 0)) for m in d["models"]])
    for start in range(0, len(rows), 131072):
        ix = slice(start, start + 131072)
        idx = rows[ix]
        x = features(d, idx)
        z = trajectory(x, lut[d["model"][idx]])
        for key in ("damage", "trajectories"):
            estimator = model[key]
            result[key][ix] = expit(
                estimator.decision_function(z[:, : estimator.n_features_in_])
                + np.log(0.04)
            )
        result["growth"][ix] = np.clip(
            0.05 * x[:, 46] + 0.03 * x[:, 47] + 0.005 * x[:, 45], 0, 0.99
        )
        if not development:
            result["age"][ix] = x[:, 1] / 20 * 0.001
            result["prevalence"][ix] = model["prevalence"]
            linear = model["lr"].decision_function((x - model["mu"]) / model["sd"])
            result["logistic"][ix] = expit(linear + np.log(0.2))
            raw = model["gb"].predict_proba(x)[:, 1].clip(1e-7, 1 - 1e-7)
            result["hgb"][ix] = expit(np.log(raw / (1 - raw)) + np.log(0.2))
    return result
