"""Pre-registered request-local robust harmonic state forecast, 500-hour window.

Different from the IV direct-ridge/analogue ensemble: one causal damped local
trend plus rotating daily, weekly and modulation states. Fixed model-based
gains and bounded innovations. No fitted population, persistent tenant state,
external model, public API changes or case-specific calendar metadata.
"""

import math

import numpy as np

HORIZONS = (1, 3, 6)
WINDOW = 500
INITIAL = 24
CALIBRATION = 144
UNIT = 65536.0
CEILING = np.finfo(float).max / UNIT
DAMP = .85
HUBER = 4.
EMA = .10
SCALE_FLOOR = 1e-200

# daily 1..4, weekly 1..3, sidebands around the first two daily harmonics.
# The sidebands allow the daily waveform to vary over the week, with a
# stronger shrinkage than standalone daily terms.
FREQUENCIES = (
    *((k / 24, .010 / (k*k), 3.0 / (k*k)) for k in range(1, 5)),
    *((k / 168, .002 / (k*k), 2.0 / (k*k)) for k in range(1, 4)),
    *((k / 24 + side / 168, .001 / (k*k), .50 / (k*k))
      for k in (1, 2) for side in (-1, 1)),
)


def _geometry():
    d = 2 + 2 * len(FREQUENCIES)
    transition = np.zeros((d, d))
    transition[:2, :2] = [[1., DAMP], [0., DAMP]]
    observe = np.zeros(d)
    observe[0] = 1.
    process = [.04, .0005]
    prior = [10., .1]
    for i, (frequency, noise, variance) in enumerate(FREQUENCIES):
        j = 2 + 2*i
        c, s = math.cos(math.tau * frequency), math.sin(math.tau * frequency)
        transition[j:j+2, j:j+2] = [[c, -s], [s, c]]
        observe[j] = 1.
        process += [noise, noise]
        prior += [variance, variance]
    # Gains depend on the fixed design, not any observation. Joseph form
    # preserves covariance symmetry/positive semidefiniteness numerically.
    cov = np.diag(prior)
    q = np.diag(process)
    ident = np.eye(d)
    gains = np.empty((WINDOW - INITIAL, d))
    for i in range(len(gains)):
        predicted = transition @ cov @ transition.T + q
        column = predicted @ observe
        gain = column / (1. + observe @ column)
        corrected = ident - np.outer(gain, observe)
        cov = corrected @ predicted @ corrected.T + np.outer(gain, gain)
        cov = (cov + cov.T) * .5
        gains[i] = gain
    ahead = np.stack([observe @ np.linalg.matrix_power(transition, h) for h in HORIZONS])
    for array in (transition, observe, gains, ahead):
        array.setflags(write=False)
    return transition, observe, gains, ahead


_TRANSITION, _OBSERVE, _GAINS, _AHEAD = _geometry()


def _filtered_paths(values):
    """Points and spread at every issue after initial 24 actual readings.

    The returned row for origin t (0-based last observed slot) is t-23.
    No observations at t+1 or later are consulted for this row.
    """
    state = np.zeros(_TRANSITION.shape[0])
    state[0] = values[:INITIAL].mean()
    scale = max(float(np.abs(np.diff(values[:INITIAL])).mean()), .02 * state[0], SCALE_FLOOR)
    points = np.empty((len(values) - INITIAL + 1, len(HORIZONS)))
    spreads = np.empty(len(points))
    points[0] = np.maximum(0., _AHEAD @ state)
    spreads[0] = scale
    for i, actual in enumerate(values[INITIAL:]):
        state = _TRANSITION @ state
        prior = float(_OBSERVE @ state)
        residual = actual - prior
        # Nonzero relative scale when observed level genuinely changes.
        # Only this already observed target is used to update the state.
        practical = max(scale, .02 * max(abs(actual), abs(prior)), SCALE_FLOOR)
        bound = HUBER * practical
        innovation = max(-bound, min(bound, residual))
        state += _GAINS[i] * innovation
        scale = max((1. - EMA) * scale + EMA * min(abs(residual), bound),
                    .02 * abs(actual), SCALE_FLOOR)
        points[i+1] = np.maximum(0., _AHEAD @ state)
        spreads[i+1] = scale
    return points, spreads


def _intervals(values):
    points, scales = _filtered_paths(values)
    result = {}
    targets = values[-CALIBRATION:]
    rank = int(.05*(CALIBRATION+1)) - 1
    for j, h in enumerate(HORIZONS):
        earlier = np.arange(WINDOW - CALIBRATION - h, WINDOW - h) - (INITIAL - 1)
        point = float(points[-1, j])
        residual = targets - points[earlier, j]
        ratio = scales[-1] / np.maximum(scales[earlier], scales[-1] / 2)
        residual *= np.clip(ratio, .5, 2.)
        tails = np.partition(residual, (rank, CALIBRATION-rank-1))
        result[h] = (point, max(0., point + min(0., float(tails[rank]))),
                     point + max(0., float(tails[-rank-1])))
    return result


def forecast(values):
    """Finite nonnegative hourly window; empirical interval, not coverage guarantee."""
    if isinstance(values, np.ndarray):
        if values.shape != (WINDOW,) or values.dtype.kind not in "fiu":
            raise ValueError("expected one numeric series of 500 observed hourly values")
    elif not isinstance(values, (list, tuple)) or len(values) != WINDOW or any(
        isinstance(v, bool) or not isinstance(v, (float, int, np.integer, np.floating))
        for v in values
    ):
        raise ValueError("expected 500 numeric observations")
    try:
        data = np.asarray(values, dtype=float)
    except OverflowError as exc:
        raise ValueError("unrepresentable observation") from exc
    if not np.isfinite(data).all() or data.min() < 0:
        raise ValueError("expected finite nonnegative observations")
    if data.min() == data.max():
        return {h: (float(data[0]),) * 3 for h in HORIZONS}
    raw = _intervals(data / UNIT)
    output = {h: tuple(float(min(v, CEILING)) * UNIT for v in triple) for h, triple in raw.items()}
    if any(not (0. <= lo <= p <= hi and math.isfinite(hi)) for p, lo, hi in output.values()):
        raise ArithmeticError("invalid forecast interval")
    return output
