"""Experimental horizon-specific residual forecasting with a selective naive guard.

Operates on one chronological observable stream, never on labels from another
site. Matured history alone updates the direct model, comparator decisions and
empirical interval calibration. No execution or compromise authority.
"""

from __future__ import annotations

import math
from bisect import bisect_left, insort
from collections import deque
from dataclasses import dataclass, field
from operator import itemgetter

import numpy as np

from backend.security_forecasting import (
    MAX_FORECAST_ABS,
    MAX_FORECAST_SLOTS,
    MAX_HORIZON,
)

_LAGS = (1, 3, 6, 12, 24)
_DIM = 2 + 2 * (len(_LAGS) + 2)
_TRAIN = 144
_REPLAY = 360
_BLOCK = 12
_ARMS = ("daily", "weekly", "ridge")
_PENALTY = 2.0 * np.eye(_DIM)
_PENALTY.flags.writeable = False
_ERROR = itemgetter(1)
_BASE_ERROR = itemgetter(2)


def _number(value):
    return (
        type(value) in (int, float) and -MAX_FORECAST_ABS <= value <= MAX_FORECAST_ABS
    )


def _clip(value, lower, upper):
    if lower is not None:
        value = max(lower, value)
    if upper is not None:
        value = min(upper, value)
    return float(value)


def _feature(values, origin, horizon, period, last, scale, age):
    # origin is the count of observable slots, not the timestamp of last
    # available value. Exact lag index must precede the forecast target and
    # be in the history prefix; missing is not a zero-valued observation.
    current_slot = origin - 1
    target = current_slot + horizon
    indices = [current_slot - i for i in _LAGS] + [target - period, target - 7 * period]
    vector = [1.0, age / 6]
    lagged = []
    for index in indices:
        value = values[index] if 0 <= index < origin else None
        lagged.append(value)
        vector.extend(
            (0.0, 0.0)
            if value is None
            else (max(-10.0, min(10.0, (value - last) / scale)), 1.0)
        )
    return np.array(vector, dtype=np.float64), lagged[-2], lagged[-1]


