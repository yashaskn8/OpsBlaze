"""Offline, design-conditional lagged effect bounds. Never a causal certificate.

This is an edge query, not graph discovery. The input is a pre-specified,
aligned source contrast, target response and independently recorded upstream
instrument. Caller-supplied design records are assertions, not verification of
exclusion, exogeneity or sensor physics. There is no production dispatch.
"""

from dataclasses import dataclass
from math import copysign, sqrt
from numbers import Integral, Real
from statistics import NormalDist

import numpy as np


@dataclass(frozen=True)
class InstrumentContract:
    origin: str
    scope: str
    source_lag: int
    instrument_lag: int
    independent_assignment: bool
    exclusion_justified: bool
    correct_alignment: bool
    additive_response: bool
    stable_observation: bool

    def sufficient(self):
        flags = (self.independent_assignment, self.exclusion_justified,
                 self.correct_alignment, self.additive_response, self.stable_observation)
        # Lags are relative to the target, not to the immediately preceding node.
        lags = (self.source_lag, self.instrument_lag)
        return (all(isinstance(s, str) and s.strip() for s in (self.origin, self.scope))
                and all(isinstance(k, Integral) and not isinstance(k, bool) for k in lags)
                and 0 < self.source_lag <= self.instrument_lag and all(v is True for v in flags))


def _hac(m):
    """Bartlett long-run covariance with predeclared n^(1/3) bandwidth."""
    centered = m - m.mean(axis=0)
    n = len(m)
    width = min(int(n ** (1 / 3)), n - 1)
    out = centered.T @ centered / n
    for lag in range(1, width + 1):
        c = centered[lag:].T @ centered[:-lag] / n
        out += (1.0 - lag / (width + 1)) * (c + c.T)
    return out


def _quadratic_set(a, b, c):
    """Closed intervals satisfying a*x^2+b*x+c <= 0, None means infinity."""
    if a == 0:
        if b == 0:
            return [[None, None]] if c <= 0 else []
        bound = -c/b
        return [[None, bound]] if b > 0 else [[bound, None]]
    disc = b*b - 4*a*c
    # Roundoff at tangency: expand rather than manufacture an empty set.
    tol = 64*np.finfo(float).eps*(b*b + abs(4*a*c))
    if disc < -tol:
        return [] if a > 0 else [[None, None]]
    q = -0.5 * (b + copysign(sqrt(max(disc, 0.0)), b))
    roots = sorted((q/a, c/q)) if q else [0.0, 0.0]
    if a > 0:
        return [roots]
    return [[None, roots[0]], [roots[1], None]] if roots[0] < roots[1] else [[None, None]]


def _unresolved(reason):
    return dict(status="unresolved", reason=reason, effect_set=[[None, None]],
                certified=False, secondary="not_assessed", conditional_point=None)


def assess_edge(x, y, *, instrument=None, contract=None, margin=0.15):
    """Test a predeclared effect; 'within margin' is NOT an absent graph edge.

    Raw values must be aligned before calling. Predeclared effect margin is in
    outcome/source units. No adjustment is made for searching lags/instruments.
    Never pass a topology-inferred instrument as a validated design.
    """
    if not isinstance(margin, Real) or isinstance(margin, bool) or not np.isfinite(margin) or margin <= 0:
        raise ValueError("margin must be a finite positive effect in native units")
    if (instrument is None or not isinstance(contract, InstrumentContract)
            or not contract.sufficient()):
        return _unresolved("missing_or_unjustified_instrument_design")
    arrs = [np.asarray(a, dtype=float) for a in (x, y, instrument)]
    if any(a.ndim != 1 for a in arrs) or len({a.size for a in arrs}) != 1:
        raise ValueError("aligned one-dimensional series of equal length required")
    if len(arrs[0]) < 128 or any(not np.isfinite(a).all() for a in arrs):
        return _unresolved("insufficient_complete_regular_history")
    # Scale before centering to avoid overflow from ordinary sums. Preserve
    # original effect units on return. Reject numerically degenerate channels.
    scales = [float(np.max(np.abs(a))) for a in arrs]
    if min(scales) == 0:
        return _unresolved("constant_channel")
    x, y, z = [a/s - np.mean(a/s) for a, s in zip(arrs, scales, strict=True)]
    if any(np.ptp(a) < 1e-12 for a in (x,y,z)):
        return _unresolved("numerically_constant_channel")
    n = len(x)
    m = np.column_stack((z*y, z*x))
    u, v = m.mean(axis=0)
    cov = _hac(m)
    # Rank-zero uncertainty (e.g. wholly deterministic repeated samples) or
    # numerically indefinite HAC: no empirical stochastic uncertainty claim.
    if not np.isfinite(cov).all() or np.linalg.eigvalsh(cov).min() <= 0:
        return _unresolved("degenerate_long_run_covariance")
    q = NormalDist().inv_cdf(0.995)**2 / n
    coeff = (v*v-q*cov[1,1], -2*(u*v-q*cov[0,1]), u*u-q*cov[0,0])
    intervals = _quadratic_set(*coeff)
    ratio = scales[1]/scales[0]
    if not np.isfinite(ratio) or ratio == 0:
        return _unresolved("unrepresentable_units")
    intervals = [[None if a is None else float(a*ratio) for a in ends] for ends in intervals]
    if any(a is not None and not np.isfinite(a) for ends in intervals for a in ends):
        return _unresolved("unrepresentable_effect_bound")
    # Weak instruments yield an unbounded or disjoint AR set, not a
    # significant point estimate. A secondary moment may indicate omitted
    # mechanisms, but it is not a recovered hidden parent.
    out = _unresolved("effect_not_separated")
    out.update(effect_set=intervals, n=n, level=0.99, origin=contract.origin, scope=contract.scope)
    if len(intervals) != 1 or None in intervals[0]:
        out["reason"] = "weak_or_unbounded"
        return out
    lo, hi = intervals[0]
    if lo > margin:
        out["status"] = "conditional_material_positive"
    elif hi < -margin:
        out["status"] = "conditional_material_negative"
    elif -margin <= lo and hi <= margin:
        out["status"] = "conditional_within_margin"
    if out["status"] != "unresolved":
        out["reason"] = "design_conditional_interval"
    if v == 0:
        return out
    beta = u/v
    point = float(beta*ratio)
    out["conditional_point"] = point if np.isfinite(point) else None
    # Hausman-style testing moment E[X(Y-bX)] with beta estimated from E[Zr]=0.
    # Influence correction includes slope uncertainty; no data-selected lag.
    e = y-beta*x
    correction = np.mean(x*x)/v
    score = x*e - correction*z*e
    var = _hac(score[:,None])[0,0]
    if var > 0 and np.isfinite(var):
        statistic = abs(np.mean(x*e)) / sqrt(var/n)
        out["secondary"] = ("unexplained_source_residual_dependence"
                            if statistic > NormalDist().inv_cdf(.995)
                            else "not_resolved")
    return out
