"""Conservative graph alternatives from bounded, not exact, covariances.

Only externally declared exhaustive observed independent-noise linear DAG
families. Additional regimes require justified common structural coefficients.
Exact rational interval polynomial contradictions and conservative contraction
eliminate incompatible worlds. Joint bounded search retains unexamined worlds;
no numerical or operational causal certificate is issued.
"""

from dataclasses import dataclass
from fractions import Fraction
from itertools import combinations, groupby, permutations
from math import ceil, floor

from scripts.genesis29_residual_cumulants import _array, _dag, _q


@dataclass(frozen=True)
class CovarianceFamily:
    statuses: tuple[str, ...]
    feasible_graphs: tuple[tuple[tuple[int, int], ...], ...]
    complete_support: bool
    supported_signed_sites: tuple[tuple[int, str], ...]
    rejected_graphs: int
    boxes_examined: int
    boxes_retained: int
    disposition: str
    certified: bool = False


def _constant(q):
    return {(): q} if q else {}


def _add(a, b, scale=1):
    out = a.copy()
    for key, v in b.items():
        out[key] = out.get(key, Fraction()) + scale * v
        if not out[key]:
            del out[key]
    return out


def _mul(a, b):
    out = {}
    for ka, va in a.items():
        for kb, vb in b.items():
            key = tuple(sorted(ka + kb))
            out[key] = out.get(key, Fraction()) + va * vb
    return {key: v for key, v in out.items() if v}


def _det(rows):
    n = len(rows)
    out = {}
    for p in permutations(range(n)):
        parity = (-1) ** sum(p[j] > p[k] for j in range(n) for k in range(j + 1, n))
        term = _constant(Fraction(parity))
        for j in range(n):
            term = _mul(term, rows[j][p[j]])
        out = _add(out, term)
    return out


def _range(p, box):
    low = high = Fraction()
    for key, val in p.items():
        a = b = val
        for j, group in groupby(key):
            power = sum(1 for _ in group)
            lo, hi = box[j]
            x, y = lo**power, hi**power
            if power % 2 == 0 and lo <= 0 <= hi:
                c, d = Fraction(), max(x, y)
            else:
                c, d = min(x, y), max(x, y)
            values = (a * c, a * d, b * c, b * d)
            a, b = min(values), max(values)
        low += a
        high += b
    return low, high


def _variable(box, lo, hi):
    if lo == hi:
        return _constant(lo)
    j = len(box)
    box.append((lo, hi))
    return {(j,): Fraction(1)}


def _symmetric_box(center, error, n, box):
    center = _array(center, (n, n))
    error = _array(error, (n, n))
    S = [[None] * n for _ in range(n)]
    for i in range(n):
        for j in range(i, n):
            c, e, d, f = map(_q, (center[i, j], error[i, j], center[j, i], error[j, i]))
            if min(e, f) < 0:
                raise ValueError("nonnegative covariance uncertainty required")
            lo, hi = max(c - e, d - f), min(c + e, d + f)
            if lo > hi:
                return None
            S[i][j] = S[j][i] = _variable(box, lo, hi)
    return S


def _parents_model(S, parents):
    models = []
    for i, ps in enumerate(parents):
        Gram = [[S[u][v] for v in ps] for u in ps]
        D = _det(Gram)
        numerators = []
        for col in range(len(ps)):
            rhs = [
                [S[u][i] if c == col else S[u][v] for c, v in enumerate(ps)] for u in ps
            ]
            numerators.append(_det(rhs))
        models.append((D, tuple(numerators)))
    return models