def _build_features_vec(
    arr: np.ndarray,
    valid: np.ndarray,
    origins: np.ndarray,
    horizon: int,
    period: int,
    lasts: np.ndarray,
    scales: np.ndarray,
    ages: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Vectorized lag-feature builder preserving exact past-only missingness semantics."""
    cur = origins - 1
    offsets = np.array(
        [-i for i in _LAGS] + [horizon - period, horizon - 7 * period],
        dtype=np.int64,
    )
    idx = cur[:, None] + offsets[None, :]
    in_bounds = (idx >= 0) & (idx < origins[:, None])
    safe_idx = np.where(in_bounds, idx, 0)
    mask = in_bounds & valid[safe_idx]
    raw_vals = np.where(mask, arr[safe_idx], 0.0)
    norm = np.clip((raw_vals - lasts[:, None]) / scales[:, None], -10.0, 10.0)
    norm = np.where(mask, norm, 0.0)
    feats = np.empty((len(origins), _DIM), dtype=np.float64)
    feats[:, 0] = 1.0
    feats[:, 1] = ages / 6.0
    feats[:, 2::2] = norm
    feats[:, 3::2] = mask
    return feats, raw_vals[:, 5], mask[:, 5], raw_vals[:, 6], mask[:, 6]


def _ridge_path(features: np.ndarray, origins: np.ndarray, horizon: int,
                responses: np.ndarray) -> list[float | None]:
    """Batch chronological ridge solves in bounded low-memory chunks using vectorized Gram deltas.

    Rows correspond to increasing valid forecast origins. A label first becomes
    observable at its own origin + horizon. An unobserved target never trains.
    Reconstructs the Gram matrix every `_TRAIN` admissions to bound subtraction drift.
    """
    result: list[float | None] = [None] * len(features)
    observed = np.isfinite(responses)
    if not np.any(observed):
        return result
    arrivals = origins[observed] + horizon
    counts = np.searchsorted(arrivals, origins, side="right")
    active = np.flatnonzero(counts >= 20)
    n_active = len(active)
    if not n_active:
        return result
    x_obs = features[observed]
    xy_obs = x_obs * responses[observed, None]
    gram_xtx = np.zeros((_DIM, _DIM), dtype=np.float64)
    gram_xty = np.zeros(_DIM, dtype=np.float64)
    chunk_size = 64
    mat_chunk = np.empty((chunk_size, _DIM, _DIM), dtype=np.float64)
    rhs_chunk = np.empty((chunk_size, _DIM, 1), dtype=np.float64)
    cur_count = 0
    steps_since_rebuild = 0
    for start in range(0, n_active, chunk_size):
        batch = active[start:start + chunk_size]
        target_counts = counts[batch]
        end_count = int(target_counts[-1])
        m = len(batch)
        k = end_count - cur_count
        if k > 0:
            x_new = x_obs[cur_count:end_count]
            deltas = x_new[:, :, None] * x_new[:, None, :]
            delta_y = xy_obs[cur_count:end_count].copy()
            if end_count > _TRAIN:
                # Interleave eviction at index c >= _TRAIN in exact online order.
                evict_start = max(cur_count, _TRAIN)
                offset = evict_start - cur_count
                old_lo = evict_start - _TRAIN
                old_hi = end_count - _TRAIN
                x_old = x_obs[old_lo:old_hi]
                deltas[offset:] -= x_old[:, :, None] * x_old[:, None, :]
                delta_y[offset:] -= xy_obs[old_lo:old_hi]
            np.cumsum(deltas, axis=0, out=deltas)
            np.cumsum(delta_y, axis=0, out=delta_y)
            rel = target_counts - cur_count - 1
            if int(rel[0]) >= 0:
                np.add(deltas[rel], gram_xtx, out=mat_chunk[:m])
                mat_chunk[:m] += _PENALTY
                rhs_chunk[:m, :, 0] = gram_xty + delta_y[rel]
            else:
                for pos in range(m):
                    r = int(rel[pos])
                    if r >= 0:
                        np.add(gram_xtx, deltas[r], out=mat_chunk[pos])
                        mat_chunk[pos] += _PENALTY
                        rhs_chunk[pos, :, 0] = gram_xty + delta_y[r]
                    else:
                        np.add(gram_xtx, _PENALTY, out=mat_chunk[pos])
                        rhs_chunk[pos, :, 0] = gram_xty
            gram_xtx += deltas[-1]
            gram_xty += delta_y[-1]
            cur_count = end_count
            steps_since_rebuild += k
            if steps_since_rebuild >= _TRAIN:
                win_lo = max(0, cur_count - _TRAIN)
                xw = x_obs[win_lo:cur_count]
                gram_xtx = xw.T @ xw
                gram_xty = xy_obs[win_lo:cur_count].sum(axis=0)
                steps_since_rebuild = 0
        else:
            np.add(gram_xtx, _PENALTY, out=mat_chunk[:m])
            rhs_chunk[:m, :, 0] = gram_xty
        mats = mat_chunk[:m]
        rhss = rhs_chunk[:m]
        try:
            coefficients = np.linalg.solve(mats, rhss)[:, :, 0]
        except np.linalg.LinAlgError:
            # A bad later system must not cancel an earlier usable forecast.
            coefficients = np.full((m, _DIM), np.nan)
            for pos in range(m):
                try:
                    coefficients[pos] = np.linalg.solve(mats[pos], rhss[pos, :, 0])
                except np.linalg.LinAlgError:
                    continue
        changes = np.einsum("ij,ij->i", features[batch], coefficients)
        for idx, change in zip(batch.tolist(), changes.tolist(), strict=True):
            if math.isfinite(change):
                result[idx] = -6.0 if change < -6.0 else (6.0 if change > 6.0 else change)
    return result


@dataclass(slots=True)
class _Issued:
    target: int
    baseline: float
    choices: dict[str, float]
    point: float
    band: tuple[float, float] | None


@dataclass(slots=True)
class _Horizon:
    trained: deque = field(default_factory=lambda: deque(maxlen=_TRAIN))
    comparisons: dict[str, deque] = field(
        default_factory=lambda: {arm: deque(maxlen=2 * _BLOCK) for arm in _ARMS}
    )
    residuals: deque = field(default_factory=lambda: deque(maxlen=48))
    pending: deque = field(default_factory=deque)
    alpha: float = 0.10

    def mature(self, origin, values):
        while self.pending and self.pending[0].target < origin:
            issued = self.pending.popleft()
            actual = values[issued.target]
            if actual is None:
                continue
            self.trained.append(issued.target)
            base_error = abs(actual - issued.baseline)
            for arm, point in issued.choices.items():
                self.comparisons[arm].append(
                    (issued.target, abs(actual - point), base_error)
                )
            self.residuals.append(actual - issued.point)
            if issued.band is not None:
                miss = int(not issued.band[0] <= actual <= issued.band[1])
                self.alpha = min(0.25, max(0.02, self.alpha + 0.04 * (0.10 - miss)))

    def choose(self, candidates, baseline, origin, horizon):
        ratios = []
        for key in candidates:
            comparisons = self.comparisons[key]
            # Both chronologically distinct past blocks must improve. This is
            # a conservative heuristic, not a statistical independence claim.
            if len(comparisons) < 2 * _BLOCK or origin - 1 - comparisons[-1][0] > max(
                3, horizon
            ):
                continue
            history = list(comparisons)
            for rows in (history[:_BLOCK], history[_BLOCK:]):
                old = sum(map(_BASE_ERROR, rows))
                new = sum(map(_ERROR, rows))
                if old <= 0 or new > 0.95 * old:
                    break
            else:
                ratios.append(
                    (
                        sum(map(_ERROR, history)) / sum(map(_BASE_ERROR, history)),
                        key,
                    )
                )
        if not ratios:
            return "persistence", baseline
        _, key = min(ratios)
        return key, candidates[key]

    def interval(self, point, lower, upper):
        count = len(self.residuals)
        if count < 8:
            return None
        # Asymmetric empirical tails avoid multiplying near-zero historical
        # scales. All residuals come from earlier *issued selected* forecasts.
        # Finite-sample rank clipping is honest, not unconditional coverage.
        errors = sorted(self.residuals)
        lo = max(0, min(count - 1, math.floor(self.alpha / 2 * (count + 1)) - 1))
        hi = max(0, min(count - 1, math.ceil((1 - self.alpha / 2) * (count + 1)) - 1))
        return (
            _clip(point + min(0.0, errors[lo]), lower, upper),
            _clip(point + max(0.0, errors[hi]), lower, upper),
        )


def forecast_guarded_direct(
    values, *, horizons=(1, 3, 6), period=24, lower=None, upper=None
):
    if not isinstance(values, list) or not 1 <= len(values) <= MAX_FORECAST_SLOTS:
        raise ValueError("bounded positional history required")
    if any(x is not None and not _number(x) for x in values):
        raise ValueError("nonfinite or unrepresentable historical observation")
    if (
        not isinstance(horizons, (list, tuple))
        or not 1 <= len(horizons) <= MAX_HORIZON
        or any(type(h) is not int or not 1 <= h <= MAX_HORIZON for h in horizons)
    ):
        raise ValueError("invalid bounded forecast horizons")
    if type(period) is not int or not 2 <= period <= 720:
        raise ValueError("invalid daily sampling period")
    if any(b is not None and not _number(b) for b in (lower, upper)) or (
        lower is not None and upper is not None and lower > upper
    ):
        raise ValueError("invalid forecast bounds")
    history = _origin_context(values, lower, upper)
    n = len(values)
    arr = np.fromiter((0.0 if v is None else float(v) for v in values), dtype=np.float64, count=n)
    valid = np.fromiter((v is not None for v in values), dtype=np.bool_, count=n)
    return {
        h: _replay_horizon(values, h, history, period, lower, upper, arr=arr, valid=valid)
        for h in dict.fromkeys(horizons)
    }


def _origin_context(values, lower, upper):
    n = len(values)
    start = max(1, n - _REPLAY)
    recent = deque(maxlen=24)
    slopes = deque(maxlen=23)
    history = []
    for origin, value in enumerate(values, 1):
        if value is not None:
            if recent:
                pos, previous = recent[-1]
                slopes.append(abs(value - previous) / (origin - pos))
            recent.append((origin, value))
        if origin < start or len(recent) < 4 or origin - recent[-1][0] > 6:
            continue
        pos, last = recent[-1]
        scale = max(sum(slopes) / len(slopes), abs(last) * 0.001, 1e-9)
        history.append((origin, last, scale, origin - pos, _clip(last, lower, upper)))
    return history


def _replay_horizon(values, h, history, period, lower, upper, *, arr=None, valid=None):
    n = len(values)
    if not history:
        return {"estimate": None, "lower": None, "upper": None, "method": "abstained",
                "calibration_samples": 0}
    if arr is None or valid is None:
        arr = np.fromiter((0.0 if v is None else float(v) for v in values), dtype=np.float64, count=n)
        valid = np.fromiter((v is not None for v in values), dtype=np.bool_, count=n)
    origins = np.asarray([row[0] for row in history], dtype=np.int64)
    lasts = np.asarray([row[1] for row in history], dtype=np.float64)
    scales = np.asarray([row[2] for row in history], dtype=np.float64)
    ages = np.asarray([row[3] for row in history], dtype=np.float64)
    baselines = np.asarray([row[4] for row in history], dtype=np.float64)
    feats, daily_arr, daily_ok, weekly_arr, weekly_ok = _build_features_vec(
        arr, valid, origins, h, period, lasts, scales, ages
    )
    targets = origins - 1 + h
    t_in = targets < n
    safe_t = np.where(t_in, targets, 0)
    t_ok = t_in & valid[safe_t]
    responses = np.full(len(history), np.nan, dtype=np.float64)
    if np.any(t_ok):
        responses[t_ok] = np.clip((arr[safe_t[t_ok]] - baselines[t_ok]) / scales[t_ok], -20.0, 20.0)
    changes = _ridge_path(feats, origins, h, responses)

    has_bounds = lower is not None or upper is not None
    trained_count = 0
    comp: dict[str, deque] = {arm: deque(maxlen=2 * _BLOCK) for arm in _ARMS}
    arm_cache: dict[str, tuple[int, float | None]] = {arm: (-1, None) for arm in _ARMS}
    residuals: deque = deque(maxlen=48)
    sorted_res: list[float] = []
    pending: deque = deque()
    alpha = 0.10
    max_gap = 3 if h < 3 else h
    for context, d_v, d_ok, w_v, w_ok, change in zip(
        history, daily_arr.tolist(), daily_ok.tolist(),
        weekly_arr.tolist(), weekly_ok.tolist(), changes, strict=True
    ):
        origin, _, scale, age, baseline = context
        while pending and pending[0][0] < origin:
            tgt, p_base, p_alts, p_point, p_lo, p_hi = pending.popleft()
            actual = values[tgt]
            if actual is None:
                continue
            if trained_count < _TRAIN:
                trained_count += 1
            base_err = abs(actual - p_base)
            for arm, pt in p_alts.items():
                comp[arm].append((tgt, abs(actual - pt), base_err))
                arm_cache[arm] = (tgt, None)
            r_new = actual - p_point
            if len(residuals) == 48:
                sorted_res.pop(bisect_left(sorted_res, residuals[0]))
            residuals.append(r_new)
            insort(sorted_res, r_new)
            if p_lo is not None:
                miss = 0 if p_lo <= actual <= p_hi else 1
                a_next = alpha + 0.04 * (0.10 - miss)
                alpha = 0.02 if a_next < 0.02 else (0.25 if a_next > 0.25 else a_next)
        alternatives = {}
        if d_ok:
            val = d_v
            if has_bounds:
                if lower is not None and val < lower:
                    val = lower
                if upper is not None and val > upper:
                    val = upper
            alternatives["daily"] = float(val)
        if w_ok:
            val = w_v
            if has_bounds:
                if lower is not None and val < lower:
                    val = lower
                if upper is not None and val > upper:
                    val = upper
            alternatives["weekly"] = float(val)
        if change is not None:
            val = baseline + scale * change
            if has_bounds:
                if lower is not None and val < lower:
                    val = lower
                if upper is not None and val > upper:
                    val = upper
            alternatives["ridge"] = float(val)
        best_ratio = best_key = None
        for key in alternatives:
            q = comp[key]
            if len(q) < 2 * _BLOCK or origin - 1 - q[-1][0] > max_gap:
                continue
            last_t, cached_r = arm_cache[key]
            if cached_r is None and last_t == q[-1][0]:
                o0 = n0 = o1 = n1 = 0.0
                for idx_r, row in enumerate(q):
                    if idx_r < _BLOCK:
                        n0 += row[1]
                        o0 += row[2]
                    else:
                        n1 += row[1]
                        o1 += row[2]
                cached_r = (
                    (n0 + n1) / (o0 + o1)
                    if o0 > 0.0 and n0 <= 0.95 * o0 and o1 > 0.0 and n1 <= 0.95 * o1
                    else math.inf
                )
                arm_cache[key] = (last_t, cached_r)
            if cached_r is not None and math.isfinite(cached_r) and (
                best_ratio is None or cached_r < best_ratio
            ):
                best_ratio = cached_r
                best_key = key
        if best_key is None:
            method, point = "persistence", baseline
        else:
            method, point = best_key, alternatives[best_key]
        cnt = len(sorted_res)
        if cnt < 8:
            b_lo = b_hi = None
        else:
            lo_i = max(0, min(cnt - 1, math.floor(alpha * 0.5 * (cnt + 1)) - 1))
            hi_i = max(0, min(cnt - 1, math.ceil((1.0 - alpha * 0.5) * (cnt + 1)) - 1))
            e_lo = sorted_res[lo_i]
            e_hi = sorted_res[hi_i]
            b_lo = point + (e_lo if e_lo < 0.0 else 0.0)
            b_hi = point + (e_hi if e_hi > 0.0 else 0.0)
            if has_bounds:
                if lower is not None:
                    if b_lo < lower:
                        b_lo = lower
                    if b_hi < lower:
                        b_hi = lower
                if upper is not None:
                    if b_lo > upper:
                        b_lo = upper
                    if b_hi > upper:
                        b_hi = upper
            b_lo = float(b_lo)
            b_hi = float(b_hi)
        if origin == n:
            return {
                "estimate": point,
                "lower": b_lo,
                "upper": b_hi,
                "method": method,
                "calibration_samples": cnt,
                "mature_training_rows": trained_count,
                "last_observation_age": age,
                "paired_support": {k: len(v) for k, v in comp.items()},
            }
        if origin + h - 1 < n:
            pending.append((origin + h - 1, baseline, alternatives, point, b_lo, b_hi))
    while pending and pending[0][0] < n:
        tgt, _, _, p_point, _, _ = pending.popleft()
        actual = values[tgt]
        if actual is not None:
            residuals.append(actual - p_point)
    return {"estimate": None, "lower": None, "upper": None, "method": "abstained",
            "calibration_samples": len(residuals)}
