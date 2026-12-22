"""Phase 9 validated local forecasting with rolling-origin selection against persistence.

Preserves persistence as the mandatory benchmark baseline. Adopts an advanced
forecaster (Holt damped trend or seasonal decomposition + damped trend) ONLY
when rolling-origin backtesting demonstrates strictly lower error than persistence.
Never claims guaranteed future outcomes or prediction of unseen cyberattacks.
"""

from __future__ import annotations

from bisect import insort
import math
from typing import Any


def _fast_median(values: list[float]) -> float:
    """Fast median over a non-empty list of floats (avoids statistics.median overhead)."""
    n = len(values)
    s = sorted(values)
    m = n >> 1
    return s[m] if (n & 1) else 0.5 * (s[m - 1] + s[m])


def _clean_series(values: list[float | None]) -> tuple[list[float], list[int], float]:
    """Validate finite numeric samples without silently zero-filling gaps."""
    if not isinstance(values, list) or not values:
        raise ValueError("values must be a non-empty list")
    observed_vals: list[float] = []
    observed_idx: list[int] = []
    missing = 0
    for i, v in enumerate(values):
        if v is None:
            missing += 1
            continue
        if type(v) not in (int, float) or not math.isfinite(v):
            raise ValueError("non-finite forecast input")
        observed_vals.append(float(v))
        observed_idx.append(i)
    return observed_vals, observed_idx, missing / len(values)


def _detect_concept_drift(residuals: list[float]) -> bool:
    """Detect abrupt residual regime shift via split-half median shift."""
    n = len(residuals)
    if n < 16:
        return False
    half = n >> 1
    old_abs = sorted(abs(r) for r in residuals[:half])
    m_old = half >> 1
    old_med = old_abs[m_old] if (half & 1) else 0.5 * (old_abs[m_old - 1] + old_abs[m_old])
    old_devs = sorted(abs(x - old_med) for x in old_abs)
    old_mad = max(1.4826 * (old_devs[m_old] if (half & 1) else 0.5 * (old_devs[m_old - 1] + old_devs[m_old])), 1e-6)
    new_abs = sorted(abs(r) for r in residuals[half:])
    n_new = n - half
    m_new = n_new >> 1
    new_med = new_abs[m_new] if (n_new & 1) else 0.5 * (new_abs[m_new - 1] + new_abs[m_new])
    return (new_med - old_med) > max(3.0 * old_mad, 0.5 * max(old_med, 1.0))


def _persistence_predict(prefix: list[float], horizon: int) -> float:
    return prefix[-1]


def _holt_damped_predict(prefix: list[float], horizon: int, *, alpha: float = 0.65, beta: float = 0.35, phi: float = 0.96) -> float:
    level = prefix[0]
    trend = (prefix[min(3, len(prefix) - 1)] - prefix[0]) / max(1, min(3, len(prefix) - 1))
    one_m_a = 1.0 - alpha
    one_m_b = 1.0 - beta
    for v in prefix[1:]:
        prev_level = level
        level = alpha * v + one_m_a * (level + phi * trend)
        trend = beta * (level - prev_level) + one_m_b * phi * trend
    damping_sum = sum(phi ** h for h in range(1, horizon + 1))
    return level + damping_sum * trend


def _holt_damped_origin_preds(
    values: list[float],
    start: int,
    horizon: int,
    *,
    alpha: float = 0.65,
    beta: float = 0.35,
    phi: float = 0.96,
) -> list[float]:
    """O(N) incremental Holt-damped predictions for every rolling origin in [start, len(values)-horizon].

    Mathematically identical to calling _holt_damped_predict(values[:origin], horizon) per origin.
    """
    n = len(values)
    end_origin = n - horizon + 1
    if start >= end_origin:
        return []
    level = values[0]
    trend = (values[min(3, start - 1)] - values[0]) / max(1, min(3, start - 1))
    one_m_a = 1.0 - alpha
    one_m_b = 1.0 - beta
    damping_sum = sum(phi ** h for h in range(1, horizon + 1))
    # Advance state up to values[start - 1]
    for i in range(1, start):
        v = values[i]
        prev_level = level
        level = alpha * v + one_m_a * (level + phi * trend)
        trend = beta * (level - prev_level) + one_m_b * phi * trend
    preds: list[float] = [level + damping_sum * trend]
    for origin in range(start + 1, end_origin):
        v = values[origin - 1]
        prev_level = level
        level = alpha * v + one_m_a * (level + phi * trend)
        trend = beta * (level - prev_level) + one_m_b * phi * trend
        preds.append(level + damping_sum * trend)
    return preds


