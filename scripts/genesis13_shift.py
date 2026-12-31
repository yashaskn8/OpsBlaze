"""Verified-label recalibration after a delay. No unlabeled concept identification."""

import hashlib
import json
import time
from collections import defaultdict

import numpy as np
from scipy.special import expit

from backend.investigator.calibration import (
    adapt_prior_shift,
    compute_calibration_metrics,
    fit_platt,
)
from scripts.genesis13_challenge import OUT, interval, seed


def posterior(x, y, center, precision):
    """Logistic mode with a Gaussian prior, then Laplace covariance."""
    if x.shape != y.shape or not np.isfinite(x).all() or not np.isin(y, [0, 1]).all():
        raise ValueError("expected aligned verified binary outcomes")
    X = np.column_stack([np.ones(len(x)), x])
    theta = center.copy()
    for _ in range(20):
        p = expit(X @ theta)
        information = (X.T * (p * (1 - p))) @ X + precision
        step = np.linalg.solve(
            information, X.T @ (p - y) + precision @ (theta - center)
        )
        theta -= step
        if np.linalg.norm(step) < 1e-9:
            break
    return theta, np.linalg.inv(information)


def risk(x, fit):
    theta, cov = fit
    X = np.column_stack([np.ones(len(x)), x])
    # Logistic-normal approximation integrates parameter uncertainty.
    return expit((X @ theta) / np.sqrt(1 + np.pi / 8 * ((X @ cov) * X).sum(1)))


def run():
    rng = np.random.default_rng(seed("calibration"))
    results = {}
    begin = time.process_time()
    for family in ("prevalence", "covariate", "intercept", "slope", "nonlinear"):
        measures = defaultdict(list)
        pred = hashlib.sha256()
        truth = hashlib.sha256()
        inputs = hashlib.sha256()
        for _ in range(24):
            slope = rng.uniform(0.7, 1.7)
            x = rng.normal(0, 1.8, 1000)
            y = rng.binomial(1, expit(slope * x))
            z = rng.normal(0, 1.8, 2225)
            logits = slope * z
            direction = rng.choice([-1, 1])
            if family == "prevalence":
                # Equal class-conditional Gaussians with different priors.
                y = rng.binomial(1, 0.5, len(x))
                x = rng.normal(2 * y - 1, 1.25)
                answer = rng.binomial(1, 0.5 + direction * 0.28, len(z))
                z = rng.normal(2 * answer - 1, 1.25)
            else:
                if family == "covariate":
                    z += direction * 1.2
                    logits = slope * z
                elif family == "intercept":
                    logits += direction * rng.uniform(0.7, 1.6)
                elif family == "slope":
                    logits *= rng.choice([0.45, 1.8])
                else:
                    logits += direction * 1.6 * np.sin(1.8 * z)
                answer = rng.binomial(1, expit(logits))
            inputs.update(np.r_[x, y, z, answer[:200]].tobytes())
            truth.update(answer[225:].tobytes())
            origin = posterior(x, y, np.zeros(2), np.eye(2) * 0.01)
            precision = np.linalg.inv(origin[1] + np.diag([1.0, 0.35**2]))
            # First 200 verified outcomes, next 25 pending, final 2000 blind.
            fit = posterior(z[:200], answer[:200], origin[0], precision)
            target = posterior(z[:200], answer[:200], np.zeros(2), np.eye(2) * 0.01)
            platt = fit_platt(z[:200].tolist(), answer[:200].tolist())
            test = z[225:]
            base = risk(test, origin)
            predictions = {
                "source": base,
                "target_platt": [platt.predict(s) for s in test],
                "target_laplace": risk(test, target),
                "hierarchical": risk(test, fit),
            }
            if family == "prevalence":
                predictions["em"] = adapt_prior_shift(
                    base.tolist(),
                    source_prior=float(y.mean()),
                    target_probs=risk(z[:225], origin).tolist(),
                )
            for key, p in predictions.items():
                pred.update(np.asarray(p).tobytes())
                measures[key].append(
                    compute_calibration_metrics(p, answer[225:].tolist())
                )
        metrics = {
            key: {
                m: float(np.mean([row[m] for row in rows]))
                for m in (
                    "ece",
                    "brier",
                    "nll",
                    "high_conf_count",
                    "incorrect_high_conf_rate",
                )
            }
            for key, rows in measures.items()
        }
        ci = {
            key: interval(
                [
                    b["ece"] - a["ece"]
                    for a, b in zip(rows, measures["hierarchical"], strict=True)
                ]
            )
            for key, rows in measures.items()
            if key != "hierarchical"
        }
        results[family] = {
            "metrics": metrics,
            "ece_delta_ci_vs": ci,
            "predictions": pred.hexdigest(),
            "labels": truth.hexdigest(),
            "inputs": inputs.hexdigest(),
        }
    return {"regimes": results, "cpu_seconds": time.process_time() - begin}


if __name__ == "__main__":
    (OUT / "calibration.json").write_text(json.dumps(run(), indent=2) + "\n")
