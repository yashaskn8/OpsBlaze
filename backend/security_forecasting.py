"""Phase 9 validated local forecasting with rolling-origin selection against persistence.

Preserves persistence as the mandatory benchmark baseline. Adopts an advanced
forecaster (Holt damped trend or seasonal decomposition + damped trend) ONLY
when rolling-origin backtesting demonstrates strictly lower error than persistence.
Never claims guaranteed future outcomes or prediction of unseen cyberattacks.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

Predictor = Callable[[list[float], int], float]

# The public HTTP contract is narrower (500 slots, six horizons). Bound direct
# offline/agent calls as well. 1e100 leaves >100 decimal orders of headroom for
# sums of squared residuals and trend calculations on the largest admitted grid.
MAX_FORECAST_ABS = 1e100
MAX_FORECAST_SLOTS = 4096
MAX_HORIZON = 24
MAX_FORECAST_STEP_SECONDS = 31_622_400


def _operational_number(value: object) -> bool:
    # Compare integer magnitude before any conversion: even an integer that
    # cannot be represented as a float must produce a normal validation error.
    return type(value) in (int, float) and -MAX_FORECAST_ABS <= value <= MAX_FORECAST_ABS


def _fast_median(values: list[float]) -> float:
    """Fast median over a non-empty list of floats (avoids statistics.median overhead)."""
    n = len(values)
    s = sorted(values)
    m = n >> 1
    return s[m] if (n & 1) else 0.5 * (s[m - 1] + s[m])


def _calendar_grid(values: list[float | None]) -> tuple[list[float], list[bool]]:
    """Carry the last value for model input only; never create a scored observation.

    Leading gaps have no prior value and are trimmed. After that, each slot advances
    the model clock, including trailing gaps. The mask distinguishes truth from fill.
    """
    if not isinstance(values, list) or not 1 <= len(values) <= MAX_FORECAST_SLOTS:
        raise ValueError(f"values must contain 1..{MAX_FORECAST_SLOTS} slots")
    grid: list[float] = []
    observed: list[bool] = []
    for value in values:
        if value is None:
            if not grid:
                continue
            grid.append(grid[-1])
            observed.append(False)
        else:
            if not _operational_number(value):
                raise ValueError("forecast input exceeds finite operational range")
            grid.append(float(value))
            observed.append(True)
    return grid, observed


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
    """Empirical absolute-error rank, capped at the observed maximum; not a coverage guarantee."""
    n = len(abs_errors)
    if n == 0:
        return 0.0
    ordered = sorted(abs_errors)
    idx = min(n - 1, max(0, math.ceil(level * (n + 1)) - 1))
    return ordered[idx]


def _project(value: float, lower: float | None, upper: float | None) -> float:
    if lower is not None:
        value = max(lower, value)
    if upper is not None:
        value = min(upper, value)
    return value


@dataclass
class _Calibration:
    # All lists are bounded by the rolling backtest (at most 48 origins).
    residuals: list[float] = field(default_factory=list)
    alpha: float = 0.10

    def admit(self, error: float, covered: bool | None) -> None:
        self.residuals.append(error)
        if covered is not None:
            self.alpha = min(0.25, max(0.002, self.alpha + 0.08 * (0.10 - int(not covered))))

    def radius(self) -> float:
        errors = [abs(r) for r in self.residuals]
        if not errors:
            return 0.0
        level = min(0.995, max(0.50, 1.0 - self.alpha))
        radius = _conformal_quantile(errors, level)
        tail = errors[-max(4, min(6, len(errors) // 2)):]
        if self.alpha < 0.085 or sum(tail) / len(tail) > 1.25 * sum(errors) / len(errors):
            radius = max(radius, _conformal_quantile(tail, level))
        jump = max(errors[-4:])
        if jump > 1.35 * max(radius, 1e-9):
            radius = max(radius, 1.20 * jump)
        return radius * (1.25 if _detect_concept_drift(self.residuals) else 1.0)


def _rolling_origin_backtest(
    grid: list[float], observed: list[bool], predictor: Predictor, *, horizon: int,
    start: int, split: int, lower: float | None = None, upper: float | None = None,
) -> dict[str, Any] | None:
    """At origin t only slots <t are known; h-step truth is at t+h-1.

    Selection truth must precede the first evaluation origin. Targets in missing
    slots are neither scored nor used for calibration. Pending issued predictions
    become usable only when their target slot is available.
    """
    origins = range(start, len(grid) - horizon + 1)
    if predictor is _holt_damped_predict:
        predictions = _holt_damped_origin_preds(grid, start, horizon)
    elif predictor is _persistence_predict:
        predictions = (grid[t - 1] for t in origins)
    else:
        predictions = (predictor(grid[:t], horizon) for t in origins)
    state = _Calibration()
    pending: deque[tuple[int, float, bool | None]] = deque()
    selection: list[float] = []
    errors: list[float] = []
    widths: list[float] = []
    scores: list[float] = []
    covered = 0
    embargoed = 0
    for origin, estimate in zip(origins, predictions, strict=True):
        while pending and pending[0][0] < origin:
            _, error, hit = pending.popleft()
            state.admit(error, hit)
        target = origin + horizon - 1
        if not observed[target]:
            continue
        estimate = _project(estimate, lower, upper)
        error = grid[target] - estimate
        hit = None
        if target < split:
            selection.append(abs(error))
        elif origin >= split:
            # Select/freeze on preceding *matured* outcomes, not adjacent h-step origins.
            if not selection:
                continue
            radius = state.radius()
            lo, hi = _project(estimate - radius, lower, upper), _project(estimate + radius, lower, upper)
            hit = lo <= grid[target] <= hi
            covered += int(hit)
            errors.append(error)
            widths.append(hi - lo)
            scores.append(hi - lo + 20.0 * max(0.0, lo - grid[target], grid[target] - hi))
        else:
            embargoed += 1
        pending.append((target, error, hit))
    # The issued forecast is at t=len(grid), so every backtest truth has now matured.
    for _, error, hit in pending:
        state.admit(error, hit)
    if not errors or not selection:
        return None
    n = len(errors)
    return {
        "n_origins": len(selection) + n, "selection_samples": len(selection), "eval_samples": n,
        "embargoed_origins": embargoed, "selection_mae": sum(selection) / len(selection),
        "mae": sum(map(abs, errors)) / n,
        # hypot scales internally: operationally tiny but nonzero errors must
        # not vanish because their squared values underflow in native units.
        "rmse": math.hypot(*errors) / math.sqrt(n),
        "q90_radius": state.radius(), "coverage_90": round(covered / n, 4),
        "mean_width_90": sum(widths) / n, "winkler_score_90": sum(scores) / n,
        "drift": _detect_concept_drift(state.residuals),
    }


def _relative_to_persistence(value: float, reference: float, *, improvement: bool) -> float | None:
    """Fractional improvement or ratio on the same population, null if undefined.

    Never replace a physical denominator with an arbitrary numerical floor,
    or report a tie when an exact zero reference beats a nonzero error.
    """
    if reference == 0:
        return None
    ratio = (reference - value) / reference if improvement else value / reference
    return round(ratio, 4) if math.isfinite(ratio) else None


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
    grid, observed = _calendar_grid(values)
    points = sum(observed)
    missing_ratio = 1.0 - points / len(values)
    if any(b is not None and not _operational_number(b) for b in (lower_bound, upper_bound)):
        raise ValueError("forecast bounds exceed finite operational range")
    if lower_bound is not None and upper_bound is not None and lower_bound > upper_bound:
        raise ValueError("lower_bound exceeds upper_bound")
    if type(step_seconds) is not int or not 1 <= step_seconds <= MAX_FORECAST_STEP_SECONDS:
        raise ValueError("step_seconds must be between one second and one year")
    if seasonal_period is not None and (type(seasonal_period) is not int or seasonal_period < 2):
        raise ValueError("seasonal_period must be at least two")
    if (not isinstance(horizons, (tuple, list)) or not 1 <= len(horizons) <= MAX_HORIZON
            or any(type(h) is not int or not 1 <= h <= MAX_HORIZON for h in horizons)):
        raise ValueError(f"horizons must contain 1..{MAX_HORIZON} steps in 1..{MAX_HORIZON}")
    base = {
        "state": "insufficient_data", "observed_points": points,
        "missing_ratio": round(missing_ratio, 4), "selected_method": None, "horizons": {},
    }
    if missing_ratio > 0.30 + 1e-12 or points < 24:
        return base
    # Fit seasonality before *any* scoring origin. No validation-tail outcomes are
    # available when choosing this family or measuring the selection-half errors.
    observed_slots = [i for i, present in enumerate(observed) if present]
    start = max(observed_slots[15] + 1, len(grid) - 48)
    split = start + max(6, (len(grid) - start) // 2)
    detected_period = seasonal_period if seasonal_period is not None else _detect_seasonality(grid[:start])
    candidates: dict[str, Predictor] = {
        "persistence": _persistence_predict, "holt_damped": _holt_damped_predict,

    }
    if detected_period is not None and start >= detected_period and len(grid) >= 2 * detected_period + 6:
        candidates["seasonal_trend"] = lambda pref, h: _seasonal_trend_predict(pref, h, period=detected_period)


    horizon_reports: dict[str, dict[str, Any]] = {}
    any_drift = False
    selected = None
    h1_mae: dict[str, float] = {}
    for h in dict.fromkeys((1, *horizons)):
        if len(grid) - h < start:
            continue
        scores = {}
        for name, fn in candidates.items():
            # Retain the incumbent family gate. Longer horizons may fall back, not
            # silently switch to a model selected on that horizon's evaluation tail.
            if h != 1 and name not in {"persistence", selected}:
                continue
            result = _rolling_origin_backtest(grid, observed, fn, horizon=h, start=start, split=split,
                                              lower=lower_bound, upper=upper_bound)
            if result is not None:
                scores[name] = result
        if not scores:
            continue
        bt_pers = scores["persistence"]
        h_method = min(scores, key=lambda name: scores[name]["selection_mae"]) if h == 1 else selected
        if h_method is None or scores[h_method]["selection_mae"] >= 0.98 * bt_pers["selection_mae"]:
            h_method = "persistence"
        bt = scores[h_method]
        if h == 1:
            selected = h_method
            h1_mae = {name: result["mae"] for name, result in scores.items()}
        if h not in horizons:
            continue
        est = _project(candidates[h_method](grid, h), lower_bound, upper_bound)
        radius = bt["q90_radius"]
        any_drift = any_drift or bt["drift"]
        lo = _project(est - radius, lower_bound, upper_bound)
        hi = _project(est + radius, lower_bound, upper_bound)
        horizon_reports[f"{h * step_seconds}s"] = {
            "steps": h,
            "horizon_seconds": h * step_seconds,
            "method_used": h_method,
            # Physical units and declared bounds must survive serialization.
            # Decimal-place rounding can move a valid endpoint outside its
            # bound or turn nonzero small estimates/intervals into zero.
            "estimate": est,
            "lower_90": lo,
            "upper_90": hi,
            "interval_width_90": hi - lo,
            "mean_backtest_width_90": bt["mean_width_90"],
            "persistence_mean_width_90": bt_pers["mean_width_90"],
            "width_ratio_vs_persistence": _relative_to_persistence(
                bt["mean_width_90"], bt_pers["mean_width_90"], improvement=False,
            ),
            "winkler_score_90": bt["winkler_score_90"],
            "persistence_winkler_score_90": bt_pers["winkler_score_90"],
            "winkler_improvement_vs_persistence": _relative_to_persistence(
                bt["winkler_score_90"], bt_pers["winkler_score_90"], improvement=True,
            ),
            "backtest_mae": bt["mae"],
            "backtest_rmse": bt["rmse"],
            "persistence_mae": bt_pers["mae"],
            "mae_improvement_vs_persistence": _relative_to_persistence(
                bt["mae"], bt_pers["mae"], improvement=True,
            ),
            "empirical_coverage_90": bt["coverage_90"],
            "persistence_coverage_90": bt_pers["coverage_90"],
            "backtest_origins_total": bt["n_origins"],
            "selection_samples": bt["selection_samples"],
            "causal_eval_samples": bt["eval_samples"],
            "selection_embargoed_origins": bt["embargoed_origins"],
            "causal_evaluation": True,
            "concept_drift": bt["drift"],
        }

    return {
        "state": "empirical" if horizon_reports else "insufficient_data",
        "observed_points": points,
        "last_observation_age_steps": len(grid) - 1 - observed_slots[-1],
        "unscored_horizons": [h for h in horizons if f"{h * step_seconds}s" not in horizon_reports],
        "missing_ratio": round(missing_ratio, 4),
        "detected_seasonal_period": detected_period,
        "selected_method": selected if horizon_reports else None,
        "concept_drift": any_drift,
        "candidate_h1_mae": h1_mae,
        "horizons": horizon_reports,
    }


def _sigmoid_clipped(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))


def forecast_event_risk(
    values: list[float | None],
    *,
    event_threshold: float,
    step_seconds: int = 300,
    horizons: tuple[int, ...] = (1, 3, 6),
    drift_delta: float = 0.02,
    drift_threshold: float = 2.5,
) -> dict[str, Any]:
    """Strictly causal rolling-origin probabilistic event-exceedance forecasting.

    Compares persistence, trailing prevalence, 2-state Markov transition, EWMA hazard,
    and an online Brier-weighted calibrated ensemble with windowed Page-Hinkley drift
    detection. Missing slots advance time without fabricating labels. Selects the lowest
    matured-Brier model per horizon (never promotes an inferior model over baselines).
    """
    grid, observed = _calendar_grid(values)
    if not _operational_number(event_threshold):
        raise ValueError("event_threshold exceeds finite operational range")
    if type(step_seconds) is not int or not 1 <= step_seconds <= MAX_FORECAST_STEP_SECONDS:
        raise ValueError("step_seconds must be between one second and one year")
    if (not isinstance(horizons, (tuple, list)) or not 1 <= len(horizons) <= MAX_HORIZON
            or any(type(h) is not int or not 1 <= h <= MAX_HORIZON for h in horizons)):
        raise ValueError(f"horizons must contain 1..{MAX_HORIZON} steps in 1..{MAX_HORIZON}")
    points = sum(observed)
    if points < 24:
        return {
            "state": "insufficient_data",
            "observed_points": points,
            "event_threshold": event_threshold,
            "horizons": {},
        }

    events: list[int | None] = [
        (1 if v >= event_threshold else 0) if obs else None
        for v, obs in zip(grid, observed, strict=True)
    ]
    base_names = ("persistence", "trailing_prevalence", "ewma_hazard", "markov_transition")
    all_names = (*base_names, "ensemble_calibrated")
    horizon_reports: dict[str, Any] = {}

    for h in horizons:
        obs_cnt = 0
        obs_pos = 0
        ewma_val = 0.05
        mk = [[1.0, 1.0], [1.0, 1.0]]
        loss_ema = [0.0] * len(base_names)
        cal_cnt = [2.0] * 10
        cal_pos = [0.2 * (k + 0.5) for k in range(10)]
        pending: deque[tuple[int, int, dict[str, float], float]] = deque()
        brier_sums = dict.fromkeys(all_names, 0.0)
        scored_n = 0
        # Windowed Page-Hinkley residual baseline (sensitive to mid-stream regime shifts).
        err_win: deque[float] = deque(maxlen=64)
        ph_sum = 0.0
        ph_min = 0.0
        drift_events = 0
        last_ev: int | None = None
        last_pmap: dict[str, float] | None = None

        for t, y in enumerate(events):
            while pending and pending[0][0] <= t:
                tgt, orig_s, pmap, raw_ens = pending.popleft()
                yt = events[tgt]
                if yt is None:
                    continue
                mk[orig_s][yt] += 1.0
                for idx, bn in enumerate(base_names):
                    bl = (pmap[bn] - yt) ** 2
                    loss_ema[idx] = 0.96 * loss_ema[idx] + 0.04 * bl
                bi = min(9, max(0, int(raw_ens * 10.0)))
                cal_cnt[bi] = 0.99 * cal_cnt[bi] + 1.0
                cal_pos[bi] = 0.99 * cal_pos[bi] + yt
                abs_e = abs(yt - raw_ens)
                ref_mean = (sum(err_win) / len(err_win)) if err_win else abs_e
                err_win.append(abs_e)
                ph_sum += abs_e - ref_mean - drift_delta
                ph_min = min(ph_min, ph_sum)
                if len(err_win) >= 16 and (ph_sum - ph_min) > drift_threshold:
                    drift_events += 1
                    loss_ema = [0.5 * v for v in loss_ema]
                    ph_sum = 0.0
                    ph_min = 0.0
                if tgt >= 12:
                    scored_n += 1
                    for name in all_names:
                        brier_sums[name] += (pmap[name] - yt) ** 2

            if y is not None:
                obs_cnt += 1
                obs_pos += y
                ewma_val = 0.30 * y + 0.70 * ewma_val
                last_ev = y
                p_pers = float(y)
                p_prev = (obs_pos + 1.0) / (obs_cnt + 2.0)
                p_ewma = max(1e-6, min(1.0 - 1e-6, ewma_val))
                mc = mk[y]
                p_mk = mc[1] / (mc[0] + mc[1])
                base_map = {
                    "persistence": p_pers,
                    "trailing_prevalence": p_prev,
                    "ewma_hazard": p_ewma,
                    "markov_transition": p_mk,
                }
                best_l = min(loss_ema)
                wts = [math.exp(-4.0 * (v - best_l)) for v in loss_ema]
                wt_sum = sum(wts) or 1.0
                raw_ens = sum((wt / wt_sum) * base_map[bn] for wt, bn in zip(wts, base_names, strict=True))
                bi = min(9, max(0, int(raw_ens * 10.0)))
                p_ens = max(1e-6, min(1.0 - 1e-6, 0.70 * raw_ens + 0.30 * (cal_pos[bi] / cal_cnt[bi])))
                pmap = {**base_map, "ensemble_calibrated": p_ens}
                last_pmap = pmap
                if t + h < len(events):
                    pending.append((t + h, y, pmap, raw_ens))

        if scored_n == 0 or last_pmap is None or last_ev is None:
            continue
        briers = {name: round(brier_sums[name] / scored_n, 5) for name in all_names}
        selected = min(all_names, key=lambda name: (briers[name], name != "trailing_prevalence", name))
        horizon_reports[f"{h * step_seconds}s"] = {
            "steps": h,
            "horizon_seconds": h * step_seconds,
            "selected_method": selected,
            "event_probability": round(last_pmap[selected], 5),
            "brier_by_method": briers,
            "scored_origins": scored_n,
            "drift_events": drift_events,
            "calibrated": selected in {"markov_transition", "trailing_prevalence", "ensemble_calibrated"},
        }

    return {
        "state": "empirical" if horizon_reports else "insufficient_data",
        "observed_points": points,
        "event_threshold": event_threshold,
        "horizons": horizon_reports,
        "promotion_eligible": False,
    }


def predict_incident_onsets(
    values: list[float | None],
    *,
    event_threshold: float,
    peer_values: list[float | None] | None = None,
    step_minutes: int = 5,
    horizons: tuple[int, ...] = (1, 3, 6, 12),
    period_slots: int = 288,
) -> dict[str, Any]:
    """Runtime entrypoint to Genesis IX regime-separated onset & continuation prediction."""
    from backend.investigator.predictive_engine import predict_incident_risks

    return predict_incident_risks(
        values,
        event_threshold=event_threshold,
        peer_series=peer_values,
        step_minutes=step_minutes,
        horizons=horizons,
        period_slots=period_slots,
    )