def _detect_seasonality(values: list[float], candidate_periods: tuple[int, ...] = (12, 24, 6)) -> int | None:
    n = len(values)
    if n < 16:
        return None
    # Remove linear trend before computing lag autocorrelation so ramps are not misclassified as seasonal.
    t_mean = (n - 1) / 2.0
    y_mean = sum(values) / n
    t_centered = [i - t_mean for i in range(n)]
    t_denom = sum(tc * tc for tc in t_centered)
    slope = sum(tc * (y - y_mean) for tc, y in zip(t_centered, values, strict=True)) / max(t_denom, 1e-12)
    detrended = [(y - y_mean) - slope * tc for y, tc in zip(values, t_centered, strict=True)]
    denom = sum(d * d for d in detrended)
    if denom <= 1e-9:
        return None
    best_p, best_acf = None, 0.35
    for p in candidate_periods:
        if n < 2 * p + 4:
            continue
        acf = sum(detrended[i] * detrended[i + p] for i in range(n - p)) / denom
        if acf > best_acf:
            best_acf = acf
            best_p = p
    return best_p


def _seasonal_trend_predict(prefix: list[float], horizon: int, *, period: int) -> float:
    n = len(prefix)
    # Estimate robust seasonal component per phase using median over available cycles.
    overall = _fast_median(prefix)
    phase_offsets = [
        (_fast_median(prefix[phase:n:period]) - overall) if phase < n else 0.0
        for phase in range(period)
    ]
    deseason = [prefix[i] - phase_offsets[i % period] for i in range(n)]
    base_pred = _holt_damped_predict(deseason, horizon, alpha=0.30, beta=0.10, phi=0.80)
    target_phase = (n - 1 + horizon) % period
    return base_pred + phase_offsets[target_phase]


def _conformal_quantile(abs_errors: list[float], level: float = 0.90) -> float:
    """Finite-sample valid split-conformal quantile: ceil(level * (n + 1)) / n."""
    n = len(abs_errors)
    if n == 0:
        return 0.0
    ordered = sorted(abs_errors)
    idx = min(n - 1, max(0, math.ceil(level * (n + 1)) - 1))
    return ordered[idx]


def _conformal_quantile_sorted(ordered: list[float], level: float = 0.90) -> float:
    n = len(ordered)
    if n == 0:
        return 0.0
    idx = min(n - 1, max(0, math.ceil(level * (n + 1)) - 1))
    return ordered[idx]