def _obligations(regimes, graph, parents, shift, margin):
    n = len(shift)
    children = [set() for _ in range(n)]
    for u, v in graph:
        children[u].add(v)
    for _ in range(n):
        children = [c.union(*(children[j] for j in c)) for c in children]
    equalities = []
    positive = []
    models = [_parents_model(S, parents) for S in regimes]
    for S, model in zip(regimes, models, strict=True):
        # Every true population covariance is positive definite.
        for size in range(1, n + 1):
            for subset in combinations(range(n), size):
                positive.append(_det([[S[u][v] for v in subset] for u in subset]))
        # Local directed Markov property: non-descendants other than parents
        # are uncorrelated with child residual under linear independent errors.
        for i, (D, nums) in enumerate(model):
            for j in range(n):
                if j == i or j in children[i] or j in parents[i]:
                    continue
                p = _mul(S[i][j], D)
                for u, N in zip(parents[i], nums, strict=True):
                    p = _add(p, _mul(S[u][j], N), -1)
                equalities.append(p)
    base = models[0]
    for other in models[1:]:
        for (D, nums), (Dother, othernums) in zip(base, other, strict=True):
            # Both denominators positive in any SPD world, so equality of
            # Cramer regression coefficients requires polynomial equality.
            for N, No in zip(nums, othernums, strict=True):
                equalities.append(_add(_mul(N, Dother), _mul(No, D), -1))
    signs = []
    for i, (D, nums) in enumerate(base):
        local = _mul(shift[i], D)
        for u, N in zip(parents[i], nums, strict=True):
            local = _add(local, _mul(shift[u], N), -1)
        m = _mul(_constant(margin), D)
        signs.append((_add(local, m, -1), _add(local, m)))
    return [p for p in equalities if p], positive, signs


def _class(pair, box):
    lower, upper = pair
    lo, hi = _range(lower, box)
    a, b = _range(upper, box)
    if lo > 0:
        return "positive"
    if b < 0:
        return "negative"
    if hi <= 0 and a >= 0:
        return "within_margin"
    return "undetermined"


def _compatible(eq, positive, box):
    for p in positive:
        if _range(p, box)[1] <= 0:
            return False
    for p in eq:
        lo, hi = _range(p, box)
        if lo > 0 or hi < 0:
            return False
    return True


def _linear_parts(eq):
    parts = []
    for p in eq:
        variables = {j for key in p for j in key}
        for j in sorted(variables):
            if any(key.count(j) > 1 for key in p):
                continue
            a, b = {}, {}
            for key, v in p.items():
                if j in key:
                    k = list(key)
                    k.remove(j)
                    a[tuple(k)] = v
                else:
                    b[key] = v
            parts.append((j, a, b))
    return parts


def _contract(eq, positive, parts, source, rounds=3):
    box = list(source)
    if not _compatible(eq, positive, box):
        return None
    # Exact ratio enclosure followed by outward dyadic rounding. The
    # rounding may widen the inferred restriction, never exclude a world.
    denom = 1 << 36
    for _ in range(rounds):
        changed = False
        for j, a, b in parts:
            if box[j][0] == box[j][1]:
                continue
            aa, ab = _range(a, box)
            if aa <= 0 <= ab:
                continue
            ba, bb = _range(b, box)
            vals = (-ba / aa, -ba / ab, -bb / aa, -bb / ab)
            lo = Fraction(floor(min(vals) * denom), denom)
            hi = Fraction(ceil(max(vals) * denom), denom)
            old = box[j]
            new = (max(old[0], lo), min(old[1], hi))
            if new[0] > new[1]:
                return None
            if new != old:
                box[j] = new
                changed = True
        if not _compatible(eq, positive, box):
            return None
        if not changed:
            break
    return tuple(box)


def _split_variable(eq, signs, labels, box):
    weights = [0] * len(box)
    # Prefer variables which affect shared unresolved constraints, then
    # numerator inequalities for unresolved local mean changes.
    for p in eq + [
        p
        for pair, label in zip(signs, labels, strict=True)
        if label == "undetermined"
        for p in pair
    ]:
        for j in {j for key in p for j in key}:
            weights[j] += 1
    choices = [j for j, (lo, hi) in enumerate(box) if lo < hi and weights[j]]
    if not choices:
        return None
    return max(
        choices,
        key=lambda j: (
            (box[j][1] - box[j][0])
            / max(abs(box[j][0]), abs(box[j][1]), Fraction(1))
            * weights[j],
            -j,
        ),
    )


