"""Offline set-valued resource localization for bounded, quantized path telemetry.

Within the explicitly specified additive model, return every feasible support.
These are alternative resource sets, not confirmed faults. No data acquisition,
tenant store, operational clients, default runtime registration or actions.
"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
from math import comb
from operator import index
from typing import Sequence


@dataclass(frozen=True)
class Enumeration:
    status: str
    possible_supports: tuple[tuple[int, ...], ...]
    hypotheses_examined: int


def _integer(x) -> int:
    if isinstance(x, bool):
        raise ValueError("integer tick, not Boolean, required")
    try:
        return index(x)
    except TypeError as exc:
        raise ValueError("integer tick required") from exc


def bounded_route_origins(
    routes: Sequence[Sequence[int]], lower: Sequence[int], upper: Sequence[int], *,
    minimum_effect: int = 1, maximum_effect: int = 8, max_faults: int = 2,
    intercept_limit: int = 8, hypothesis_budget: int = 1024,
) -> Enumeration:
    """Test 0/1/2 simultaneous sources; reject partial searches as unidentified.

    lower[i] <= drift + sum(A[i,j] * strength[j]) <= upper[i].
    Every admissible integer assignment must use 0..intercept_limit drift and
    minimum_effect..maximum_effect per active source. Never use the best fit to
    erase an observational alias. All-zero columns remain possible if compatible.
    Missing paths must be omitted, not filled with zero intervals.
    """
    lo_eff,hi_eff,kmax,drift,budget = map(_integer, (minimum_effect,maximum_effect,max_faults,intercept_limit,hypothesis_budget))
    if not (1 <= lo_eff <= hi_eff <= 64 and 0 <= kmax <= 2 and 0 <= drift <= 1024 and 0 <= budget <= 2048):
        raise ValueError("outside bounded research profile")
    if not 1 <= len(routes) <= 256 or len(routes) != len(lower) or len(lower) != len(upper):
        raise ValueError("1..256 aligned observed timings required")
    n = len(routes[0])
    if not 1 <= n <= 32 or any(len(row) != n for row in routes):
        raise ValueError("ragged or unsupported path matrix")
    A = tuple(tuple(_integer(x) for x in row) for row in routes)
    if any(v not in (0,1) for row in A for v in row):
        raise ValueError("binary path membership required")
    ys = tuple(zip(map(_integer,lower),map(_integer,upper),strict=True))
    if any(lo>hi for lo,hi in ys):
        raise ValueError("reversed timing interval")
    count = sum(comb(n,k) for k in range(min(kmax,n)+1))
    if count > budget:
        return Enumeration("incomplete",(),0)

    # For common binary masks the model implies identical noiseless delays.
    # Intersect their timing bands exactly before checking any strength values.
    def feasible(cols):
        by_mask={}
        for row,(lo,hi) in zip(A,ys,strict=True):
            mask=tuple(row[j] for j in cols)
            if mask in by_mask:
                a,b=by_mask[mask]
                lo,hi=max(lo,a),min(hi,b)
            if lo>hi:
                return False
            by_mask[mask]=(lo,hi)
        if not cols:
            a,b=by_mask[()]
            return max(0,a)<=min(drift,b)
        # Fix the first source only in a pair. Eliminate the remaining strength
        # and drift analytically, with integer intervals (no numeric tolerance).
        for fixed in (range(lo_eff,hi_eff+1) if len(cols)==2 else (0,)):
            c0,c1=0,drift
            s0,s1=lo_eff,drift+hi_eff
            for mask,(a,b) in by_mask.items():
                off=mask[0]*fixed if len(cols)==2 else 0
                if mask[-1]:
                    s0,s1=max(s0,a-off),min(s1,b-off)
                else:
                    c0,c1=max(c0,a-off),min(c1,b-off)
            if c0<=c1 and s0<=s1 and max(lo_eff,s0-c1)<=min(hi_eff,s1-c0):
                return True
        return False

    possible=tuple(cols for k in range(min(kmax,n)+1) for cols in combinations(range(n),k) if feasible(cols))
    return Enumeration("complete" if possible else "inconsistent",possible,count)
