"""Bounded covariance graph outer filter via shared structural row coefficients.

Every declared observed independent-noise DAG must satisfy its parent and
non-descendant normal equations in each regime. With checked coefficient
invariance, one beta per row must satisfy all rectangular moment intervals.
Within each sign orthant this yields linear necessary inequalities, allowing
verified dual and Farkas bounds without high-dimensional covariance splitting.
Shared entry correlations are relaxed, not assumed independent; feasibility
is therefore only an outer hypothesis and certified=False.
"""

from fractions import Fraction
from itertools import product

import numpy as np
from scipy.optimize import linprog
from scripts.genesis22_orthant_bounds import _as_float, _infeasibility, _lift
from scripts.genesis29_residual_cumulants import _array, _dag, _q
from scripts.genesis31_covariance_family import (
    CovarianceFamily,
    _class,
    _compatible,
    _obligations,
    _parents_model,
    _range,
    _symmetric_box,
    _variable,
)


def _prior(models, i, box):
    d = len(models[0][i][1])
    out = [(None, None)] * d
    for model in models:
        D, nums = model[i]
        dl, dh = _range(D, box)
        if dl <= 0:
            continue
        for j, N in enumerate(nums):
            a, b = _range(N, box)
            vals = (a / dl, a / dh, b / dl, b / dh)
            lo, hi = min(vals), max(vals)
            x, y = out[j]
            out[j] = (lo if x is None else max(x, lo), hi if y is None else min(y, hi))
    return tuple(out)


def _row_polytope(regimes, box, i, ps, non_desc, sign, prior):
    A, b = [], []
    for S in regimes:
        for k in non_desc:
            intervals = [_range(S[k][u], box) for u in ps]
            rhs = _range(S[k][i], box)
            c = [(lo + hi) / 2 for lo, hi in intervals]
            e = [(hi - lo) / 2 for lo, hi in intervals]
            rc, er = (rhs[0] + rhs[1]) / 2, (rhs[1] - rhs[0]) / 2
            A.extend(
                (
                    [v - r * s for v, r, s in zip(c, e, sign, strict=True)],
                    [-v - r * s for v, r, s in zip(c, e, sign, strict=True)],
                )
            )
            b.extend((rc + er, -rc + er))
    for j, (lo, hi) in enumerate(prior):
        unit = [Fraction(k == j) for k in range(len(ps))]
        if lo is not None:
            A.append([-v for v in unit])
            b.append(-lo)
        if hi is not None:
            A.append(unit)
            b.append(hi)
    return A, b


def _bound(A, b, flt, target, box):
    try:
        objective = np.asarray(target, dtype=float)
    except (OverflowError, ValueError):
        return None
    if not np.isfinite(objective).all():
        return None
    opt = linprog(
        -objective,
        A_ub=flt[0],
        b_ub=flt[1],
        bounds=(None, None),
        method="highs",
    )
    if not opt.success:
        return None
    return _lift(A, b, -opt.ineqlin.marginals, target, box)


def _row_label(regimes, models, box, i, ps, rows, shift_intervals, margin):
    if not ps:
        lo, hi = shift_intervals[i]
        return [_grade(lo, hi, margin)], 0
    prior = _prior(models, i, box)
    if any(lo is not None and hi is not None and lo > hi for lo, hi in prior):
        return [], 0
    labels = []
    count = 0
    for sign in product((-1, 1), repeat=len(ps)):
        part = []
        for s, (lo, hi) in zip(sign, prior, strict=True):
            if s == 1:
                lo = Fraction() if lo is None else max(lo, Fraction())
            else:
                hi = Fraction() if hi is None else min(hi, Fraction())
            part.append((lo, hi))
        if any(lo is not None and hi is not None and lo > hi for lo, hi in part):
            continue
        A, b = _row_polytope(regimes, box, i, ps, rows, sign, part)
        flt = _as_float(A, b)
        count += 1
        if flt is None:
            labels.append("undetermined")
            continue
        test = linprog(
            np.zeros(len(ps)),
            A_ub=flt[0],
            b_ub=flt[1],
            bounds=(None, None),
            method="highs",
        )
        if test.status == 2 and _infeasibility(A, b, flt, part):
            continue
        if not test.success:
            labels.append("undetermined")
            continue
        # Exact extrema outer enclosure. Within each coefficient orthant,
        # endpoints of each shift interval maximize/minimize its product.
        maxprod = [
            shift_intervals[u][1 if s > 0 else 0] for u, s in zip(ps, sign, strict=True)
        ]
        negminprod = [
            -shift_intervals[u][0 if s > 0 else 1]
            for u, s in zip(ps, sign, strict=True)
        ]
        upper = _bound(A, b, flt, maxprod, part)
        neg_lower = _bound(A, b, flt, negminprod, part)
        lo = None if upper is None else shift_intervals[i][0] - upper
        hi = None if neg_lower is None else shift_intervals[i][1] + neg_lower
        labels.append(_grade(lo, hi, margin))
    return labels, count


def _grade(lo, hi, margin):
    if lo is not None and lo > margin:
        return "positive"
    if hi is not None and hi < -margin:
        return "negative"
    if lo is not None and hi is not None and lo >= -margin and hi <= margin:
        return "within_margin"
    return "undetermined"