def _search(eq, positive, signs, source, mode, max_leaves):
    if mode == "marginal":
        if not _compatible(eq, positive, source):
            return [], 1
        return [tuple(_class(pair, source) for pair in signs)], 1
    parts = _linear_parts(eq)
    queue = [tuple(source)]
    leaves = 1
    examined = 0
    retained = []
    while queue:
        box = queue.pop(0)
        examined += 1
        box = _contract(eq, positive, parts, box)
        if box is None:
            continue
        labels = tuple(_class(pair, box) for pair in signs)
        j = _split_variable(eq, signs, labels, box) if leaves < max_leaves else None
        if j is None:
            retained.append(labels)
            continue
        lo, hi = box[j]
        mid = (lo + hi) / 2
        left, right = list(box), list(box)
        left[j] = (lo, mid)
        right[j] = (mid, hi)
        queue.extend((tuple(left), tuple(right)))
        leaves += 1
    return retained, examined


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
    max_leaves,
    mode,
):
    if not isinstance(covariances, (tuple, list)) or not 1 <= len(covariances) <= 3:
        raise ValueError("one to three covariance regimes required")
    if not isinstance(errors, (tuple, list)) or len(errors) != len(covariances):
        raise ValueError("covariance budgets required for each regime")
    n = len(covariances[0])
    if not 1 <= n <= 4:
        raise ValueError("bounded covariance family dimension 1–4 required")
    if not isinstance(graphs, (tuple, list)) or not 1 <= len(graphs) <= 64:
        raise ValueError("one to 64 candidate DAGs required")
    if type(max_leaves) is not int or not 1 <= max_leaves <= 128:
        raise ValueError("bounded integer joint search budget required")
    family = [_dag(g, n) for g in graphs]
    if len({g for g, p in family}) != len(family):
        raise ValueError("duplicate DAG")

    def unresolved(reason, kept=None, examined=0):
        return CovarianceFamily(
            ("undetermined",) * n,
            tuple(g for g, p in family) if kept is None else kept,
            False,
            (),
            0 if kept is None else len(family) - len(kept),
            examined,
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
    radius = _q(margin)
    if radius < 0 or any(v < 0 for v in e):
        raise ValueError("nonnegative shift uncertainty and margin required")
    delta = [_variable(box, x - v, x + v) for x, v in zip(d, e, strict=True)]
    labels = []
    kept = []
    examined = 0
    for graph, parents in family:
        eq, positive, signs = _obligations(regimes, graph, parents, delta, radius)
        worlds, cnt = _search(eq, positive, signs, box, mode, max_leaves)
        examined += cnt
        if worlds:
            kept.append(graph)
            labels.extend(worlds)
    if not kept:
        return unresolved("inconsistent_declared_covariance_family", (), examined)
    status = tuple(
        v[0] if len(set(v)) == 1 else "undetermined" for v in zip(*labels, strict=True)
    )
    return CovarianceFamily(
        status,
        tuple(kept),
        all(v != "undetermined" for v in status),
        tuple((j, v) for j, v in enumerate(status) if v in {"positive", "negative"}),
        len(family) - len(kept),
        examined,
        len(labels),
        "conditional_bounded_covariance_family",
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
    """Shared interval contraction and bounded joint partition."""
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
        max_leaves=max_leaves,
        mode="joint",
    )


def marginal(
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
    """Same-info exact polynomial interval comparator, without contraction."""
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
        max_leaves=max_leaves,
        mode="marginal",
    )


def contract_only(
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
    """Strong same-info ablation: contractor without partition."""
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
        max_leaves=1,
        mode="joint",
    )
