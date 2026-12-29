"""Research-only anomaly scoring for a marked point process of physical state transitions.

Inputs are already source-adjudicated snapshots, not alarms, controller commands
to execute, or inferred regular-grid samples. A score exists only on receipt of
a physical state change. It cannot detect a silent fault in real time.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from math import log

import numpy as np

ARMS = ("global_mark", "first_mark", "state_dwell", "matched_max", "matched_sum", "second_joint")
GAP_S = 300
BACKOFF = 8.0


def _encoded(times, bits, width):
    if (not isinstance(times, np.ndarray) or not isinstance(bits, np.ndarray)
            or times.dtype.kind not in "ifu" or bits.dtype.kind not in "ibu"
            or times.ndim != 1 or bits.shape != (len(times), width)
            or not 1 <= len(times) <= 250_000 or not 2 <= width <= 32):
        raise ValueError("bounded physical state and clock arrays required")
    # No untrusted integer-to-float roundoff at the reproducible timing resolution.
    t = times.astype(float)
    if (not np.isfinite(t).all() or np.any(np.abs(t) > 1e12) or np.any(np.diff(t) < 0)
            or (bits > 1).any() or (bits < 0).any()):
        raise ValueError("invalid state digit or receipt chronology")
    mask = bits.astype(np.uint64) @ (np.uint64(1) << np.arange(width, dtype=np.uint64))
    return t, mask


def physical_rows(times, bits, width):
    """Indices of first and changed snapshots; drop manual-only and duplicate records identically."""
    _, mask = _encoded(times, bits, width)
    return np.flatnonzero(np.r_[True, mask[1:] != mask[:-1]])


def _emissions(times, bits, width):
    t, mask = _encoded(times, bits, width)
    if np.any(mask[1:] == mask[:-1]):
        raise ValueError("canonicalize duplicate physical rows before scoring; markers are not observations")
    prior_mark = None
    last = 0
    for i in range(1, len(t)):
        prev, curr = int(mask[last]), int(mask[i])
        elapsed = float(t[i] - t[last])
        last = i
        if elapsed > GAP_S:
            prior_mark = None
            continue
        flip = prev ^ curr
        token = (flip << 32) | (curr & flip)
        yield i, prev, prior_mark, token, elapsed
        prior_mark = token


def _rank_p(sorted_times, dt):
    """Two-sided empirical compatibility, including ties and finite-sample smoothing."""
    n = len(sorted_times)
    return min(1., 2*min(1+bisect_right(sorted_times, dt), 1+n-bisect_left(sorted_times, dt))/(n+1))


@dataclass
class Grammar:
    width: int
    base: Counter
    state: dict
    memory: dict
    elapsed: tuple
    by_state: dict
    by_transition: dict

    @classmethod
    def fit(cls, sessions, width):
        if type(width) is not int or not 2 <= width <= 32 or not isinstance(sessions, (list, tuple)):
            raise ValueError("bounded session list and width required")
        if not 1 <= len(sessions) <= 4096 or sum(len(t) for t, _ in sessions) > 250_000:
            raise ValueError("training cohort exceeds budget")
        base, s1, s2 = Counter(), defaultdict(Counter), defaultdict(Counter)
        dwell, ds, dmark = [], defaultdict(list), defaultdict(list)
        for times, bits in sessions:
            for _, state, prior, mark, dt in _emissions(times, bits, width):
                base[mark] += 1
                s1[state][mark] += 1
                if prior is not None:
                    s2[state, prior][mark] += 1
                if dt > 0:
                    dwell.append(dt)
                    ds[state].append(dt)
                    dmark[state, mark].append(dt)
        if sum(base.values()) < 64 or len(dwell) < 32:
            raise ValueError("insufficient positive clock and transition support")
        def counts(groups):
            return {k: (v, sum(v.values())) for k, v in groups.items()}
        def sorted_copy(groups):
            return {k: tuple(sorted(v)) for k, v in groups.items()}
        return cls(width, base, counts(s1), counts(s2), tuple(sorted(dwell)),
                   sorted_copy(ds), sorted_copy(dmark))

    @staticmethod
    def _mix_mark(table, key, mark, parent):
        counts, n = table.get(key, ({}, 0))
        return (counts.get(mark, 0) + BACKOFF * parent) / (n + BACKOFF)

    @staticmethod
    def _mix_dwell(table, key, dt, parent):
        a = table.get(key, ())
        return (len(a) * _rank_p(a, dt) + BACKOFF * parent) / (len(a) + BACKOFF)

    def score(self, times, bits):
        """Return full-row matrix and explicit availability; unknowns are NEVER scored as normal."""
        if not isinstance(times, np.ndarray) or times.ndim != 1 or not 1 <= len(times) <= 250_000:
            raise ValueError("bounded query clock required before allocating score rows")
        evidence = np.full((len(times), len(ARMS)), np.nan)
        den = sum(self.base.values()) + len(self.base) + 1
        for i, state, prior, mark, dt in _emissions(times, bits, self.width):
            p0 = (self.base.get(mark, 0) + 1) / den  # one out-of-vocabulary category
            p1 = self._mix_mark(self.state, state, mark, p0)
            p2 = self._mix_mark(self.memory, (state, prior), mark, p1) if prior is not None else p1
            # Zero elapsed under a coarsened clock means unresolved timing, not instantaneous motion.
            q1 = q2 = 1.
            if dt > 0:
                q1 = self._mix_dwell(self.by_state, state, dt, _rank_p(self.elapsed, dt))
                q2 = self._mix_dwell(self.by_transition, (state, mark), dt, q1)
            b, first, d = -log(p0), -log(p1), -log(q1)
            evidence[i] = b, first, d, max(first, d), first+d, -log(p2)-log(q2)
        return evidence, np.isfinite(evidence[:, 0])


def calibration(cases):
    """Unlabeled chronological reference; no fitting on the query or apparent anomaly."""
    if not isinstance(cases, (tuple, list)) or not cases or len(cases) > 4096:
        raise ValueError("bounded calibration sessions required")
    if any(a.ndim != 2 or a.shape[1] != len(ARMS) for a in cases) or sum(len(a) for a in cases) > 250_000:
        raise ValueError("invalid calibration panel")
    x = np.vstack(cases)
    valid = np.isfinite(x).all(axis=1)
    if valid.sum() < 128 or not np.all(valid | np.isnan(x).all(axis=1)):
        raise ValueError("partial or insufficient calibration support")
    return np.quantile(x[valid], [.90, .99], axis=0, method="higher")


def alerts(evidence, thresholds):
    """Entry/release are separate. A masked row makes the alarm state unknown and resets it."""
    if (thresholds.shape != (2, len(ARMS)) or not np.isfinite(thresholds).all()
            or (thresholds[1] < thresholds[0]).any()
            or evidence.ndim != 2 or not 1 <= len(evidence) <= 250_000 or evidence.shape[1] != len(ARMS)):
        raise ValueError("unaligned finite event thresholds required")
    present = np.isfinite(evidence).all(axis=1)
    if not np.all(present | np.isnan(evidence).all(axis=1)):
        raise ValueError("partial or infinite event evidence")
    out = np.zeros(evidence.shape, bool)
    current = np.zeros(len(ARMS), bool)
    for i, row in enumerate(evidence):
        if not present[i]:
            current[:] = False
        else:
            current = (current & (row > thresholds[0])) | (row > thresholds[1])
        out[i] = current
    return out, present
