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


@dataclass(frozen=True)
class VennAbersCalibrator:
    """Inductive Venn-Abers probability predictor yielding calibrated [p0, p1] intervals."""

    xs: tuple[float, ...]
    ys: tuple[int, ...]
    support_n: int
    score_min: float
    score_max: float
    method: str = "venn_abers"

    def predict_interval(self, score: float) -> tuple[float, float, float]:
        """Return (point_p, p0, p1) where [p0, p1] is the guaranteed Venn-Abers interval."""
        s = float(score)
        p0 = _pava_query_point(self.xs, self.ys, s, 0)
        p1 = _pava_query_point(self.xs, self.ys, s, 1)
        lo, hi = min(p0, p1), max(p0, p1)
        denom = max(1.0 - lo + hi, 1e-9)
        return _clip01(hi / denom), _clip01(lo), _clip01(hi)

    def predict(self, score: float) -> float:
        return self.predict_interval(score)[0]


@dataclass(frozen=True)
class ShiftAwareEnsembleCalibrator:
    """Cross-validated probability ensemble (Beta + Platt + Venn-Abers) with shift awareness."""

    weights: tuple[float, float, float]  # (beta, platt, venn_abers)
    beta: BetaCalibrator
    platt: PlattCalibrator
    venn_abers: VennAbersCalibrator
    support_n: int
    score_min: float
    score_max: float
    method: str = "ensemble_va_beta_platt"

    def predict_components(self, prob_or_score: float, *, raw_score: float | None = None) -> tuple[float, float, float]:
        sc = float(raw_score if raw_score is not None else _logit(prob_or_score))
        pr = _clip01(prob_or_score if (raw_score is None or 0.0 <= prob_or_score <= 1.0) else _sigmoid(sc))
        return self.beta.predict(pr), self.platt.predict(sc), self.venn_abers.predict(sc)

    def predict(self, prob_or_score: float, *, raw_score: float | None = None) -> float:
        pb, pp, pv = self.predict_components(prob_or_score, raw_score=raw_score)
        wb, wp, wv = self.weights
        return _clip01(wb * pb + wp * pp + wv * pv)

    def epistemic_spread(self, prob_or_score: float, *, raw_score: float | None = None) -> float:
        pb, pp, pv = self.predict_components(prob_or_score, raw_score=raw_score)
        mean = (pb + pp + pv) / 3.0
        var = ((pb - mean) ** 2 + (pp - mean) ** 2 + (pv - mean) ** 2) / 3.0
        return math.sqrt(max(0.0, var))


def _pava_query_point(xs: tuple[float, ...], ys: tuple[int, ...], x_new: float, y_new: int) -> float:
    """Evaluate exact PAVA pooled probability at augmented sample (x_new, y_new)."""
    pairs = sorted([*zip(xs, ys, strict=True), (float(x_new), int(y_new))], key=lambda p: p[0])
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
    for sy, cnt, x_max, x_min in blocks:
        if x_min <= x_new <= x_max:
            return sy / cnt
    return blocks[-1][0] / blocks[-1][1]


def fit_venn_abers(scores: Sequence[float], labels: Sequence[int]) -> VennAbersCalibrator:
    """Fit an inductive Venn-Abers calibrator (zero hyperparameters, exact probability interval)."""
    n = len(scores)
    if n < 20 or len(set(labels)) < 2:
        raise ValueError("need >=20 calibration samples spanning both classes")
    pairs = sorted((float(s), int(y)) for s, y in zip(scores, labels, strict=True))
    return VennAbersCalibrator(
        xs=tuple(p[0] for p in pairs),
        ys=tuple(p[1] for p in pairs),
        support_n=n,
        score_min=pairs[0][0],
        score_max=pairs[-1][0],
    )


