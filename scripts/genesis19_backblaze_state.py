"""Research-only rolling evidence features for prospective three-day drive forecasting.

Reads up to seven prior within-device dates; never opens labels, a future row, the
network, or a model-specific lookup. Rates describe telemetry, not causal damage.
"""
from __future__ import annotations

import numpy as np

# Stable indices for the XVIII's eleven published inputs, in schema order.
_COUNTERS = (0, 2, 3, 4, 5, 6, 8, 9, 10)


def state_features(data: dict, rows: np.ndarray) -> np.ndarray:
    """Bounded activation and observation histories. A gap, reset or missing
    reading cuts only the respective history. Cross-device/model state is never used.

    Input: chronological rows grouped by serial; caller uses XVIII's validated
    loader. Each output row uses exclusively that origin and earlier readings.
    Exponentially weighted numerators and exposures share a two-day half-life;
    both are emitted so one day is distinguishable from seven quiet days.
    """
    raw, sn, model, day = (data[k] for k in ("raw", "sn", "model", "day"))
    r = np.asarray(rows)
    if r.ndim != 1 or r.dtype.kind not in "iu" or (r.size and (r.min() < 0 or r.max() >= len(day))):
        raise ValueError("invalid forecast origins")
    r = r.astype(np.int64, copy=False)
    rate = np.zeros((len(r), len(_COUNTERS)), dtype=np.float32)
    exp = np.zeros_like(rate)
    reset = np.zeros_like(rate)
    live = np.ones_like(rate, dtype=bool)
    hot = np.zeros(len(r), dtype=np.float32)
    temp_exp = np.zeros_like(hot)
    live_temp = np.ones(len(r), dtype=bool)
    for lag in range(1, 8):
        a, b = np.maximum(r - lag, 0), np.maximum(r - lag + 1, 0)
        contiguous = ((r >= lag) & (sn[a] == sn[b]) & (model[a] == model[b])
                      & ((day[b] - day[a]) == 1))
        before, after = raw[a[:, None], _COUNTERS], raw[b[:, None], _COUNTERS]
        # Missingness is not evidence of zero wear or of a failed drive.
        live &= contiguous[:, None] & (before >= 0) & (after >= 0)
        weight = np.float32(2 ** (-(lag - 1) / 2))
        down = after < before
        reset += weight * (live & down)
        live &= ~down
        exp += weight * live
        rate += weight * (live & (after > before))
        t0, t1 = raw[a, 7], raw[b, 7]
        live_temp &= contiguous & (t0 > 0) & (t0 < 110) & (t1 > 0) & (t1 < 110)
        hot += weight * np.where(live_temp, np.clip(t1-t0, -12, 12), 0)
        temp_exp += weight * live_temp
    return np.column_stack((rate / np.maximum(exp, 1), exp, reset,
                            hot / np.maximum(temp_exp, 1), temp_exp)).astype(np.float32)


def reader_state_contract() -> dict:
    return {"forecast_origin":"end_of_observed_calendar_day",
            "half_life_days":2, "lookback_intervals":7,
            "interval_geometry":"consecutive_observed_days_on_same_serial_and_model",
            "positive_direction":"increasing_raw_counter_not_physical_hazard",
            "runtime_enabled":False, "promotion_eligible":False}
