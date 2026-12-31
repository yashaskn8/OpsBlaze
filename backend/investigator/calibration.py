"""Empirically qualified confidence calibration, conformal sets, and OOD degradation.

Zero external ML dependencies (pure Python + NumPy optional).
Guarantees:
- Calibrators fit strictly on a separate calibration population (never the eval set).
- Returns `calibrated_probability=None` / `status="UNCALIBRATED"` when calibration
  support is insufficient (< 20 samples or single class) or when inputs are stale,
  corrupted, contradictory, or out-of-distribution (OOD).
- Separate calibrator instances are used per task (root_cause, exact_root_set,
  fault_count, hidden_cause, forecast, recovery_plan).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-35.0, min(35.0, z))))


def _logit(p: float) -> float:
    pc = max(1e-6, min(1.0 - 1e-6, p))
    return math.log(pc / (1.0 - pc))


def _clip01(p: float) -> float:
    return max(1e-6, min(1.0 - 1e-6, p))


def compute_calibration_metrics(
    probs: Sequence[float],
    labels: Sequence[int],
    *,
    n_bins: int = 10,
    high_conf_threshold: float = 0.85,
) -> dict[str, Any]:
    """Compute ECE, Adaptive Calibration Error (ACE), Brier, NLL, selective risk, high-conf errors."""
    n = len(probs)
    if n == 0 or n != len(labels):
        raise ValueError("probs and labels must be non-empty and equal length")
    ps = [float(max(0.0, min(1.0, p))) for p in probs]
    ys = [int(y) for y in labels]
    if any(y not in (0, 1) for y in ys):
        raise ValueError("binary labels 0/1 required")

    brier = sum((p - y) ** 2 for p, y in zip(ps, ys, strict=True)) / n
    nll = -sum(y * math.log(_clip01(p)) + (1 - y) * math.log(1.0 - _clip01(p)) for p, y in zip(ps, ys, strict=True)) / n

    # Equal-width ECE + reliability bins.
    ece = 0.0
    bins_out: list[dict[str, Any]] = []
    for b in range(n_bins):
        lo, hi = b / n_bins, (b + 1) / n_bins
        idxs = [i for i, p in enumerate(ps) if (lo <= p < hi if b < n_bins - 1 else lo <= p <= hi)]
        if not idxs:
            continue
        mp = sum(ps[i] for i in idxs) / len(idxs)
        my = sum(ys[i] for i in idxs) / len(idxs)
        ece += (len(idxs) / n) * abs(my - mp)
        bins_out.append({"range": [round(lo, 2), round(hi, 2)], "n": len(idxs), "mean_p": round(mp, 4), "emp_acc": round(my, 4)})

    # Equal-mass Adaptive Calibration Error (ACE).
    order = sorted(range(n), key=lambda i: ps[i])
    ace = 0.0
    bin_sz = max(1, n // n_bins)
    for start in range(0, n, bin_sz):
        grp = order[start : start + bin_sz]
        mp = sum(ps[i] for i in grp) / len(grp)
        my = sum(ys[i] for i in grp) / len(grp)
        ace += (len(grp) / n) * abs(my - mp)

    # Incorrect high-confidence rate (among predictions with p >= threshold).
    hi_idxs = [i for i, p in enumerate(ps) if p >= high_conf_threshold]
    hi_err = (sum(1 for i in hi_idxs if ys[i] == 0) / len(hi_idxs)) if hi_idxs else 0.0

    # Risk-coverage curve across confidence thresholds.
    rc_curve = []
    for cut in (0.50, 0.65, 0.75, 0.85, 0.92):
        sel = [i for i, p in enumerate(ps) if p >= cut]
        if sel:
            acc = sum(ys[i] for i in sel) / len(sel)
            rc_curve.append({"threshold": cut, "coverage": round(len(sel) / n, 4), "selective_acc": round(acc, 4), "n": len(sel)})
        else:
            rc_curve.append({"threshold": cut, "coverage": 0.0, "selective_acc": None, "n": 0})

    return {
        "n": n,
        "base_rate": round(sum(ys) / n, 4),
        "brier": round(brier, 5),
        "nll": round(nll, 5),
        "ece": round(ece, 5),
        "ace": round(ace, 5),
        "high_conf_count": len(hi_idxs),
        "incorrect_high_conf_rate": round(hi_err, 4),
        "reliability_bins": bins_out,
        "risk_coverage_curve": rc_curve,
    }


@dataclass(frozen=True)
class PlattCalibrator:
    a: float
    b: float
    support_n: int
    score_min: float
    score_max: float
    method: str = "platt"

    def predict(self, score: float) -> float:
        return _clip01(_sigmoid(self.a * float(score) + self.b))


@dataclass(frozen=True)
class TemperatureCalibrator:
    temperature: float
    support_n: int
    score_min: float
    score_max: float
    method: str = "temperature"

    def predict(self, prob: float) -> float:
        return _clip01(_sigmoid(_logit(prob) / max(self.temperature, 1e-3)))


@dataclass(frozen=True)
class BetaCalibrator:
    a: float
    b: float
    c: float
    support_n: int
    score_min: float
    score_max: float
    method: str = "beta"

    def predict(self, prob: float) -> float:
        p = _clip01(prob)
        return _clip01(_sigmoid(self.a * math.log(p) - self.b * math.log(1.0 - p) + self.c))


@dataclass(frozen=True)
class IsotonicCalibrator:
    xs: tuple[float, ...]
    ys: tuple[float, ...]
    support_n: int
    score_min: float
    score_max: float
    method: str = "isotonic"

    def predict(self, score: float) -> float:
        s = float(score)
        if s <= self.xs[0]:
            return _clip01(self.ys[0])
        if s >= self.xs[-1]:
            return _clip01(self.ys[-1])
        lo, hi = 0, len(self.xs) - 1
        while lo + 1 < hi:
            mid = (lo + hi) >> 1
            if self.xs[mid] <= s:
                lo = mid
            else:
                hi = mid
        span = self.xs[hi] - self.xs[lo]
        t = (s - self.xs[lo]) / span if span > 1e-12 else 0.0
        return _clip01(self.ys[lo] + t * (self.ys[hi] - self.ys[lo]))


def fit_platt(scores: Sequence[float], labels: Sequence[int], *, l2: float = 0.02, steps: int = 300) -> PlattCalibrator:
    n = len(scores)
    if n < 20 or len(set(labels)) < 2:
        raise ValueError("need >=20 calibration samples spanning both classes")
    s_min, s_max = float(min(scores)), float(max(scores))
    a, b = 1.0, 0.0
    lr = 0.15
    for _ in range(steps):
        ga = gb = 0.0
        for s, y in zip(scores, labels, strict=True):
            err = _sigmoid(a * float(s) + b) - int(y)
            ga += err * float(s)
            gb += err
        a -= lr * (ga / n + l2 * a)
        b -= lr * (gb / n)
    return PlattCalibrator(a=round(a, 6), b=round(b, 6), support_n=n, score_min=s_min, score_max=s_max)


def fit_temperature(probs: Sequence[float], labels: Sequence[int]) -> TemperatureCalibrator:
    n = len(probs)
    if n < 20 or len(set(labels)) < 2:
        raise ValueError("need >=20 calibration samples spanning both classes")
    logits = [_logit(p) for p in probs]
    best_t, best_nll = 1.0, 1e12
    for t in [0.25 + 0.05 * k for k in range(76)]:
        nll = 0.0
        for z, y in zip(logits, labels, strict=True):
            p = _clip01(_sigmoid(z / t))
            nll -= int(y) * math.log(p) + (1 - int(y)) * math.log(1.0 - p)
        if nll < best_nll:
            best_nll = nll
            best_t = t
    return TemperatureCalibrator(temperature=round(best_t, 4), support_n=n, score_min=float(min(probs)), score_max=float(max(probs)))


def fit_beta(probs: Sequence[float], labels: Sequence[int], *, l2: float = 0.01, steps: int = 300) -> BetaCalibrator:
    n = len(probs)
    if n < 20 or len(set(labels)) < 2:
        raise ValueError("need >=20 calibration samples spanning both classes")
    a, b, c = 1.0, 1.0, 0.0
    lr = 0.08
    for _ in range(steps):
        ga = gb = gc = 0.0
        for pv, y in zip(probs, labels, strict=True):
            p = _clip01(pv)
            lp = math.log(p)
            lnp = -math.log(1.0 - p)
            err = _sigmoid(a * lp + b * lnp + c) - int(y)
            ga += err * lp
            gb += err * lnp
            gc += err
        a -= lr * (ga / n + l2 * (a - 1.0))
        b -= lr * (gb / n + l2 * (b - 1.0))
        c -= lr * (gc / n)
    return BetaCalibrator(a=round(a, 6), b=round(b, 6), c=round(c, 6), support_n=n, score_min=float(min(probs)), score_max=float(max(probs)))


def fit_isotonic(scores: Sequence[float], labels: Sequence[int]) -> IsotonicCalibrator:
    """Pool Adjacent Violators Algorithm (PAVA) — pure Python monotonic calibration."""
    n = len(scores)
    if n < 20 or len(set(labels)) < 2:
        raise ValueError("need >=20 calibration samples spanning both classes")
    pairs = sorted((float(s), int(y)) for s, y in zip(scores, labels, strict=True))
    # Merge identical x values first.
    blocks: list[list[float]] = []  # [sum_y, count, x_max, x_min]
    for x, y in pairs:
        if blocks and x == blocks[-1][2]:
            blocks[-1][0] += y
            blocks[-1][1] += 1.0
        else:
            blocks.append([float(y), 1.0, x, x])
        while len(blocks) >= 2 and (blocks[-2][0] / blocks[-2][1]) > (blocks[-1][0] / blocks[-1][1]):
            b2 = blocks.pop()
            blocks[-1][0] += b2[0]
            blocks[-1][1] += b2[1]
            blocks[-1][2] = b2[2]
    xs = tuple(0.5 * (b[2] + b[3]) for b in blocks)
    ys = tuple(b[0] / b[1] for b in blocks)
    return IsotonicCalibrator(xs=xs, ys=ys, support_n=n, score_min=pairs[0][0], score_max=pairs[-1][0])


def conformal_threshold(nonconformity_scores: Sequence[float], *, alpha: float = 0.10) -> float:
    """Finite-sample split conformal quantile q_{1-alpha} (exchangeability assumption)."""
    n = len(nonconformity_scores)
    if n == 0:
        raise ValueError("empty calibration nonconformity scores")
    if not 0.0 < alpha < 1.0:
        raise ValueError("alpha must be in (0, 1)")
    ordered = sorted(float(x) for x in nonconformity_scores)
    rank = min(n, max(1, math.ceil((1.0 - alpha) * (n + 1))))
    return ordered[rank - 1]


def safe_calibrated_confidence(
    raw_score: float,
    calibrator: PlattCalibrator | TemperatureCalibrator | BetaCalibrator | IsotonicCalibrator | None,
    *,
    has_missing_primary: bool = False,
    has_stale: bool = False,
    has_contradiction: bool = False,
    has_corrupted: bool = False,
    ood_score: float = 0.0,
) -> dict[str, Any]:
    """Fail-closed calibrated confidence with explicit degradation under quality/OOD issues."""
    if calibrator is None or has_corrupted or has_contradiction or has_stale:
        reasons = []
        if calibrator is None:
            reasons.append("NO_QUALIFIED_CALIBRATOR")
        if has_corrupted:
            reasons.append("CORRUPTED_EVIDENCE")
        if has_contradiction:
            reasons.append("CONTRADICTORY_EVIDENCE")
        if has_stale:
            reasons.append("STALE_EVIDENCE")
        return {"calibrated_probability": None, "status": "UNCALIBRATED", "reasons": reasons, "degraded": True}

    span = max(calibrator.score_max - calibrator.score_min, 1e-6)
    in_domain = (calibrator.score_min - 0.15 * span) <= raw_score <= (calibrator.score_max + 0.15 * span)
    if not in_domain or ood_score >= 0.75:
        return {
            "calibrated_probability": None,
            "status": "OOD_ABSTAIN",
            "reasons": ["OUT_OF_DISTRIBUTION_SCORE" if not in_domain else "HIGH_OOD_SHIFT"],
            "degraded": True,
        }

    p = calibrator.predict(raw_score)
    reasons = []
    if has_missing_primary:
        p = 0.5 + 0.65 * (p - 0.5)
        reasons.append("MISSING_PRIMARY_PENALTY")
    if ood_score > 0.0:
        shrink = max(0.3, 1.0 - 0.5 * ood_score)
        p = 0.5 + shrink * (p - 0.5)
        reasons.append("SHIFT_UNCERTAINTY_DAMPING")
    return {
        "calibrated_probability": round(_clip01(p), 4),
        "status": "CALIBRATED_DEGRADED" if reasons else "CALIBRATED",
        "method": calibrator.method,
        "support_n": calibrator.support_n,
        "reasons": reasons,
        "degraded": bool(reasons),
    }
