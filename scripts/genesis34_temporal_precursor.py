"""Point-in-time directional transition and conditional model-tail cues.

This offline experimental feature family treats SMART as observed vendor
telemetry, not proof of degradation or causal failure. No future or label
field is read during feature extraction.
"""

from dataclasses import dataclass
import numpy as np

RAW = (0, 3, 8, 9)  # SMART 5/187/197/198 raw, existing eleven-field order
NORMAL = (11, 14, 16, 17)  # same four normalized fields, 18-field extra order
DIM = 8
STAT_DIM = 32
AUG_DIM = 8
MIN_REFERENCE = 100


def _fields(d, rows):
    raw = d["raw"][np.asarray(rows)[:, None], RAW]
    normalized = (
        d["normalized_precursor"][rows]
        if "normalized_precursor" in d
        else d["extra"][np.asarray(rows)[:, None], NORMAL]
    )
    observed = np.column_stack((raw, normalized)).astype(np.float32)
    valid = np.isfinite(observed) & (observed >= 0)
    vals = np.maximum(observed, 0)
    np.log1p(vals[:, :4], out=vals[:, :4])
    vals[:, 4:] /= 100.0
    return vals, valid


def trajectory_features(d, rows):
    """Signed run, recent-vs-older contrast, and observation exposures.

    Seven exact consecutive intervals of the same serial/model. No crossing
    a missing value, gap, source epoch, or previous opposite-sign transition.
    A decrease is a recorded decrease, not automatically a reset or recovery.
    A zero is an actual stable interval; absent evidence stays NaN.
    """
    r = np.asarray(rows)
    day, sn, model = (d[k] for k in ("day", "sn", "model"))
    if (
        r.ndim != 1
        or r.dtype.kind not in "iu"
        or (len(r) and (r.min() < 0 or r.max() >= len(day)))
    ):
        raise ValueError("invalid origins")
    r = r.astype(np.int64, copy=False)
    shape = (len(r), DIM)
    sign = np.zeros(shape, np.int8)
    available = np.ones(shape, bool)
    run = np.zeros(shape, np.float32)
    count = np.zeros(shape, np.int8)
    recent = np.zeros(shape, np.float32)
    nr = np.zeros(shape, np.int8)
    older = np.zeros(shape, np.float32)
    no = np.zeros(shape, np.int8)
    after, after_valid = _fields(d, r)
    for lag in range(1, 8):
        left = np.maximum(r - lag, 0)
        right = np.maximum(r - lag + 1, 0)
        same = (
            (r >= lag)
            & (sn[left] == sn[right])
            & (model[left] == model[right])
            & (day[right] - day[left] == 1)
        )
        before, before_valid = _fields(d, left)
        available &= same[:, None] & before_valid & after_valid
        delta = after - before
        direction = np.sign(np.where(available, delta, 0.0)).astype(np.int8)
        # Earlier opposing changes are a distinct observed directional epoch;
        # do not sum across them or turn a reset into artificial acceleration.
        compatible = (sign == 0) | (direction == 0) | (direction == sign)
        available &= compatible
        sign = np.where(
            available & (sign == 0) & (direction != 0), direction, sign
        ).astype(np.int8)
        run += np.where(available, delta, 0.0)
        count += available
        if lag <= 2:
            recent += np.where(available, delta, 0.0)
            nr += available
        else:
            older += np.where(available, delta, 0.0)
            no += available
        after, after_valid = before, before_valid
    run = np.where(count > 0, run, np.nan)
    contrast = np.full(shape, np.nan, np.float32)
    matched = (nr == 2) & (no >= 2)
    contrast[matched] = recent[matched] / nr[matched] - older[matched] / no[matched]
    return np.column_stack(
        (run, contrast, count.astype(np.float32), no.astype(np.float32))
    ).astype(np.float32)


@dataclass(frozen=True)
class EmpiricalTail:
    values: np.ndarray
    cumulative: np.ndarray

    @classmethod
    def fit(cls, values):
        u, c = np.unique(values, return_counts=True)
        return cls(u, np.cumsum(c, dtype=np.int64))

    def signed(self, values):
        n = int(self.cumulative[-1])
        low = np.searchsorted(self.values, values, side="right")
        high = np.searchsorted(self.values, values, side="left")
        lower = np.where(low > 0, self.cumulative[np.maximum(low - 1, 0)], 0)
        upper = n - np.where(high > 0, self.cumulative[np.maximum(high - 1, 0)], 0)
        # Include ties and one finite-sample pseudocount. Stable zero is neutral.
        p = np.where(values < 0, lower, upper)
        return np.where(
            values == 0, 0.0, -np.log10((p + 1) / (n + 1)) * np.sign(values)
        )


def _length_strata(stats, feature):
    support = stats[:, 16 + feature] if feature < 8 else stats[:, 24 + feature - 8]
    return (support >= (3 if feature < 8 else 4)).astype(np.int8)


def build_reference(stats, models, known_negative):
    """Only earlier historically known-negative measured transitions.
    No cross-vendor pooled fallback and no model identity feature is emitted.
    """
    ref = {}
    for model in np.unique(models[known_negative]):
        group = np.flatnonzero(known_negative & (models == model))
        if len(group) < MIN_REFERENCE:
            continue
        local = stats[group]
        for f in range(2 * DIM):
            length = _length_strata(local, f)
            for s in (0, 1):
                values = local[(length == s) & np.isfinite(local[:, f]), f]
                if len(values) >= MIN_REFERENCE:
                    ref[(int(model), f, s)] = EmpiricalTail.fit(values)
    return ref


def augment(stats, models, ref):
    """Maximum same-model signed tail novelty across measured components.

    Eight cues: run/contrast × raw/normalized × upward/downward. Missing
    support remains NaN; a group with an actual observed stable value has
    zero directional novelty. No separate availability flags are scores.
    """
    n = len(stats)
    signed = np.full((n, 2 * DIM), np.nan, np.float32)
    for model in np.unique(models):
        ix = np.flatnonzero(models == model)
        local = stats[ix]
        for f in range(2 * DIM):
            strata = _length_strata(local, f)
            values = local[:, f]
            for s in (0, 1):
                table = ref.get((int(model), f, s))
                if table is None:
                    continue
                ok = (strata == s) & np.isfinite(values)
                signed[ix[ok], f] = table.signed(values[ok])
    out = np.full((n, AUG_DIM), np.nan, np.float32)
    for f, (start, stop) in enumerate(((0, 4), (4, 8), (8, 12), (12, 16))):
        v = signed[:, start:stop]
        present = np.isfinite(v).any(1)
        out[present, 2 * f] = np.max(
            np.maximum(np.where(np.isfinite(v[present]), v[present], 0.0), 0.0), axis=1
        )
        out[present, 2 * f + 1] = np.max(
            np.maximum(-np.where(np.isfinite(v[present]), v[present], 0.0), 0.0), axis=1
        )
    return out