def _kde_density_ratios(src_x: list[float], tgt_x: list[float], *, bw_scale: float = 1.0, cap: float = 5.0) -> list[float]:
    """Bounded Gaussian KDE covariate-shift density ratio w(x) = p_tgt(x) / p_src(x)."""
    ns = len(src_x)
    nt = len(tgt_x)
    ms = sum(src_x) / ns
    sd = max(math.sqrt(sum((x - ms) ** 2 for x in src_x) / ns), 0.20)
    bw = max(0.15, 1.06 * sd * (ns ** -0.2) * bw_scale)
    inv_2bw2 = 0.5 / (bw * bw)
    # Subsample target deterministically to bound cost at O(ns * 200).
    step = max(1, nt // 200)
    tgt_sub = tgt_x[::step]
    ratios: list[float] = []
    for x in src_x:
        ps = sum(math.exp(-min(40.0, ((x - s) ** 2) * inv_2bw2)) for s in src_x) / ns
        pt = sum(math.exp(-min(40.0, ((x - t) ** 2) * inv_2bw2)) for t in tgt_sub) / len(tgt_sub)
        ratios.append(max(1.0 / cap, min(cap, pt / max(ps, 1e-6))))
    mean_w = sum(ratios) / ns
    return [r / max(mean_w, 1e-6) for r in ratios]


def adapt_prior_shift(probs: Sequence[float], *, source_prior: float, target_probs: Sequence[float] | None = None, steps: int = 20) -> list[float]:
    """Saerens-Latinne-Decaestecker (2002) EM label-shift prior correction (unlabeled target!)."""
    ps0 = max(1e-4, min(1.0 - 1e-4, source_prior))
    ref = list(target_probs if target_probs is not None and len(target_probs) >= 20 else probs)
    pt = ps0
    for _ in range(steps):
        num_sum = 0.0
        for p in ref:
            pc = _clip01(p)
            a = (pt / ps0) * pc
            b = ((1.0 - pt) / (1.0 - ps0)) * (1.0 - pc)
            num_sum += a / max(a + b, 1e-12)
        pt = max(1e-4, min(1.0 - 1e-4, num_sum / len(ref)))
    out: list[float] = []
    for p in probs:
        pc = _clip01(p)
        a = (pt / ps0) * pc
        b = ((1.0 - pt) / (1.0 - ps0)) * (1.0 - pc)
        out.append(_clip01(a / max(a + b, 1e-12)))
    return out


@dataclass(frozen=True)
class ShiftAwareVennAbersCalibrator:
    """Importance-weighted inductive Venn-Abers calibrator under covariate shift."""

    xs: tuple[float, ...]
    ys: tuple[int, ...]
    weights: tuple[float, ...]
    support_n: int
    score_min: float
    score_max: float
    method: str = "shift_aware_venn_abers"

    def _wpava_query(self, x_new: float, y_new: int) -> float:
        pairs = sorted([*zip(self.xs, self.ys, self.weights, strict=True), (float(x_new), int(y_new), 1.0)], key=lambda p: p[0])
        blocks: list[list[float]] = []  # [sum_wy, sum_w, x_max, x_min]
        for x, y, wt in pairs:
            if blocks and x == blocks[-1][2]:
                blocks[-1][0] += wt * y
                blocks[-1][1] += wt
            else:
                blocks.append([wt * y, wt, x, x])
            while len(blocks) >= 2 and (blocks[-2][0] / blocks[-2][1]) > (blocks[-1][0] / blocks[-1][1]):
                b2 = blocks.pop()
                blocks[-1][0] += b2[0]
                blocks[-1][1] += b2[1]
                blocks[-1][2] = b2[2]
        for swy, sw, x_max, x_min in blocks:
            if x_min <= x_new <= x_max:
                return swy / max(sw, 1e-9)
        return blocks[-1][0] / max(blocks[-1][1], 1e-9)

    def predict(self, score: float) -> float:
        p0 = self._wpava_query(float(score), 0)
        p1 = self._wpava_query(float(score), 1)
        lo, hi = min(p0, p1), max(p0, p1)
        return _clip01(hi / max(1.0 - lo + hi, 1e-9))


def fit_shift_aware_venn_abers(
    scores: Sequence[float],
    labels: Sequence[int],
    *,
    target_scores: Sequence[float] | None = None,
) -> ShiftAwareVennAbersCalibrator:
    """Fit KDE importance-weighted Venn-Abers calibrator adapting to covariate shift."""
    n = len(scores)
    if n < 20 or len(set(labels)) < 2:
        raise ValueError("need >=20 calibration samples spanning both classes")
    sc_f = [float(s) for s in scores]
    ws = _kde_density_ratios(sc_f, [float(s) for s in target_scores]) if (target_scores is not None and len(target_scores) >= 20) else [1.0] * n
    triples = sorted(zip(sc_f, [int(y) for y in labels], ws, strict=True), key=lambda t: t[0])
    return ShiftAwareVennAbersCalibrator(
        xs=tuple(t[0] for t in triples),
        ys=tuple(t[1] for t in triples),
        weights=tuple(t[2] for t in triples),
        support_n=n,
        score_min=triples[0][0],
        score_max=triples[-1][0],
    )


def fit_shift_aware_beta(
    probs: Sequence[float],
    labels: Sequence[int],
    *,
    target_probs: Sequence[float] | None = None,
    l2: float = 0.015,
    steps: int = 320,
) -> BetaCalibrator:
    """Importance-weighted Beta calibration adapting to unlabeled target covariate shift."""
    n = len(probs)
    if n < 20 or len(set(labels)) < 2:
        raise ValueError("need >=20 calibration samples spanning both classes")
    src_l = [_logit(p) for p in probs]
    if target_probs is not None and len(target_probs) >= 20:
        tgt_l = [_logit(p) for p in target_probs]
        m_s = sum(src_l) / n
        sd_s = max(math.sqrt(sum((x - m_s) ** 2 for x in src_l) / n), 0.25)
        m_t = sum(tgt_l) / len(tgt_l)
        sd_t = max(math.sqrt(sum((x - m_t) ** 2 for x in tgt_l) / len(tgt_l)), 0.25)
        raw_w = []
        for x in src_l:
            lt = -0.5 * ((x - m_t) / sd_t) ** 2 - math.log(sd_t)
            ls = -0.5 * ((x - m_s) / sd_s) ** 2 - math.log(sd_s)
            raw_w.append(max(0.25, min(4.0, math.exp(max(-4.0, min(4.0, lt - ls))))))
        mean_w = sum(raw_w) / n
        weights = [w / mean_w for w in raw_w]
    else:
        weights = [1.0] * n

    a, b, c = 1.0, 1.0, 0.0
    lr = 0.08
    for _ in range(steps):
        ga = gb = gc = 0.0
        for pv, y, wt in zip(probs, labels, weights, strict=True):
            p = _clip01(pv)
            lp = math.log(p)
            lnp = -math.log(1.0 - p)
            err = (_sigmoid(a * lp + b * lnp + c) - int(y)) * wt
            ga += err * lp
            gb += err * lnp
            gc += err
        a -= lr * (ga / n + l2 * (a - 1.0))
        b -= lr * (gb / n + l2 * (b - 1.0))
        c -= lr * (gc / n)
    return BetaCalibrator(
        a=round(a, 6), b=round(b, 6), c=round(c, 6), support_n=n,
        score_min=float(min(probs)), score_max=float(max(probs)),
        method="shift_aware_beta" if target_probs is not None else "beta",
    )


def fit_calibration_ensemble(
    scores: Sequence[float],
    raw_probs: Sequence[float],
    labels: Sequence[int],
    *,
    target_probs: Sequence[float] | None = None,
) -> ShiftAwareEnsembleCalibrator:
    """5-fold CV NLL-weighted ensemble of shift-aware Beta, Platt, and Venn-Abers."""
    n = len(scores)
    if n < 40 or n != len(raw_probs) or n != len(labels) or len(set(labels)) < 2:
        raise ValueError("need >=40 matched samples spanning both classes")
    nlls = [0.0, 0.0, 0.0]
    folds = 5
    for f in range(folds):
        tr_idx = [i for i in range(n) if i % folds != f]
        va_idx = [i for i in range(n) if i % folds == f]
        if len({labels[i] for i in tr_idx}) < 2:
            continue
        fb = fit_shift_aware_beta([raw_probs[i] for i in tr_idx], [labels[i] for i in tr_idx])
        fp = fit_platt([scores[i] for i in tr_idx], [labels[i] for i in tr_idx])
        fv = fit_venn_abers([scores[i] for i in tr_idx], [labels[i] for i in tr_idx])
        for i in va_idx:
            y = int(labels[i])
            for k, pk in enumerate((fb.predict(raw_probs[i]), fp.predict(scores[i]), fv.predict(scores[i]))):
                pc = _clip01(pk)
                nlls[k] -= y * math.log(pc) + (1 - y) * math.log(1.0 - pc)
    min_n = min(nlls)
    raw_w = [math.exp(max(-20.0, -0.5 * (v - min_n))) for v in nlls]
    ws = tuple(rw / sum(raw_w) for rw in raw_w)
    beta_f = fit_shift_aware_beta(raw_probs, labels, target_probs=target_probs)
    platt_f = fit_platt(scores, labels)
    va_f = fit_venn_abers(scores, labels)
    return ShiftAwareEnsembleCalibrator(
        weights=(round(ws[0], 4), round(ws[1], 4), round(ws[2], 4)),
        beta=beta_f, platt=platt_f, venn_abers=va_f,
        support_n=n, score_min=float(min(scores)), score_max=float(max(scores)),
    )


def adaptive_conformal_threshold(
    scores: Sequence[float],
    labels: Sequence[int],
    *,
    alpha: float = 0.10,
    gamma: float = 0.05,
) -> tuple[float, float]:
    """Gibbs-Candes Adaptive Conformal Inference (ACI) returning (final_q, empirical_coverage)."""
    if len(scores) < 10 or len(scores) != len(labels):
        raise ValueError("need >=10 matched scores and labels")
    a_t = alpha
    hits = 0
    window: list[float] = []
    q_t = 1.0
    for sc, y in zip(scores, labels, strict=True):
        if len(window) >= 5:
            q_t = conformal_threshold(window, alpha=max(0.01, min(0.99, a_t)))
        err = 0.0 if abs(float(y) - float(sc)) <= q_t else 1.0
        hits += int(err == 0.0)
        window.append(abs(float(y) - float(sc)))
        if len(window) > 128:
            window.pop(0)
        a_t = max(0.01, min(0.50, a_t + gamma * (alpha - err)))
    return round(q_t, 4), round(hits / len(labels), 4)


def group_conformal_thresholds(
    nonconformity_by_group: dict[str, Sequence[float]],
    *,
    alpha: float = 0.10,
) -> dict[str, float]:
    """Group-conditional finite-sample split conformal quantiles (e.g., banking vs telecom)."""
    return {
        grp: round(conformal_threshold(vals, alpha=alpha), 4)
        for grp, vals in sorted(nonconformity_by_group.items())
        if len(vals) > 0
    }


def safe_calibrated_confidence(
    raw_score: float,
    calibrator: (
        PlattCalibrator
        | TemperatureCalibrator
        | BetaCalibrator
        | IsotonicCalibrator
        | VennAbersCalibrator
        | ShiftAwareVennAbersCalibrator
        | ShiftAwareEnsembleCalibrator
        | None
    ),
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
    aleatoric = p * (1.0 - p)
    epistemic = 0.0
    interval: tuple[float, float] | None = None
    if isinstance(calibrator, VennAbersCalibrator):
        p, lo_va, hi_va = calibrator.predict_interval(raw_score)
        epistemic = hi_va - lo_va
        interval = (round(lo_va, 4), round(hi_va, 4))
    elif isinstance(calibrator, ShiftAwareEnsembleCalibrator):
        epistemic = calibrator.epistemic_spread(raw_score, raw_score=raw_score)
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
        "aleatoric_variance": round(aleatoric, 5),
        "epistemic_uncertainty": round(epistemic, 5),
        **({"probability_interval": list(interval)} if interval is not None else {}),
        "reasons": reasons,
        "degraded": bool(reasons),
    }
