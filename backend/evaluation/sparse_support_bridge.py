"""Offline frozen sparse/dense evidence with explicit support and availability.

This is opt-in research, not a modification of the historical scalar bridge.
A normal-reference change is evidence, not a probability or diagnosis. Source
owners must independently establish the normal-history and arrival-time contracts.
"""
from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np

MAX_ROWS = 50_000
MAX_CHANNELS = 32
MAX_CELLS = 2_000_000
HEADS = ("sparse_max", "dense_rank", "constant_support_break_count")


def _shape(values):
    if (not isinstance(values, np.ndarray) or values.ndim != 2
            or values.dtype.kind not in "fiu" or not 1 <= len(values) <= MAX_ROWS
            or not 2 <= values.shape[1] <= MAX_CHANNELS):
        raise ValueError("expected bounded real telemetry matrix")
    return values


def _finite(values):
    if values.dtype.kind in "iu" and (np.any(values > 2**53)
            or values.dtype.kind == "i" and np.any(values < -2**53)):
        raise ValueError("integer telemetry exceeds exactly representable binary64 range")
    x = values.astype(float, copy=False)
    if not np.isfinite(x).all() or np.any(np.abs(x) > 1e100):
        raise ValueError("present telemetry must be finite, magnitude <= 1e100")
    return x


def _groups(groups):
    if not isinstance(groups, (tuple, list)) or not 3 <= len(groups) <= 256:
        raise ValueError("require at least three separately adjudicated normal groups")
    panels = [_shape(a) for a in groups]
    if (sum(a.size for a in panels) > MAX_CELLS or any(a.shape[1] != panels[0].shape[1] for a in panels)
            or any(len(a) < 16 for a in panels)):
        raise ValueError("reference group budget, shape or support mismatch")
    return [_finite(a) for a in panels]


def _immutable(*arrays):
    for a in arrays:
        a.setflags(write=False)


@dataclass(frozen=True, slots=True)
class Reference:
    center: np.ndarray
    spread: np.ndarray
    constant: np.ndarray
    tolerance: np.ndarray
    head_location: np.ndarray
    head_spread: np.ndarray

    @classmethod
    def fit(cls, normal_groups, *, constant_tolerance=None):
        """Freeze numeric scale and categorical support from adjudicated fit only.

        Tolerance is a declared absolute representation tolerance per channel
        (zero means exact stored equality), not an estimated variance for
        constant data. This object cannot tell if caller-provided groups are
        really independent or healthy.
        """
        groups = _groups(normal_groups)
        # Weighting each row equally is explicit; don't implicitly pad short
        # captures to make groups look equally supported.
        x = np.concatenate(groups)
        center = np.median(x, axis=0)
        constant = np.ptp(x, axis=0) == 0
        width = x.shape[1]
        if constant_tolerance is None:
            tol = np.zeros(width)
        else:
            if (not isinstance(constant_tolerance, np.ndarray) or constant_tolerance.shape != (width,)
                    or constant_tolerance.dtype.kind not in "fiu"):
                raise ValueError("need explicit per-channel absolute tolerance")
            tol = _finite(constant_tolerance).copy()
            if (tol < 0).any():
                raise ValueError("tolerance cannot be negative")
        lo, hi = np.quantile(x, [.25, .75], axis=0)
        mad = np.median(np.abs(x-center), axis=0)
        # Variable channels retain a span-supported scale even for sparse
        # discrete toggles. The tiny fallback is only for subnormal arithmetic.
        spread = np.maximum.reduce((1.4826*mad, (hi-lo)/1.349,
                                    .02*np.ptp(x, axis=0), tol,
                                    np.full(width, np.finfo(float).tiny)))
        fields = (center, spread, constant, tol)
        base = cls(*fields, np.zeros(len(HEADS)), np.ones(len(HEADS)))
        heads = base._heads(x)
        loc, p90 = np.quantile(heads, [.50,.90], axis=0)
        head_spread = np.maximum(p90-loc, [.10,.10,1.])
        _immutable(*fields,loc,head_spread)
        return cls(*fields,loc,head_spread)

    def _heads(self, x):
        delta = np.abs(x-self.center)
        numeric = np.zeros_like(delta)
        variable = ~self.constant
        if variable.any():
            # Stable log(1 + delta/scale) avoids clipping at z=25 and avoids
            # overflow when the physical units have extremely tiny scale.
            with np.errstate(divide="ignore"):
                numeric[:,variable] = np.logaddexp(
                    0., np.log(delta[:,variable])-np.log(self.spread[variable]))
        rank = math.ceil(math.sqrt(numeric.shape[1]))
        return np.column_stack((numeric.max(axis=1), np.partition(numeric,-rank,axis=1)[:,-rank],
                                (delta[:,self.constant] > self.tolerance[self.constant]).sum(axis=1)))

    def evidence(self, values, *, available=None):
        """A row is assessed only when all roster channels were available at issue.

        An upstream causal adapter owns the receipt clock. Absent channels do
        not enter the score and an unknown row is never reported as clear.
        Missing placeholders may be NaN or unbounded; they are never consumed.
        """
        x = _shape(values)
        if x.shape[1] != len(self.center):
            raise ValueError("channel roster differs from reference")
        if available is None:
            valid = np.ones(len(x), dtype=bool)
        else:
            if not isinstance(available, np.ndarray) or available.dtype != bool or available.shape != x.shape:
                raise ValueError("expected explicit channel availability mask")
            valid = available.all(axis=1)
        raw = np.full((len(x),len(HEADS)),np.nan)
        if valid.any():
            raw[valid] = self._heads(_finite(x[valid]))
        scaled = np.maximum(raw-self.head_location,0.)/self.head_spread
        # Calibration uses the maximum of the joint score, not an
        # independent uncorrected trigger per channel.
        joint = scaled.max(axis=1)
        _immutable(raw, scaled, joint, valid)
        return raw, scaled, joint, valid