def _identify(
    covariances,
    errors,
    shift,
    graphs,
    *,
    complete,
    causal_sufficiency,
    stable_mechanism,
    margin,
    shift_error,
    markov,
):
    if not isinstance(covariances, (tuple, list)) or not 1 <= len(covariances) <= 3:
        raise ValueError("one to three covariance regimes required")
    if not isinstance(errors, (tuple, list)) or len(errors) != len(covariances):
        raise ValueError("covariance budgets required per regime")
    n = len(covariances[0])
    if (
        not 1 <= n <= 4
        or not isinstance(graphs, (tuple, list))
        or not 1 <= len(graphs) <= 64
    ):
        raise ValueError("bounded dimension or graph family exceeded")
    family = [_dag(g, n) for g in graphs]
    if len({g for g, p in family}) != len(family):
        raise ValueError("duplicate DAG")

    def unresolved(reason, kept=None, count=0):
        return CovarianceFamily(
            ("undetermined",) * n,
            tuple(g for g, p in family) if kept is None else kept,
            False,
            (),
            0 if kept is None else len(family) - len(kept),
            count,
            0,
            reason,
        )

    if complete is not True or causal_sufficiency is not True:
        return unresolved("unresolved_declared_model")
    if len(covariances) > 1 and stable_mechanism is not True:
        return unresolved("unresolved_stable_mechanism")
    box = []
    regimes = [
        _symmetric_box(S, E, n, box) for S, E in zip(covariances, errors, strict=True)
    ]
    if any(S is None for S in regimes):
        return unresolved("inconsistent_symmetric_covariance_budget")
    d = list(map(_q, _array(shift, (n,))))
    e = (
        [Fraction()] * n
        if shift_error is None
        else list(map(_q, _array(shift_error, (n,))))
    )
    m = _q(margin)
    if m < 0 or any(v < 0 for v in e):
        raise ValueError("nonnegative shift uncertainty and margin required")
    delta_intervals = [(x - v, x + v) for x, v in zip(d, e, strict=True)]
    delta = [_variable(box, *pair) for pair in delta_intervals]
    labels = []
    kept = []
    count = 0
    for graph, parents in family:
        # Preserve the complete matched polynomial marginal necessities.
        eq, positive, signs = _obligations(regimes, graph, parents, delta, m)
        if not _compatible(eq, positive, box):
            continue
        models = [_parents_model(S, parents) for S in regimes]
        children = [set() for _ in range(n)]
        for u, v in graph:
            children[u].add(v)
        for _ in range(n):
            children = [c.union(*(children[j] for j in c)) for c in children]
        row_labels = []
        for i, ps in enumerate(parents):
            rows = (
                tuple(j for j in range(n) if j != i and j not in children[i])
                if markov
                else ps
            )
            possibilities, cnt = _row_label(
                regimes, models, box, i, ps, rows, delta_intervals, m
            )
            count += cnt
            if not possibilities:
                break
            label = possibilities[0] if len(set(possibilities)) == 1 else "undetermined"
            old = _class(signs[i], box)
            # Preserve an independently derived polynomial conclusion if
            # the relaxed LP did not establish one. Conflicting proofs
            # would withhold rather than fabricate a decision.
            if label == "undetermined":
                label = old
            elif old != "undetermined" and old != label:
                label = "undetermined"
            row_labels.append(label)
        if len(row_labels) == n:
            kept.append(graph)
            labels.append(tuple(row_labels))
    if not kept:
        return unresolved("inconsistent_declared_covariance_family", (), count)
    status = tuple(
        v[0] if len(set(v)) == 1 else "undetermined" for v in zip(*labels, strict=True)
    )
    return CovarianceFamily(
        status,
        tuple(kept),
        all(v != "undetermined" for v in status),
        tuple((j, v) for j, v in enumerate(status) if v in {"positive", "negative"}),
        len(family) - len(kept),
        count,
        len(labels),
        "conditional_rectangular_coefficient_outer_family",
    )


def identify(
    covariances,
    errors,
    shift,
    graphs,
    *,
    complete,
    causal_sufficiency,
    stable_mechanism,
    margin=0.1,
    shift_error=None,
    max_leaves=24,
):
    """Joint parent/non-descendant row constraints, no covariance partition.

    max_leaves retained as interface-compatible, unused computational budget.
    Dimension and graph bound cap the orthants at 8 per row.
    """
    return _identify(
        covariances,
        errors,
        shift,
        graphs,
        complete=complete,
        causal_sufficiency=causal_sufficiency,
        stable_mechanism=stable_mechanism,
        margin=margin,
        shift_error=shift_error,
        markov=True,
    )


def regression_only(
    covariances,
    errors,
    shift,
    graphs,
    *,
    complete,
    causal_sufficiency,
    stable_mechanism,
    margin=0.1,
    shift_error=None,
    max_leaves=24,
):
    """Same info/initial polynomial guards; joint parent equations only."""
    return _identify(
        covariances,
        errors,
        shift,
        graphs,
        complete=complete,
        causal_sufficiency=causal_sufficiency,
        stable_mechanism=stable_mechanism,
        margin=margin,
        shift_error=shift_error,
        markov=False,
    )