def _rolling_origin_backtest(
    values: list[float],
    predictor,
    *,
    horizon: int,
    min_train: int = 16,
) -> dict[str, Any]:
    n = len(values)
    start = max(min_train, n - 48)
    end_origin = n - horizon + 1
    if start >= end_origin:
        return {
            "n_origins": 0, "selection_samples": 0, "eval_samples": 0,
            "selection_mae": float("inf"), "mae": float("inf"), "rmse": float("inf"),
            "q90_radius": 0.0, "coverage_90": 0.0, "mean_width_90": 0.0,
            "winkler_score_90": float("inf"), "drift": False,
        }
    if predictor is _persistence_predict:
        preds = [values[origin - 1] for origin in range(start, end_origin)]
    elif predictor is _holt_damped_predict:
        preds = _holt_damped_origin_preds(values, start, horizon)
    else:
        preds = [predictor(values[:origin], horizon) for origin in range(start, end_origin)]

    residuals = [values[start + i + horizon - 1] - pred for i, pred in enumerate(preds)]
    abs_errors = [abs(err) for err in residuals]
    sq_errors = [err * err for err in residuals]

    drift = _detect_concept_drift(residuals)
    # Strict causal sequential Adaptive Conformal Inference (ACI, Gibbs & Candes 2021)
    # with O(1) incremental sorted quantile & running sum (bit-for-bit identical to full re-sort).
    half = max(6, len(abs_errors) // 2)
    sel_abs = abs_errors[:half]
    eval_abs = abs_errors[half:] if half < len(abs_errors) else abs_errors
    eval_sq = sq_errors[half:] if half < len(sq_errors) else sq_errors
    covered = 0
    evaluated = 0
    widths: list[float] = []
    winklers: list[float] = []
    alpha = 0.10
    alpha_t = alpha
    gamma = 0.08
    sorted_prior_abs = sorted(abs_errors[:half])
    prior_sum = sum(sorted_prior_abs)
    for idx in range(half, len(abs_errors)):
        q_level = min(0.995, max(0.50, 1.0 - alpha_t))
        rad = _conformal_quantile_sorted(sorted_prior_abs, q_level)
        recent_n = max(4, min(6, idx // 2))
        recent_abs = abs_errors[idx - recent_n : idx]
        hist_mae = prior_sum / idx
        recent_mae = sum(recent_abs) / recent_n
        vol_shift = hist_mae > 1e-9 and (recent_mae / hist_mae) >= 1.25
        jump_n = min(4, idx)
        jump_max = max(abs_errors[idx - jump_n : idx])
        jump_spike = jump_max > 1.35 * max(rad, 1e-9)
        undercovering = alpha_t < (0.85 * alpha)
        if vol_shift or jump_spike or undercovering or _detect_concept_drift(residuals[:idx]):
            rad = max(rad, _conformal_quantile(recent_abs, q_level))
            if jump_spike:
                rad = max(rad, 1.20 * jump_max)
        width = 2.0 * rad
        widths.append(width)
        ae = abs_errors[idx]
        penalty = (2.0 / alpha) * max(0.0, ae - rad)
        winklers.append(width + penalty)
        miss = 1.0 if ae > rad else 0.0
        if miss == 0.0:
            covered += 1
        alpha_t = min(0.25, max(0.002, alpha_t + gamma * (alpha - miss)))
        evaluated += 1
        insort(sorted_prior_abs, ae)
        prior_sum += ae
    final_q = min(0.995, max(0.50, 1.0 - alpha_t))
    q90 = _conformal_quantile_sorted(sorted_prior_abs, final_q)
    recent_tail = abs_errors[-max(4, min(6, len(abs_errors) // 2)) :]
    if (
        drift
        or alpha_t < (0.85 * alpha)
        or (prior_sum > 1e-9 and (sum(recent_tail) / len(recent_tail)) >= 1.25 * (prior_sum / len(abs_errors)))
    ):
        q90 = max(q90, _conformal_quantile(recent_tail, final_q))
    cov90 = covered / max(1, evaluated)
    return {
        "n_origins": len(abs_errors),
        "selection_samples": len(sel_abs),
        "eval_samples": evaluated,
        "selection_mae": sum(sel_abs) / max(1, len(sel_abs)),
        "mae": sum(eval_abs) / max(1, len(eval_abs)),
        "rmse": math.sqrt(sum(eval_sq) / max(1, len(eval_sq))),
        "q90_radius": q90,
        "coverage_90": round(cov90, 4),
        "mean_width_90": round(sum(widths) / max(1, len(widths)), 6),
        "winkler_score_90": round(sum(winklers) / max(1, len(winklers)), 6),
        "drift": drift,
    }


def forecast_series(
    values: list[float | None],
    *,
    step_seconds: int = 300,
    horizons: tuple[int, ...] = (1, 3, 6),
    seasonal_period: int | None = None,
    lower_bound: float | None = 0.0,
    upper_bound: float | None = None,
) -> dict[str, Any]:
    """Run rolling-origin evaluation and select an advanced model only if it beats persistence."""
    clean, _, missing_ratio = _clean_series(values)
    if missing_ratio > 0.30 or len(clean) < 24:
        return {
            "state": "insufficient_data",
            "observed_points": len(clean),
            "missing_ratio": round(missing_ratio, 4),
            "selected_method": None,
            "horizons": {},
        }

    # Causal prefix boundary: detect seasonality and choose candidate model strictly
    # from historical selection prefix without peeking into out-of-sample evaluation tail.
    eval_tail = max(6, (len(clean) - 16) // 2)
    causal_prefix = clean[: max(16, len(clean) - eval_tail)]
    detected_period = seasonal_period if seasonal_period is not None else _detect_seasonality(causal_prefix)
    candidates: dict[str, Any] = {
        "persistence": _persistence_predict,
        "holt_damped": _holt_damped_predict,
    }
    if detected_period is not None and len(clean) >= 2 * detected_period + 6:
        candidates["seasonal_trend"] = lambda pref, h, p=detected_period: _seasonal_trend_predict(pref, h, period=p)

    # Evaluate primary 1-step rolling-origin accuracy on the causal selection half ONLY
    eval_h1 = {name: _rolling_origin_backtest(clean, fn, horizon=1) for name, fn in candidates.items()}
    pers_mae = eval_h1["persistence"]["selection_mae"]
    selected = "persistence"
    best_mae = pers_mae
    for name in ("holt_damped", "seasonal_trend"):
        if name in eval_h1:
            cand_mae = eval_h1[name]["selection_mae"]
            # Require measurable improvement (>= 2% MAE reduction) over persistence on causal selection half!
            if cand_mae < best_mae and (pers_mae == 0 or (pers_mae - cand_mae) / pers_mae >= 0.02):
                best_mae = cand_mae
                selected = name

    chosen_fn = candidates[selected]
    horizon_reports: dict[str, dict[str, Any]] = {}
    any_drift = False
    for h in horizons:
        if h < 1 or len(clean) - h < 16:
            continue
        bt_pers = eval_h1["persistence"] if h == 1 else _rolling_origin_backtest(clean, _persistence_predict, horizon=h)
        h_method = selected
        h_fn = chosen_fn
        if selected == "persistence":
            bt = bt_pers
        elif h == 1:
            bt = eval_h1[selected]
        else:
            bt = _rolling_origin_backtest(clean, chosen_fn, horizon=h)
        # Preserve persistence as per-horizon fallback whenever the advanced method does not
        # independently improve causal selection-half MAE by >= 2% at this horizon!
        if h_method != "persistence" and not (
            bt["selection_mae"] < bt_pers["selection_mae"]
            and (bt_pers["selection_mae"] == 0 or (bt_pers["selection_mae"] - bt["selection_mae"]) / bt_pers["selection_mae"] >= 0.02)
        ):
            h_method = "persistence"
            h_fn = _persistence_predict
            bt = bt_pers
        est = float(h_fn(clean, h))
        radius = bt["q90_radius"] * (1.25 if bt["drift"] else 1.0)
        any_drift = any_drift or bt["drift"]
        lo = est - radius
        hi = est + radius
        if lower_bound is not None:
            est = max(lower_bound, est)
            lo = max(lower_bound, lo)
        if upper_bound is not None:
            est = min(upper_bound, est)
            hi = min(upper_bound, hi)
        horizon_reports[f"{h * step_seconds}s"] = {
            "steps": h,
            "horizon_seconds": h * step_seconds,
            "method_used": h_method,
            "estimate": round(est, 6),
            "lower_90": round(lo, 6),
            "upper_90": round(hi, 6),
            "interval_width_90": round(hi - lo, 6),
            "mean_backtest_width_90": bt["mean_width_90"],
            "persistence_mean_width_90": bt_pers["mean_width_90"],
            "width_ratio_vs_persistence": round(
                bt["mean_width_90"] / max(bt_pers["mean_width_90"], 1e-9), 4
            ) if bt_pers["mean_width_90"] > 0 else 1.0,
            "winkler_score_90": bt["winkler_score_90"],
            "persistence_winkler_score_90": bt_pers["winkler_score_90"],
            "winkler_improvement_vs_persistence": round(
                (bt_pers["winkler_score_90"] - bt["winkler_score_90"]) / max(bt_pers["winkler_score_90"], 1e-9), 4
            ) if bt_pers["winkler_score_90"] > 0 else 0.0,
            "backtest_mae": round(bt["mae"], 6),
            "backtest_rmse": round(bt["rmse"], 6),
            "persistence_mae": round(bt_pers["mae"], 6),
            "mae_improvement_vs_persistence": round(
                (bt_pers["mae"] - bt["mae"]) / max(bt_pers["mae"], 1e-9), 4
            ) if bt_pers["mae"] > 0 else 0.0,
            "empirical_coverage_90": bt["coverage_90"],
            "persistence_coverage_90": bt_pers["coverage_90"],
            "backtest_origins_total": bt["n_origins"],
            "selection_samples": bt["selection_samples"],
            "causal_eval_samples": bt["eval_samples"],
            "causal_evaluation": True,
            "concept_drift": bt["drift"],
        }

    return {
        "state": "empirical",
        "observed_points": len(clean),
        "missing_ratio": round(missing_ratio, 4),
        "detected_seasonal_period": detected_period,
        "selected_method": selected,
        "concept_drift": any_drift,
        "candidate_h1_mae": {k: round(v["mae"], 6) for k, v in eval_h1.items()},
        "horizons": horizon_reports,
    }
