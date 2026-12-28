"""Experimental horizon-specific residual forecasting with a selective naive guard.

Operates on one chronological observable stream, never on labels from another
site. Matured history alone updates the direct model, comparator decisions and
empirical interval calibration. No execution or compromise authority.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right, insort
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


def _ridge_path(
    features: np.ndarray,
    origins: np.ndarray,
    horizon: int,
    responses: np.ndarray,
    *,
    solve_chunk: int = 32,
    sub_cap: int = 16,
    mat_chunk: np.ndarray | None = None,
    rhs_chunk: np.ndarray | None = None,
    d_buf: np.ndarray | None = None,
    y_buf: np.ndarray | None = None,
) -> list[float | None]:
    """Batch chronological ridge solves in bounded sub-500 KiB chunks using preallocated Gram delta buffers.

    Rows correspond to increasing valid forecast origins. A label first becomes
    observable at its own origin + horizon. An unobserved target never trains.
    Reconstructs the Gram matrix every `_TRAIN` admissions to bound subtraction drift.
    """
    result: list[float | None] = [None] * len(features)
    observed = np.isfinite(responses)
    if not observed.any():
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
    if mat_chunk is None or rhs_chunk is None or d_buf is None or y_buf is None:
        mat_chunk = np.empty((solve_chunk, _DIM, _DIM), dtype=np.float64)
        rhs_chunk = np.empty((solve_chunk, _DIM, 1), dtype=np.float64)
        d_buf = np.empty((sub_cap, _DIM, _DIM), dtype=np.float64)
        y_buf = np.empty((sub_cap, _DIM), dtype=np.float64)
    cur_count = 0
    steps_since_rebuild = 0
    np_add = np.add
    accumulate = np_add.accumulate
    np_mul = np.multiply
    solve_np = np.linalg.solve
    isfinite = math.isfinite
    active_list = active.tolist()
    counts_list = counts.tolist()
    for start in range(0, n_active, solve_chunk):
        end_i = min(n_active, start + solve_chunk)
        m = end_i - start
        batch = active[start:end_i]
        batch_counts = [counts_list[j] for j in active_list[start:end_i]]
        end_count = batch_counts[-1]
        if cur_count < end_count:
            pos = 0
            while cur_count < end_count:
                seg_end = min(end_count, cur_count + sub_cap)
                sk = seg_end - cur_count
                x_new = x_obs[cur_count:seg_end]
                ds = d_buf[:sk]
                dy = y_buf[:sk]
                np_mul(x_new[:, :, None], x_new[:, None, :], out=ds)
                dy[:] = xy_obs[cur_count:seg_end]
                if seg_end > _TRAIN:
                    # Interleave eviction at index c >= _TRAIN in exact online order.
                    evict_start = cur_count if cur_count > _TRAIN else _TRAIN
                    offset = evict_start - cur_count
                    x_old = x_obs[evict_start - _TRAIN:seg_end - _TRAIN]
                    ds[offset:] -= x_old[:, :, None] * x_old[:, None, :]
                    dy[offset:] -= xy_obs[evict_start - _TRAIN:seg_end - _TRAIN]
                # Inclusive prefix sums in admission order, never across horizons.
                # Gathering into the solve buffer avoids per-origin matrix dispatch.
                accumulate(ds, axis=0, out=ds)
                accumulate(dy, axis=0, out=dy)
                same = bisect_right(batch_counts, cur_count, pos)
                if pos < same:
                    np_add(gram_xtx, _PENALTY, out=mat_chunk[pos:same])
                    rhs_chunk[pos:same, :, 0] = gram_xty
                stop = bisect_right(batch_counts, seg_end, same)
                if same < stop:
                    rows = np.asarray(batch_counts[same:stop]) - (cur_count + 1)
                    mats = mat_chunk[same:stop]
                    rhs = rhs_chunk[same:stop, :, 0]
                    np.take(ds, rows, axis=0, out=mats, mode="clip")
                    np.take(dy, rows, axis=0, out=rhs, mode="clip")
                    mats += gram_xtx
                    mats += _PENALTY
                    rhs += gram_xty
                pos = stop
                gram_xtx += ds[sk - 1]
                gram_xty += dy[sk - 1]
                cur_count = seg_end
                steps_since_rebuild += sk
                if steps_since_rebuild >= _TRAIN:
                    win_lo = max(0, cur_count - _TRAIN)
                    xw = x_obs[win_lo:cur_count]
                    gram_xtx = xw.T @ xw
                    gram_xty = xy_obs[win_lo:cur_count].sum(axis=0)
                    steps_since_rebuild = 0
        else:
            np_add(gram_xtx, _PENALTY, out=mat_chunk[:m])
            rhs_chunk[:m, :, 0] = gram_xty
        mats = mat_chunk[:m]
        rhss = rhs_chunk[:m]
        try:
            coefficients = solve_np(mats, rhss)[:, :, 0]
        except np.linalg.LinAlgError:
            # A bad later system must not cancel an earlier usable forecast.
            coefficients = np.full((m, _DIM), np.nan)
            for pos in range(m):
                try:
                    coefficients[pos] = solve_np(mats[pos], rhss[pos, :, 0])
                except np.linalg.LinAlgError:
                    continue
        changes = (features[batch] * coefficients).sum(axis=1).tolist()
        for j in range(m):
            change = changes[j]
            if isfinite(change):
                result[active_list[start + j]] = (
                    -6.0 if change < -6.0 else (6.0 if change > 6.0 else change)
                )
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


_WIN = 2 * _BLOCK
_INTERVAL_MODES = ("asymmetric_empirical", "symmetric_conformal")


def forecast_guarded_direct(
    values,
    *,
    horizons=(1, 3, 6),
    period=24,
    lower=None,
    upper=None,
    interval_mode="asymmetric_empirical",
    interval_window=None,
    interval_lr=None,
    interval_inflate=1.0,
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
    if interval_mode not in _INTERVAL_MODES:
        raise ValueError("unsupported interval calibration mode")
    if interval_window is not None and (type(interval_window) is not int or not 8 <= interval_window <= 512):
        raise ValueError("invalid interval calibration window")
    if interval_lr is not None and (type(interval_lr) not in (int, float) or not 0.0 < interval_lr <= 0.5):
        raise ValueError("invalid interval learning rate")
    if type(interval_inflate) not in (int, float) or not 0.5 <= interval_inflate <= 3.0:
        raise ValueError("invalid interval inflation factor")
    history = _origin_context(values, lower, upper)
    n = len(values)
    arr = np.fromiter((0.0 if v is None else float(v) for v in values), dtype=np.float64, count=n)
    valid = np.fromiter((v is not None for v in values), dtype=np.bool_, count=n)
    solve_chunk, sub_cap = 32, 16
    scratch = (
        np.empty((solve_chunk, _DIM, _DIM), dtype=np.float64),
        np.empty((solve_chunk, _DIM, 1), dtype=np.float64),
        np.empty((sub_cap, _DIM, _DIM), dtype=np.float64),
        np.empty((sub_cap, _DIM), dtype=np.float64),
    )
    return {
        h: _replay_horizon(
            values, h, history, period, lower, upper,
            arr=arr, valid=valid, scratch=scratch,
            interval_mode=interval_mode, interval_window=interval_window,
            interval_lr=interval_lr, interval_inflate=float(interval_inflate),
        )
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
                sl = abs(value - previous) / (origin - pos)
                slopes.append(sl)
            recent.append((origin, value))
        if origin < start or len(recent) < 4 or origin - recent[-1][0] > 6:
            continue
        pos, last = recent[-1]
        # Running subtraction can irreversibly lose small neighboring slopes
        # after an old spike leaves the window. At most 23 terms are needed.
        scale = max(math.fsum(slopes) / len(slopes), abs(last) * 0.001, 1e-9)
        history.append((origin, last, scale, origin - pos, _clip(last, lower, upper)))
    return history


def _replay_horizon(
    values, h, history, period, lower, upper, *,
    arr=None, valid=None, scratch=None,
    interval_mode="asymmetric_empirical", interval_window=None,
    interval_lr=None, interval_inflate=1.0,
):
    n = len(values)
    if not history:
        return {"estimate": None, "lower": None, "upper": None, "method": "abstained",
                "calibration_samples": 0}
    if arr is None or valid is None:
        arr = np.fromiter((0.0 if v is None else float(v) for v in values), dtype=np.float64, count=n)
        valid = np.fromiter((v is not None for v in values), dtype=np.bool_, count=n)
    n_orig = len(history)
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
    responses = np.full(n_orig, np.nan, dtype=np.float64)
    if t_ok.any():
        responses[t_ok] = np.clip((arr[safe_t[t_ok]] - baselines[t_ok]) / scales[t_ok], -20.0, 20.0)
    if scratch is None:
        changes = _ridge_path(feats, origins, h, responses)
    else:
        changes = _ridge_path(
            feats, origins, h, responses,
            mat_chunk=scratch[0], rhs_chunk=scratch[1], d_buf=scratch[2], y_buf=scratch[3],
        )

    has_bounds = lower is not None or upper is not None
    sym_mode = interval_mode == "symmetric_conformal"
    res_win = (96 if sym_mode else 48) if interval_window is None else interval_window
    aci_lr = (0.08 if sym_mode else 0.04) if interval_lr is None else float(interval_lr)
    alpha_lo_cap = 0.005 if sym_mode else 0.02

    # O(1) sliding two-block ring buffers per arm (0=daily, 1=weekly, 2=ridge).
    # Periodic rebuild every 128 updates keeps subtraction drift below 1e-12.
    errs = [[0.0] * _WIN, [0.0] * _WIN, [0.0] * _WIN]
    bases_r = [[0.0] * _WIN, [0.0] * _WIN, [0.0] * _WIN]
    heads = [0, 0, 0]
    cnts = [0, 0, 0]
    last_tgts = [-1, -1, -1]
    n0 = [0.0, 0.0, 0.0]
    o0 = [0.0, 0.0, 0.0]
    n1 = [0.0, 0.0, 0.0]
    o1 = [0.0, 0.0, 0.0]
    pushes = [0, 0, 0]

    trained_count = 0
    res_q = [0.0] * res_win
    res_head = 0
    res_cnt = 0
    sorted_res: list[float] = []
    pending: deque = deque()
    alpha = 0.10
    max_gap = 3 if h < 3 else h
    d_vals, d_oks = daily_arr.tolist(), daily_ok.tolist()
    w_vals, w_oks = weekly_arr.tolist(), weekly_ok.tolist()
    ceil = math.ceil
    for i in range(n_orig):
        origin, _, scale, age, baseline = history[i]
        while pending and pending[0][0] < origin:
            tgt, p_base, p_d, p_w, p_r, p_point, p_lo, p_hi = pending.popleft()
            actual = values[tgt]
            if actual is None:
                continue
            if trained_count < _TRAIN:
                trained_count += 1
            base_err = actual - p_base
            if base_err < 0.0:
                base_err = -base_err
            for arm_i, pt in ((0, p_d), (1, p_w), (2, p_r)):
                if pt is None:
                    continue
                e_val = actual - pt
                if e_val < 0.0:
                    e_val = -e_val
                hd = heads[arm_i]
                c_a = cnts[arm_i]
                eb = errs[arm_i]
                bb = bases_r[arm_i]
                if c_a < _WIN:
                    eb[hd] = e_val
                    bb[hd] = base_err
                    if c_a < _BLOCK:
                        n0[arm_i] += e_val
                        o0[arm_i] += base_err
                    else:
                        n1[arm_i] += e_val
                        o1[arm_i] += base_err
                    cnts[arm_i] = c_a + 1
                else:
                    mid = hd + _BLOCK
                    if mid >= _WIN:
                        mid -= _WIN
                    me, mb = eb[mid], bb[mid]
                    n0[arm_i] += me - eb[hd]
                    o0[arm_i] += mb - bb[hd]
                    n1[arm_i] += e_val - me
                    o1[arm_i] += base_err - mb
                    eb[hd] = e_val
                    bb[hd] = base_err
                hd += 1
                if hd == _WIN:
                    hd = 0
                heads[arm_i] = hd
                last_tgts[arm_i] = tgt
                pushes[arm_i] += 1
                if pushes[arm_i] == 128 and cnts[arm_i] == _WIN:
                    sn0 = so0 = sn1 = so1 = 0.0
                    for k in range(_BLOCK):
                        i0 = hd + k
                        if i0 >= _WIN:
                            i0 -= _WIN
                        i1 = i0 + _BLOCK
                        if i1 >= _WIN:
                            i1 -= _WIN
                        sn0 += eb[i0]
                        so0 += bb[i0]
                        sn1 += eb[i1]
                        so1 += bb[i1]
                    n0[arm_i], o0[arm_i], n1[arm_i], o1[arm_i] = sn0, so0, sn1, so1
                    pushes[arm_i] = 0
            r_new = actual - p_point
            if sym_mode and r_new < 0.0:
                r_new = -r_new
            if res_cnt == res_win:
                sorted_res.pop(bisect_left(sorted_res, res_q[res_head]))
            else:
                res_cnt += 1
            res_q[res_head] = r_new
            res_head += 1
            if res_head == res_win:
                res_head = 0
            insort(sorted_res, r_new)
            if p_lo is not None:
                miss = 0 if p_lo <= actual <= p_hi else 1
                a_next = alpha + aci_lr * (0.10 - miss)
                alpha = alpha_lo_cap if a_next < alpha_lo_cap else (0.25 if a_next > 0.25 else a_next)
        p_d = p_w = p_r = None
        om1 = origin - 1
        best_ratio = None
        method = "persistence"
        point = baseline
        if d_oks[i]:
            val = d_vals[i]
            if has_bounds:
                if lower is not None and val < lower:
                    val = lower
                if upper is not None and val > upper:
                    val = upper
            p_d = float(val)
            if cnts[0] == _WIN and om1 - last_tgts[0] <= max_gap and o0[0] > 0.0 and n0[0] <= 0.95 * o0[0] and o1[0] > 0.0 and n1[0] <= 0.95 * o1[0]:
                best_ratio = (n0[0] + n1[0]) / (o0[0] + o1[0])
                method = "daily"
                point = p_d
        if w_oks[i]:
            val = w_vals[i]
            if has_bounds:
                if lower is not None and val < lower:
                    val = lower
                if upper is not None and val > upper:
                    val = upper
            p_w = float(val)
            if cnts[1] == _WIN and om1 - last_tgts[1] <= max_gap and o0[1] > 0.0 and n0[1] <= 0.95 * o0[1] and o1[1] > 0.0 and n1[1] <= 0.95 * o1[1]:
                rr = (n0[1] + n1[1]) / (o0[1] + o1[1])
                if best_ratio is None or rr < best_ratio:
                    best_ratio = rr
                    method = "weekly"
                    point = p_w
        change = changes[i]
        if change is not None:
            val = baseline + scale * change
            if has_bounds:
                if lower is not None and val < lower:
                    val = lower
                if upper is not None and val > upper:
                    val = upper
            p_r = float(val)
            if cnts[2] == _WIN and om1 - last_tgts[2] <= max_gap and o0[2] > 0.0 and n0[2] <= 0.95 * o0[2] and o1[2] > 0.0 and n1[2] <= 0.95 * o1[2]:
                rr = (n0[2] + n1[2]) / (o0[2] + o1[2])
                if best_ratio is None or rr < best_ratio:
                    best_ratio = rr
                    method = "ridge"
                    point = p_r
        if res_cnt < 8:
            b_lo = b_hi = None
        else:
            cp1 = res_cnt + 1
            if sym_mode:
                lvl = 1.0 - alpha
                if lvl < 0.0:
                    lvl = 0.0
                elif lvl > 1.0:
                    lvl = 1.0
                idx_r = max(0, min(res_cnt - 1, ceil(lvl * cp1) - 1))
                rad = sorted_res[idx_r] * interval_inflate
                b_lo = point - rad
                b_hi = point + rad
            else:
                lo_i = max(0, min(res_cnt - 1, math.floor(alpha * 0.5 * cp1) - 1))
                hi_i = max(0, min(res_cnt - 1, ceil((1.0 - alpha * 0.5) * cp1) - 1))
                e_lo = sorted_res[lo_i]
                e_hi = sorted_res[hi_i]
                b_lo = point + (e_lo if e_lo < 0.0 else 0.0) * interval_inflate
                b_hi = point + (e_hi if e_hi > 0.0 else 0.0) * interval_inflate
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
                "calibration_samples": res_cnt,
                "mature_training_rows": trained_count,
                "last_observation_age": age,
                "paired_support": {"daily": cnts[0], "weekly": cnts[1], "ridge": cnts[2]},
            }
        if origin + h - 1 < n:
            pending.append((origin + h - 1, baseline, p_d, p_w, p_r, point, b_lo, b_hi))
    while pending and pending[0][0] < n:
        tgt = pending.popleft()[0]
        if values[tgt] is not None and res_cnt < res_win:
            res_cnt += 1
    return {"estimate": None, "lower": None, "upper": None, "method": "abstained",
            "calibration_samples": res_cnt}
