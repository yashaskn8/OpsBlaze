"""Read-only prequential Atlas forecasting. One row per site at each UTC bin close."""

from __future__ import annotations

import numpy as np

from scripts.genesis12_w2_onset_eval import LOSS_THR

SLOTS_PER_DAY = 288


def validate(data: np.ndarray) -> None:
    if (
        data.ndim != 3
        or data.shape[2] != 6
        or data.dtype.kind != "f"
        or not 1 <= data.shape[0] <= 256
        or not 2 <= data.shape[1] <= 31 * SLOTS_PER_DAY
        or np.isinf(data).any()
        or (data < 0).any()
        or (data[:, :, (0, 5)] > 1).any()
        or (data[:, :, 1:5] > 1e6).any()
    ):
        raise ValueError("invalid Atlas six-channel panel")


def prior(training: np.ndarray, h: int) -> float:
    """Empirical Bayes horizon prior from complete development windows."""
    validate(training)
    w = np.lib.stride_tricks.sliding_window_view(training[:, :, 0], h + 1, axis=1)
    healthy = (w[..., 0] < LOSS_THR) & np.isfinite(w).all(axis=-1)
    if not healthy.any():
        raise ValueError("no training windows")
    return float(
        (0.5 + ((w >= LOSS_THR).any(axis=-1) & healthy).sum()) / (1 + healthy.sum())
    )


def _robust(values: np.ndarray, floor: float) -> tuple[np.ndarray, np.ndarray]:
    """XII trailing median/MAD on the last 96 finite observations, excluding now."""
    med = np.zeros_like(values)
    z = np.zeros_like(values)
    for site, series in enumerate(values):
        ix = np.flatnonzero(np.isfinite(series))
        if len(ix) <= 12:
            continue
        history = np.lib.stride_tricks.sliding_window_view(
            np.pad(series[ix], (96, 0), constant_values=np.nan), 96
        )[12:-1]
        m = np.nanmedian(history, axis=1)
        scale = np.nanmedian(np.abs(history - m[:, None]), axis=1) * 1.4826
        med[site, ix[12:]] = m
        z[site, ix[12:]] = ((series[ix[12:]] - m) / np.maximum(scale, floor)).clip(
            -2, 6
        )
    return med, z


def _peers(values: np.ndarray) -> np.ndarray:
    count = np.isfinite(values)
    finite = np.nan_to_num(values)
    return (finite.sum(axis=0) - finite) / np.maximum(count.sum(axis=0) - count, 1)


def features(data: np.ndarray) -> np.ndarray:
    """Construct the eleven historical XII ping covariates without future imputation."""
    validate(data)
    loss, avg, peak, jitter, ttl, timeout = data.transpose(2, 0, 1)
    observed = np.isfinite(loss)
    event = np.where(observed, loss >= LOSS_THR, np.nan)
    rtt = np.where(observed, avg, np.nan)
    med, z = _robust(rtt, 1.0)
    _, jit = _robust(np.where(observed, jitter, np.nan), 0.5)
    ratio = np.where(
        (med > 0) & np.isfinite(peak), (peak / np.maximum(1, med) - 1).clip(0, 6), 0
    )
    x = np.zeros((*loss.shape, 11))
    x[..., 4] = _peers(event)
    x[..., 5], x[..., 6], x[..., 7] = z, jit, ratio
    x[..., 10] = np.minimum(_peers(avg) / 100 + _peers(loss), 5)
    for site, row in enumerate(event):
        ix = np.flatnonzero(observed[site])
        counts = np.r_[0, np.cumsum(row[ix])]
        positions = np.arange(1, len(ix) + 1)
        x[site, ix, 3] = (
            counts[1:] - counts[(positions - 12).clip(0)]
        ) / positions.clip(1, 12)
        tv = np.flatnonzero(observed[site] & np.isfinite(ttl[site]))
        x[site, tv[1:], 8] = np.abs(np.diff(ttl[site, tv])) >= 1
        fast = slow = 0.02
        streak = misses = 0
        for t in ix:
            fast = 0.30 * row[t] + 0.70 * fast
            slow = 0.04 * row[t] + 0.96 * slow
            streak = streak + 1 if t and row[t] == row[t - 1] else 1
            misses = misses + 1 if timeout[site, t] > 0.5 else 0
            x[site, t, :3] = fast, slow, np.log1p(streak)
            x[site, t, 9] = min(misses, 5)
    return x


def _expit(z: np.ndarray) -> np.ndarray:
    return 1 / (1 + np.exp(-z.clip(-30, 30)))


def _mixture(p: np.ndarray, log_weights: np.ndarray) -> np.ndarray:
    w = np.exp(log_weights - log_weights.max(axis=1, keepdims=True))
    return (p * w).sum(axis=1) / w.sum(axis=1)


