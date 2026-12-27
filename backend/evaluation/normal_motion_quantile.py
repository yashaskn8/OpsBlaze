"""Causal, normal-only conditional innovation model for scalar telemetry.

This separate research representation forecasts the ordinary upper tail of
motion, rather than learning the temporal extent of benchmark labels.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor

from backend.evaluation.multiscale_stream import ewma

MAX_ROWS = 500_000
QUANTILE = 0.95
CONTEXT_WIDTH = 10


def _previous(x: np.ndarray) -> np.ndarray:
    return np.r_[0.0, x[:-1]]


def _ratio(n: np.ndarray, d: np.ndarray) -> np.ndarray:
    n = np.abs(n)
    return n / np.maximum(np.maximum(d, n / 30.0), np.finfo(float).tiny)


def motion_features(values: np.ndarray, _times: np.ndarray | None = None) -> np.ndarray:
    """Column 0 is current nonconformity; 1..10 describe *previous* motion.

    Innovation magnitudes use previous EW level and prior absolute error at
    three prespecified spans plus the one-step difference. The target is the
    log of one plus the maximum normalized innovation. Its upper conditional
    quantile models ordinary jumps, volatility, flatness and persistent motion.
    Constant shifts and positive unit changes do not alter exact-data evidence.
    No absolute time, asset identity, total stream length or future is used.
    """
    raw = np.asarray(values)
    if raw.ndim != 1 or raw.dtype.kind not in "fiu" or not 1 <= len(raw) <= MAX_ROWS:
        raise ValueError("expected bounded nonempty telemetry")
    x = raw.astype(float, copy=False)
    if not np.isfinite(x).all() or np.max(np.abs(x)) > 1e100:
        raise ValueError("telemetry must be finite and bounded")
    # Center first to keep an exactly constant input exactly zero despite
    # floating-point EWMA arithmetic on a large DC level.
    x = x - x[0]
    dx = np.r_[0.0, np.diff(x)]
    magnitude = np.abs(dx)
    short = _previous(ewma(magnitude, 0.15))
    long = _previous(ewma(magnitude, 0.015))
    errors = [_ratio(dx, long)]
    for span in (8, 48, 288):
        alpha = 2 / (span + 1)
        baseline = _previous(ewma(x, alpha))
        residual = x - baseline
        errors.append(_ratio(residual, _previous(ewma(np.abs(residual), alpha))))
    components = np.log1p(np.column_stack(errors))
    target = components.max(axis=1)
    floor = np.finfo(float).tiny
    context = [
        *[_previous(components[:, k]) for k in range(4)],
        _previous(ewma(target, 0.15)),
        _previous(ewma(target, 0.015)),
        _previous(ewma((dx == 0).astype(float), 0.15)),
        _previous(ewma((dx == 0).astype(float), 0.015)),
        np.clip(
            np.log(np.maximum(short, floor)) - np.log(np.maximum(long, floor)), -12, 12
        ),
        np.clip(
            _ratio(_previous(ewma(dx, 0.05)), _previous(ewma(magnitude, 0.05))), 0, 1
        ),
    ]
    return np.column_stack([target, *context])


def _validated(features: np.ndarray) -> np.ndarray:
    f = np.asarray(features)
    if (
        f.ndim != 2
        or f.shape[1] != CONTEXT_WIDTH + 1
        or not 1 <= f.shape[0] <= MAX_ROWS
        or f.dtype.kind not in "fiu"
    ):
        raise ValueError("invalid bounded motion evidence matrix")
    f = f.astype(float, copy=False)
    if not np.isfinite(f).all() or np.max(np.abs(f)) > 30:
        raise ValueError("motion evidence values exceed finite bounds")
    return f


def fit_normal_motion_quantile(
    assets: Sequence[tuple[np.ndarray, np.ndarray]],
) -> HistGradientBoostingRegressor:
    """Fit equal-weight whole assets, keeping only explicitly normal targets.

    Anomaly rows never enter the learned conditional target. Past observed
    values remain available as causal inputs, including previous transients.
    """
    if not 1 <= len(assets) <= 256:
        raise ValueError("invalid training asset count")
    xs, ys, ws = [], [], []
    total = 0
    for features, labels in assets:
        f = _validated(features)
        y = np.asarray(labels)
        if (
            y.shape != (len(f),)
            or y.dtype.kind not in "biu"
            or not np.isin(y, [0, 1]).all()
        ):
            raise ValueError("expected aligned binary point labels")
        normal = y == 0
        size = int(normal.sum())
        if size == 0:
            raise ValueError(
                "normal-only estimation requires normal observations per asset"
            )
        total += len(f)
        if total > 2_000_000:
            raise ValueError("training observation budget exceeded")
        xs.append(f[normal, 1:])
        ys.append(f[normal, 0])
        ws.append(np.full(size, 1.0 / size))
    weights = np.concatenate(ws)
    weights *= len(weights) / weights.sum()
    model = HistGradientBoostingRegressor(
        loss="quantile",
        quantile=QUANTILE,
        max_iter=50,
        max_leaf_nodes=12,
        min_samples_leaf=80,
        l2_regularization=2.0,
        learning_rate=0.07,
        random_state=42,
        early_stopping=False,
    )
    model.fit(np.concatenate(xs), np.concatenate(ys), sample_weight=weights)
    return model


def exceedance_score(
    model: HistGradientBoostingRegressor, features: np.ndarray
) -> np.ndarray:
    """Actual minus past-conditioned normal quantile, then causal smoothing.

    The score is not a probability and the 95th conditional percentile does not
    guarantee a 5% error rate under serial dependence or domain drift.
    """
    f = _validated(features)
    forecast = model.predict(f[:, 1:])
    if forecast.shape != (len(f),) or not np.isfinite(forecast).all():
        raise ValueError("malformed normal quantile forecast")
    return ewma(f[:, 0] - np.clip(forecast, 0.0, np.log1p(30.0)), 0.25)
