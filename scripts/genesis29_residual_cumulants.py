"""Conditional fourth-order residual moment identification of DAG alternatives.

Input is exact independently justified population covariance, bounded fourth
cumulants and bounded mean change, not noisy empirical covariance treated as
exact. The externally supplied DAG family is exhaustive only within the
declared observed linear acyclic causal-sufficiency/independent-noise model.
Covariance-equivalent graphs can have different higher-order residual
cumulants. Verified contradictions eliminate only model-incompatible DAGs;
signed local shift support is the intersection across surviving alternatives.
No unsupported production/causal certification.
"""

from dataclasses import dataclass
from fractions import Fraction
from itertools import combinations_with_replacement, product

import numpy as np
from scipy.optimize import linprog
from scripts.genesis21_moment_bounds import _dot
from scripts.genesis22_orthant_bounds import _as_float, _infeasibility
from scripts.genesis24_ambiguity_witness import _inverse_spd


def _q(value):
    if isinstance(value, (bool, np.bool_)):
        raise TypeError("boolean is not an exact moment")
    if isinstance(value, (int, np.integer)):
        z = Fraction(int(value))
    elif isinstance(value, (str, Fraction)):
        z = Fraction(value)
    else:
        z = Fraction.from_float(float(value))
    if z.numerator.bit_length() > 1024 or z.denominator.bit_length() > 1024:
        raise ValueError("exact population moment exceeds bounded rational size")
    return z


@dataclass(frozen=True)
class CumulantIdentification:
    statuses: tuple[str, ...]
    feasible_graphs: tuple[tuple[tuple[int, int], ...], ...]
    covariance_feasible: int
    rejected_covariance: int
    rejected_marginal_fourth: int
    rejected_joint_fourth: int
    supported_signed_sites: tuple[tuple[int, str], ...]
    complete_support: bool
    disposition: str
    certified: bool = False


def _array(values, shape):
    a = np.asarray(values, dtype=object)
    if a.shape != shape:
        raise ValueError("incompatible exact moment shape")
    return a


def _dag(edges, n):
    clean = []
    incoming = [set() for _ in range(n)]
    children = [set() for _ in range(n)]
    for raw in edges:
        if len(raw) != 2:
            raise ValueError("expected source and destination")
        u, v = raw
        if (
            isinstance(u, (bool, np.bool_))
            or isinstance(v, (bool, np.bool_))
            or not isinstance(u, (int, np.integer))
            or not isinstance(v, (int, np.integer))
            or not 0 <= u < n
            or not 0 <= v < n
            or u == v
            or (int(u), int(v)) in clean
        ):
            raise ValueError("invalid or duplicate DAG edge")
        u, v = int(u), int(v)
        clean.append((u, v))
        incoming[v].add(u)
        children[u].add(v)
    parents = tuple(tuple(sorted(s)) for s in incoming)
    queue = [j for j, v in enumerate(incoming) if not v]
    visited = 0
    while queue:
        j = queue.pop()
        visited += 1
        for child in children[j]:
            incoming[child].remove(j)
            if not incoming[child]:
                queue.append(child)
    if visited != n:
        raise ValueError("cyclic candidate is outside declared DAG model")
    return tuple(sorted(clean)), parents


def _linear(matrix, rhs):
    n = len(rhs)
    a = [row.copy() + [v] for row, v in zip(matrix, rhs, strict=True)]
    for j in range(n):
        pivot = next((i for i in range(j, n) if a[i][j]), None)
        if pivot is None:
            return None
        a[j], a[pivot] = a[pivot], a[j]
        p = a[j][j]
        a[j] = [v / p for v in a[j]]
        for i in range(n):
            if i != j and a[i][j]:
                scale = a[i][j]
                a[i] = [x - scale * y for x, y in zip(a[i], a[j], strict=True)]
    return [row[-1] for row in a]


