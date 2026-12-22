"""Phase 9 validated local forecasting with rolling-origin selection against persistence.

Preserves persistence as the mandatory benchmark baseline. Adopts an advanced
forecaster (Holt damped trend or seasonal decomposition + damped trend) ONLY
when rolling-origin backtesting demonstrates strictly lower error than persistence.
Never claims guaranteed future outcomes or prediction of unseen cyberattacks.
"""

from __future__ import annotations

import math
from statistics import median
from typing import Any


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
    if len(residuals) < 16:
        return False
    half = len(residuals) // 2
    old_abs = [abs(r) for r in residuals[:half]]
    new_abs = [abs(r) for r in residuals[half:]]
    old_med = median(old_abs)
    old_mad = max(1.4826 * median(abs(x - old_med) for x in old_abs), 1e-6)
    return (median(new_abs) - old_med) > max(3.0 * old_mad, 0.5 * max(old_med, 1.0))


def _persistence_predict(prefix: list[float], horizon: int) -> float:
    return prefix[-1]


def _holt_damped_predict(prefix: list[float], horizon: int, *, alpha: float = 0.65, beta: float = 0.35, phi: float = 0.96) -> float:
    level = prefix[0]
    trend = (prefix[min(3, len(prefix) - 1)] - prefix[0]) / max(1, min(3, len(prefix) - 1))
    for v in prefix[1:]:
        prev_level = level
        level = alpha * v + (1.0 - alpha) * (level + phi * trend)
        trend = beta * (level - prev_level) + (1.0 - beta) * phi * trend
    damping_sum = sum(phi ** h for h in range(1, horizon + 1))
    return level + damping_sum * trend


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
    overall = median(prefix)
    phase_offsets = []
    for phase in range(period):
        pts = [prefix[i] - overall for i in range(phase, n, period)]
        phase_offsets.append(median(pts) if pts else 0.0)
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


def _rolling_origin_backtest(
    values: list[float],
    predictor,
    *,
    horizon: int,
    min_train: int = 16,
) -> dict[str, Any]:
    n = len(values)
    start = max(min_train, n - 48)
    residuals: list[float] = []
    abs_errors: list[float] = []
    sq_errors: list[float] = []
    for origin in range(start, n - horizon + 1):
        prefix = values[:origin]
        target = values[origin + horizon - 1]
        pred = predictor(prefix, horizon)
        err = target - pred
        residuals.append(err)
        abs_errors.append(abs(err))
        sq_errors.append(err * err)
    if not abs_errors:
        return {
            "n_origins": 0, "selection_samples": 0, "eval_samples": 0,
            "selection_mae": float("inf"), "mae": float("inf"), "rmse": float("inf"),
            "q90_radius": 0.0, "coverage_90": 0.0, "mean_width_90": 0.0,
            "winkler_score_90": float("inf"), "drift": False,
        }
    drift = _detect_concept_drift(residuals)
    # Strict causal sequential Adaptive Conformal Inference (ACI, Gibbs & Candes 2021)
    # with local-window undercoverage recovery, jump/volatility-clustering guard,
    # and proper Winkler 90% interval score (alpha=0.10).
    # Model selection uses ONLY [:half]; out-of-sample evaluation uses ONLY [half:].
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
    for idx in range(half, len(abs_errors)):
        prior_res = residuals[:idx]
        prior_abs = abs_errors[:idx]
        q_level = min(0.995, max(0.50, 1.0 - alpha_t))
        rad = _conformal_quantile(prior_abs, q_level)
        recent_n = max(4, min(6, len(prior_abs) // 2))
        recent_abs = prior_abs[-recent_n:]
        hist_mae = sum(prior_abs) / len(prior_abs)
        recent_mae = sum(recent_abs) / len(recent_abs)
        vol_shift = hist_mae > 1e-9 and (recent_mae / hist_mae) >= 1.25
        jump_tail = prior_abs[-min(4, len(prior_abs)) :]
        jump_spike = max(jump_tail) > 1.35 * max(rad, 1e-9)
        undercovering = alpha_t < (0.85 * alpha)
        if _detect_concept_drift(prior_res) or vol_shift or jump_spike or undercovering:
            rad = max(rad, _conformal_quantile(recent_abs, q_level))
            if jump_spike:
                # Step/jump resilience: scale interval smoothly toward recent regime amplitude
                rad = max(rad, 1.20 * max(jump_tail))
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
    final_q = min(0.995, max(0.50, 1.0 - alpha_t))
    q90 = _conformal_quantile(abs_errors, final_q)
    recent_tail = abs_errors[-max(4, min(6, len(abs_errors) // 2)) :]
    if (
        drift
        or alpha_t < (0.85 * alpha)
        or (sum(abs_errors) > 1e-9 and (sum(recent_tail) / len(recent_tail)) >= 1.25 * (sum(abs_errors) / len(abs_errors)))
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
        bt_pers = _rolling_origin_backtest(clean, _persistence_predict, horizon=h)
        h_method = selected
        h_fn = chosen_fn
        bt = bt_pers if selected == "persistence" else _rolling_origin_backtest(clean, chosen_fn, horizon=h)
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
