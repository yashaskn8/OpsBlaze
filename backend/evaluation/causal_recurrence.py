"""Bounded causal analog forecasting for repeating scalar telemetry contexts.

Each forecast compares only completed historical contexts and their observed
next differences. A recurring large step is unlike an unprecedented step.
Features are local evidence, not calibrated probabilities or deployment policy.
"""

from __future__ import annotations

import numpy as np

from backend.evaluation.multiscale_stream import ewma, multiscale_features

MAX_ROWS = 500_000
BLOCK = 512
CONTEXT = 16
NEIGHBORS = 5
# Dense recent history, increasingly sparse older references. Geometric
# spacing and powers of two are fixed independent of a dataset's labels.
OFFSETS = np.unique(
    np.r_[np.arange(17, 65), np.rint(np.geomspace(65, 4096, 64)).astype(int)]
)
OFFSETS.flags.writeable = False
FEATURE_NAMES = (
    "analog_ready",
    "context_nearest",
    "context_median",
    "forecast_nearest_error",
    "forecast_median_error",
    "forecast_spread",
    "forecast_signed_tail",
    "forecast_nearest_persistence",
    "forecast_median_persistence",
)


def _bounded_ratio(numerator: np.ndarray, scale: np.ndarray, cap: float) -> np.ndarray:
    """Finite magnitude ratio, including an exactly flat/zero-scale history."""
    # Avoid divide overflow before clipping; bounds on inputs make abs safe.
    magnitude = np.abs(numerator)
    denominator = np.maximum.reduce(
        [
            np.broadcast_to(scale, magnitude.shape),
            magnitude / cap,
            np.full_like(magnitude, np.finfo(float).tiny),
        ]
    )
    return magnitude / denominator


def recurrence_features(values: np.ndarray) -> np.ndarray:
    """Return nine prefix-invariant features using a bounded analog bank.

    Absolute levels and short finite differences represent each historical
    context. Distances use only *prior* exponentially averaged increments, so
    a common affine rescaling of measurements does not change the evidence.
    An analog's known next difference is eligible only if its context and
    observed outcome both precede the entire query context. Ties prefer the
    most recent references; the current outcome never selects neighbors.

    Time O(n * len(OFFSETS) * 5), working memory O(n + BLOCK * len(OFFSETS)).
    The fixed bank is intentionally approximate: there is no claim of exact
    matrix-profile search or an iid/conformal probability on dependent data.
    """
    raw = np.asarray(values)
    if raw.ndim != 1 or raw.dtype.kind not in "fiu" or not 1 <= raw.size <= MAX_ROWS:
        raise ValueError("expected a bounded nonempty numeric vector")
    x = raw.astype(float, copy=False)
    if not np.isfinite(x).all() or np.max(np.abs(x)) > 1e100:
        raise ValueError("telemetry magnitude must be finite and bounded")
    n = len(x)
    ix = np.arange(n)
    last = x[np.maximum(ix - 1, 0)]
    delta = x - last
    # Five dimensions represent completed context ending strictly at t-1.
    context = np.column_stack(
        [last] + [last - x[np.maximum(ix - h - 1, 0)] for h in (1, 2, 4, 8)]
    )
    scales = np.empty_like(context)
    for j in range(context.shape[1]):
        # Level distance uses a broader step scale. Every other scale uses
        # completed finite differences; neither reads the new x[t].
        observed = (
            abs(context[:, j]) if j else abs(last - x[np.maximum(ix - CONTEXT - 1, 0)])
        )
        scales[:, j] = ewma(observed, 0.025)
    delta_scale = np.r_[0.0, ewma(abs(delta), 0.025)[:-1]]
    output = np.zeros((n, len(FEATURE_NAMES)), dtype=float)
    # Start when at least K references have their own full history.
    start = int(CONTEXT + OFFSETS[NEIGHBORS - 1])
    for lo in range(start, n, BLOCK):
        q = np.arange(lo, min(n, lo + BLOCK))
        bank = q[:, None] - OFFSETS
        valid = bank >= CONTEXT
        bank = np.maximum(bank, 0)
        distance = np.zeros(bank.shape)
        for j in range(context.shape[1]):
            error = context[q, j, None] - context[bank, j]
            scale = np.maximum(scales[q, j, None], scales[bank, j])
            distance += _bounded_ratio(error, scale, 12.0)
        distance /= context.shape[1]
        distance[~valid] = np.inf
        # Stable sort yields deterministic nearest-first ties by lag.
        nn = np.argsort(distance, axis=1, kind="stable")[:, :NEIGHBORS]
        nearest = np.take_along_axis(bank, nn, axis=1)
        d = np.take_along_axis(distance, nn, axis=1)
        if not np.isfinite(d).all():
            raise RuntimeError("eligible analog-count invariant failed")
        analog = delta[nearest]
        center = np.median(analog, axis=1)
        scale = np.maximum(delta_scale[q], np.median(delta_scale[nearest], axis=1))
        min_error = _bounded_ratio(delta[q, None] - analog, scale[:, None], 30.0).min(
            axis=1
        )
        median_error = _bounded_ratio(delta[q] - center, scale, 30.0)
        spread = _bounded_ratio(
            np.max(analog, axis=1) - np.min(analog, axis=1), scale, 30.0
        )
        # Exact mid-rank in the historical conditional innovation sample; no
        # tie amplification, including a perfectly flat stream.
        less = (analog < delta[q, None]).sum(axis=1)
        equal = (analog == delta[q, None]).sum(axis=1)
        tail = np.abs((less + 0.5 * equal) / NEIGHBORS - 0.5) * 2.0
        output[q, :7] = np.column_stack(
            [
                np.ones(len(q)),
                d[:, 0],
                d[:, NEIGHBORS // 2],
                min_error,
                median_error,
                spread,
                tail,
            ]
        )
    output[:, 7] = ewma(output[:, 3], 0.1)
    output[:, 8] = ewma(output[:, 4], 0.04)
    return output


def augmented_recurrence_features(values: np.ndarray, _times: np.ndarray) -> np.ndarray:
    """Existing 19 features plus independent contextual recurrence evidence."""
    return np.column_stack([multiscale_features(values), recurrence_features(values)])