def _residual_model(S, parents):
    n = len(S)
    W = [[Fraction(i == j) for j in range(n)] for i in range(n)]
    for i, ps in enumerate(parents):
        if not ps:
            continue
        coeff = _linear([[S[u][v] for v in ps] for u in ps], [S[u][i] for u in ps])
        if coeff is None:
            return None
        for u, w in zip(ps, coeff, strict=True):
            W[i][u] = -w
    residual = [[_dot(a, col) for col in zip(*S, strict=True)] for a in W]
    covariance = [[_dot(row, col) for col in W] for row in residual]
    if any(
        covariance[i][i] <= 0 or any(covariance[i][j] != 0 for j in range(n) if j != i)
        for i in range(n)
    ):
        return None
    return W, [covariance[i][i] for i in range(n)]


def _tensor_box(K, E, n):
    centers = _array(K, (n,) * 4)
    errors = _array(E, (n,) * 4)
    keys = list(combinations_with_replacement(range(n), 4))
    which = {k: i for i, k in enumerate(keys)}
    box = [None] * len(keys)
    # Tensor symmetry is itself a known identity. Intersect all replicated
    # estimates for each permutation without assuming independent errors.
    for coord in product(range(n), repeat=4):
        c = _q(centers[coord])
        e = _q(errors[coord])
        if e < 0:
            raise ValueError("nonnegative tensor error budgets required")
        k = which[tuple(sorted(coord))]
        low, high = c - e, c + e
        if box[k] is not None:
            low = max(low, box[k][0])
            high = min(high, box[k][1])
        if low > high:
            return None
        box[k] = (low, high)
    return keys, which, tuple(box)


def _contract(W, which, residual):
    row = [Fraction()] * len(which)
    factors = [[(i, x) for i, x in enumerate(W[j]) if x] for j in residual]
    for combo in product(*factors):
        idx = tuple(sorted(i for i, v in combo))
        val = Fraction(1)
        for _, v in combo:
            val *= v
        row[which[idx]] += val
    return row


def _range(row, box):
    low = high = Fraction()
    for v, (a, b) in zip(row, box, strict=True):
        if v >= 0:
            low += v * a
            high += v * b
        else:
            low += v * b
            high += v * a
    return low, high


def _fourth_constraints(W, var, tensor, *, joint):
    keys, which, box = tensor
    A = []
    b = []
    for coord in keys:
        row = _contract(W, which, coord)
        lo, hi = _range(row, box)
        if len(set(coord)) == 1:
            # Ordinary fourth moment nonnegativity/Jensen:
            # kappa4(eps) >= -2 variance(eps)^2.
            lower = -2 * var[coord[0]] ** 2
            if hi < lower:
                return "marginal"
            A.append([-x for x in row])
            b.append(-lower)
        else:
            # Independent disturbances force mixed residual cumulants zero.
            if lo > 0 or hi < 0:
                return "marginal"
            A.extend([row, [-x for x in row]])
            b.extend([Fraction(), Fraction()])
    if not joint:
        return "retained"
    for j, (lo, hi) in enumerate(box):
        unit = [Fraction(i == j) for i in range(len(box))]
        A.extend([unit, [-v for v in unit]])
        b.extend([hi, -lo])
    flt = _as_float(A, b)
    if flt is None:
        return "retained"
    a, v = flt
    out = linprog(
        np.zeros(len(box)), A_ub=a, b_ub=v, bounds=(None, None), method="highs"
    )
    if out.status == 2 and _infeasibility(A, b, flt, box):
        return "joint"
    # A numerical failure or unverified infeasibility never rejects a DAG.
    return "retained"


def _class(lo, hi, margin):
    if lo > margin:
        return "positive"
    if hi < -margin:
        return "negative"
    if lo >= -margin and hi <= margin:
        return "within_margin"
    return "undetermined"