@dataclass(frozen=True, slots=True)
class Decision:
    evidence: np.ndarray
    normalized: np.ndarray
    score: np.ndarray
    assessable: np.ndarray
    alert: np.ndarray


@dataclass(frozen=True, slots=True)
class CalibratedBridge:
    reference: Reference
    # Joint score + the three per-head ablations are each calibrated against
    # the same immutable whole-block rule and same groups.
    thresholds: np.ndarray
    blocks: int
    tail_rows: int
    block_size: int

    @classmethod
    def calibrate(cls, reference, normal_groups, *, block_size):
        if not isinstance(reference, Reference) or type(block_size) is not int or not 4 <= block_size <= 4096:
            raise ValueError("need reference and bounded causal calibration block size")
        groups = _groups(normal_groups)
        maxima = []
        tail = 0
        for x in groups:
            _, heads, joint, valid = reference.evidence(x)
            if not valid.all():
                raise ValueError("normal calibration cannot silently drop observations")
            n = len(x)//block_size
            if n == 0:
                raise ValueError("each calibration group needs a complete block")
            tail += len(x)-n*block_size
            scores = np.column_stack((joint,heads))
            maxima.append(scores[:n*block_size].reshape(n,block_size,-1).max(axis=1))
        blocks = np.concatenate(maxima)
        if len(blocks) < 20:
            raise ValueError("at least twenty complete normal calibration blocks required")
        # A conservative empirical block-maximum quantile, not a formal
        # finite-sample risk guarantee under serial/shared-environment drift.
        q = np.quantile(blocks,.95,axis=0,method="higher")
        _immutable(q)
        return cls(reference,q,len(blocks),tail,block_size)

    def predict(self, values, *, available=None):
        evidence, normalized, score, valid = self.reference.evidence(values,available=available)
        alert = np.column_stack((score,normalized)) > self.thresholds
        _immutable(alert)
        return Decision(evidence,normalized,score,valid,alert)