def regime(loss: np.ndarray, base: float) -> dict[int, np.ndarray]:
    """Filter a persistent latent failure intensity and integrate its survival curve.

    A regime redraw occurs with probability 1/96 each slot. Anchor its stationary
    mean to the development one-step rate. The likelihood is observed only on
    healthy-to-observed transitions. An ongoing outage cannot reinforce a forecast.
    """
    mass = np.array([0.46, 0.34, 0.17, 0.025, 0.005])
    levels = np.array([0.03, 0.3, 3, 10, 30])
    rate = np.minimum(0.99, base * levels / (levels @ mass))
    move = (95 * np.eye(len(mass)) + mass) / 96
    survive = move * (1 - rate)
    risk = {
        h: 1 - np.linalg.matrix_power(survive, h).sum(axis=1) for h in (1, 3, 6, 12)
    }
    posterior = np.tile(mass, (len(loss), 1))
    out = {h: np.full_like(loss, np.nan, dtype=float) for h in risk}
    for t, row in enumerate(loss.T):
        if t:
            posterior = posterior @ move
            observed = (loss[:, t - 1] < LOSS_THR) & np.isfinite(row)
            likelihood = np.where(row[:, None] >= LOSS_THR, rate, 1 - rate)
            posterior[observed] *= likelihood[observed]
            posterior /= posterior.sum(axis=1, keepdims=True)
        for h, conditional in risk.items():
            out[h][:, t] = np.where(row < LOSS_THR, posterior @ conditional, np.nan)
    return out


def forecast(
    data: np.ndarray, h: int, base: float, *, x: np.ndarray | None = None
) -> dict[str, np.ndarray]:
    """Point-in-time probabilities. No call accepts event labels or packet onset times."""
    validate(data)
    if h not in (1, 3, 6, 12) or not 0 < base < 1:
        raise ValueError("invalid lead or prior")
    if x is None:
        x = features(data)
    loss = data[:, :, 0]
    n, slots = loss.shape
    names = ("trailing_prevalence", "loss_only", "ping_mm", "renewal", "hazard")
    out = {name: np.full_like(loss, np.nan, dtype=float) for name in names}
    sites = np.arange(n)
    total, positive = np.zeros((2, n))
    weights = {d: (np.zeros((n, d)), np.full(n, -3.8)) for d in (5, 11)}
    # Hierarchical survival estimates. First four experts see only time and recurrence.
    # Conditioning is learned separately per probe, never by probe identity across panels.
    context = np.stack(
        [
            np.broadcast_to(np.arange(slots) % 4, loss.shape),
            np.digitize(x[..., 2], np.log1p([3, 13, 72])),
            (x[..., 5] >= 2) * 2 + (x[..., 6] >= 2),
            (x[..., 8] > 0) * 2 + (x[..., 4] > 0),
        ],
        axis=2,
    )
    counts = np.zeros((n, 4, 4, 2))
    offsets = sites[:, None], np.arange(4)
    site_n, site_pos, fast_n, fast_pos = np.zeros((4, n))
    log_weight = np.zeros((n, 6))
    pending = np.zeros((h, n, 6))
    for t in range(slots):
        if t >= h:
            start = t - h
            observed = np.isfinite(loss[:, start + 1 : t + 1])
            y = (loss[:, start + 1 : t + 1] >= LOSS_THR).any(axis=1).astype(float)
            healthy = loss[:, start] < LOSS_THR
            # Keep XII's partial-window update only on its own three comparators.
            ok = healthy & observed.any(axis=1)
            total += ok
            positive += ok * y
            for d, (w, bias) in weights.items():
                f = x[:, start, :d]
                error = (_expit((f * w).sum(axis=1) + bias) - y) * ok
                w -= 0.04 * (error[:, None] * f + 0.015 * ok[:, None] * w)
                bias -= 0.04 * error
            full = healthy & observed.all(axis=1)
            site_n += full
            site_pos += full * y
            fast_n = 0.98 * fast_n + full
            fast_pos = 0.98 * fast_pos + full * y
            counts[*offsets, context[:, start]] += np.stack([full, full * y], axis=1)[
                :, None
            ]
            last = pending[t % h]
            # Temper overlapping likelihoods and forget obsolete evidence after a day.
            likelihood = np.where(y[:, None] > 0, last, 1 - last)
            log_weight = (
                0.9976 * log_weight + full[:, None] * np.log(likelihood.clip(1e-12)) / h
            )

        out["trailing_prevalence"][:, t] = (positive + 1) / (total + 2)
        for d, name in ((5, "loss_only"), (11, "ping_mm")):
            w, bias = weights[d]
            out[name][:, t] = _expit((x[:, t, :d] * w).sum(axis=1) + bias).clip(
                1e-6, 1 - 1e-6
            )
        site = (site_pos + 48 * base) / (site_n + 48)
        fast = (fast_pos + 12 * site) / (fast_n + 12)
        denom, num = counts[*offsets, context[:, t]].transpose(2, 0, 1)
        conditional = (num + 48 * site[:, None]) / (denom + 48)
        experts = pending[t % h]
        experts[:, 0], experts[:, 1], experts[:, 2:] = site, fast, conditional
        out["renewal"][:, t] = _mixture(experts[:, :4], log_weight[:, :4])
        out["hazard"][:, t] = _mixture(experts, log_weight)

    for p in out.values():
        p[~(loss < LOSS_THR)] = np.nan
    return out