def _identify(
    cov, K, E, shift, graphs, *, complete, causal_sufficiency, margin, shift_error, mode
):
    cov = np.asarray(cov, dtype=object)
    if cov.ndim != 2 or cov.shape[0] != cov.shape[1] or not 1 <= len(cov) <= 5:
        raise ValueError("bounded exact population covariance required")
    n = len(cov)
    Q = [list(map(_q, row)) for row in cov]
    d = list(map(_q, _array(shift, (n,))))
    error = (
        [Fraction()] * n
        if shift_error is None
        else list(map(_q, _array(shift_error, (n,))))
    )
    radius = _q(margin)
    if radius < 0 or any(v < 0 for v in error):
        raise ValueError("nonnegative mean error and practical margin required")
    if not isinstance(graphs, (tuple, list)) or not 1 <= len(graphs) <= 64:
        raise ValueError("one to 64 candidate DAGs required")
    family = [_dag(g, n) for g in graphs]
    if len({g for g, p in family}) != len(family):
        raise ValueError("candidate DAG family contains duplicates")

    def unresolved(
        reason, feasible=tuple(g for g, p in family), nc=0, rc=0, rm=0, rj=0
    ):
        return CumulantIdentification(
            ("undetermined",) * n, tuple(feasible), nc, rc, rm, rj, (), False, reason
        )

    # Without a legitimately exhaustive observed independent-error model,
    # latent or omitted alternatives cannot be eliminated by this test.
    if complete is not True or causal_sufficiency is not True:
        return unresolved("unresolved_declared_model")
    if (
        any(Q[i][j] != Q[j][i] for i in range(n) for j in range(n))
        or _inverse_spd(Q) is None
    ):
        return unresolved("invalid_exact_covariance")
    tensor = None
    if mode != "covariance":
        tensor = _tensor_box(K, E, n)
        if tensor is None:
            return unresolved("inconsistent_symmetric_tensor_budget")
    retained = []
    all_labels = []
    nc = rc = rm = rj = 0
    shift_box = tuple((v - e, v + e) for v, e in zip(d, error, strict=True))
    for graph, parents in family:
        model = _residual_model(Q, parents)
        if model is None:
            rc += 1
            continue
        nc += 1
        W, var = model
        if tensor is not None:
            violation = _fourth_constraints(W, var, tensor, joint=mode == "joint")
            if violation == "marginal":
                rm += 1
                continue
            if violation == "joint":
                rj += 1
                continue
        retained.append(graph)
        all_labels.append([_class(*_range(row, shift_box), radius) for row in W])
    if not retained:
        return unresolved("inconsistent_declared_moment_model", (), nc, rc, rm, rj)
    status = tuple(
        labels[0] if len(set(labels)) == 1 else "undetermined"
        for labels in zip(*all_labels, strict=True)
    )
    support = tuple(
        (j, v) for j, v in enumerate(status) if v in {"positive", "negative"}
    )
    return CumulantIdentification(
        status,
        tuple(retained),
        nc,
        rc,
        rm,
        rj,
        support,
        all(v != "undetermined" for v in status),
        "conditional_independent_noise_moment_family",
    )


def covariance_only(
    cov,
    K,
    E,
    shift,
    graphs,
    *,
    complete,
    causal_sufficiency,
    margin=0.1,
    shift_error=None,
):
    """Second moments only; all other family/shift assumptions identical."""
    return _identify(
        cov,
        K,
        E,
        shift,
        graphs,
        complete=complete,
        causal_sufficiency=causal_sufficiency,
        margin=margin,
        shift_error=shift_error,
        mode="covariance",
    )


def marginal(
    cov,
    K,
    E,
    shift,
    graphs,
    *,
    complete,
    causal_sufficiency,
    margin=0.1,
    shift_error=None,
):
    """Same fourth-moment information, per-residual constraint checks."""
    return _identify(
        cov,
        K,
        E,
        shift,
        graphs,
        complete=complete,
        causal_sufficiency=causal_sufficiency,
        margin=margin,
        shift_error=shift_error,
        mode="marginal",
    )


def identify(
    cov,
    K,
    E,
    shift,
    graphs,
    *,
    complete,
    causal_sufficiency,
    margin=0.1,
    shift_error=None,
):
    """Exact conditional joint fourth-moment contradiction with certified=False."""
    return _identify(
        cov,
        K,
        E,
        shift,
        graphs,
        complete=complete,
        causal_sufficiency=causal_sufficiency,
        margin=margin,
        shift_error=shift_error,
        mode="joint",
    )
