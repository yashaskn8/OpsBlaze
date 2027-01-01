"""Finite exact witnesses of conditional coefficient ambiguity.

Unlike an outer interval containing multiple classes, two explicit feasible
symmetric positive-definite Gram worlds with differently classified exact
solutions establish non-identification within the supplied error contract.
A finite search may fail to find such worlds; that is not identification.
No real-world sensor/model calibration or causal certificate is implied.
"""

from dataclasses import dataclass
from fractions import Fraction

import numpy as np

from scripts.genesis21_moment_bounds import _dot, _matrix, _q


@dataclass(frozen=True)
class MomentWorld:
    gram_perturbation: tuple[tuple[str, ...], ...]
    rhs_perturbation: tuple[str, ...]
    coefficients: tuple[str, ...]
    practical_class: str


@dataclass(frozen=True)
class AmbiguityWitness:
    coordinate: int
    lower_world: MomentWorld
    higher_world: MomentWorld


@dataclass(frozen=True)
class WitnessResult:
    ambiguous: tuple[AmbiguityWitness, ...]
    attempted_matrices: int
    admissible_spd_matrices: int
    disposition: str
    certified: bool = False


def _inverse_spd(matrix):
    n = len(matrix)
    # Exact LDL/Schur elimination certifies positive definiteness.
    a = [row.copy() for row in matrix]
    for k in range(n):
        pivot = a[k][k]
        if pivot <= 0:
            return None
        for i in range(k + 1, n):
            for j in range(k + 1, n):
                a[i][j] -= a[i][k] * a[k][j] / pivot
    # Exact rational inverse from independent Gauss-Jordan elimination.
    a = [row + [Fraction(i == j) for j in range(n)] for i, row in enumerate(matrix)]
    for k in range(n):
        pos = next((i for i in range(k, n) if a[i][k]), None)
        if pos is None:
            return None
        a[k], a[pos] = a[pos], a[k]
        p = a[k][k]
        a[k] = [v / p for v in a[k]]
        for i in range(n):
            if i != k and a[i][k]:
                v = a[i][k]
                a[i] = [x - v * y for x, y in zip(a[i], a[k], strict=True)]
    return [row[n:] for row in a]


def _classify(x, margin):
    return "positive" if x > margin else "negative" if x < -margin else "within_margin"


def _sign(x):
    return 1 if x >= 0 else -1


def _world(D, v, beta, j, margin):
    return MomentWorld(
        tuple(tuple(map(str, row)) for row in D),
        tuple(map(str, v)),
        tuple(map(str, beta)),
        _classify(beta[j], margin),
    )


def find_witnesses(gram, rhs, gram_error, rhs_error, *, margin=0.1, constraints=None):
    """Find explicit feasible worlds; never count failure to find as truth."""
    S0, r0, E0, e0 = (
        np.asarray(x, dtype=float) for x in (gram, rhs, gram_error, rhs_error)
    )
    if (
        S0.ndim != 2
        or S0.shape[0] != S0.shape[1]
        or E0.shape != S0.shape
        or r0.shape != (len(S0),)
        or e0.shape != r0.shape
    ):
        raise ValueError("square matrix and matching uncertainty dimensions required")
    n = len(S0)
    if not 1 <= n <= 6:
        return WitnessResult((), 0, 0, "witness_dimension_limit")
    if (
        type(margin) is bool
        or not np.isfinite(margin)
        or margin < 0
        or not all(np.isfinite(x).all() for x in (S0, r0, E0, e0))
        or np.any(E0 < 0)
        or np.any(e0 < 0)
        or not np.array_equal(S0, S0.T)
        or not np.array_equal(E0, E0.T)
    ):
        raise ValueError(
            "finite symmetric moment centers, bounds and valid margin required"
        )
    S, E = _matrix(S0), _matrix(E0)
    r, e = list(map(_q, r0)), list(map(_q, e0))
    cutoff = _q(margin)
    structural = None
    if constraints is not None:
        G, h = (np.asarray(z, dtype=float) for z in constraints)
        if (
            G.ndim != 2
            or G.shape[1] != n
            or G.shape[0] > 32
            or h.shape != (len(G),)
            or not np.isfinite(G).all()
            or not np.isfinite(h).all()
        ):
            raise ValueError("finite bounded declared structural inequalities required")
        structural = (_matrix(G), list(map(_q, h)))
    matrices = []
    seen = set()

    def add(D):
        key = tuple(tuple(row) for row in D)
        if key not in seen:
            seen.add(key)
            matrices.append([list(row) for row in key])

    add([[Fraction()] * n for _ in range(n)])
    for s in (-1, 1):
        add([[s * v for v in row] for row in E])
        add(
            [
                [s * E[i][j] if i == j else Fraction() for j in range(n)]
                for i in range(n)
            ]
        )
        add(
            [
                [s * E[i][j] if i != j else Fraction() for j in range(n)]
                for i in range(n)
            ]
        )
    rng = np.random.default_rng(73128)
    for _ in range(8):
        sym = rng.choice([-1, 1], size=(n, n))
        add(
            [
                [int(sym[min(i, j), max(i, j)]) * E[i][j] for j in range(n)]
                for i in range(n)
            ]
        )

    lower = [None] * n
    upper = [None] * n
    valid = 0
    # A center inverse only proposes favorable matrix directions. Neither its
    # estimates nor any unchecked candidate count toward a witness.
    inv0 = _inverse_spd(S)
    if inv0 is not None:
        center = [_dot(row, r) for row in inv0]
        for j in range(n):
            for side in (-1, 1):
                D = []
                for i in range(n):
                    D.append(
                        [
                            side
                            * _sign(
                                -(
                                    inv0[j][i] * center[k]
                                    + (inv0[j][k] * center[i] if i != k else 0)
                                )
                            )
                            * E[i][k]
                            for k in range(n)
                        ]
                    )
                add(D)

    for D in matrices:
        # Independently ensure every submitted perturbation is admissible.
        if any(
            abs(D[i][j]) > E[i][j] or D[i][j] != D[j][i]
            for i in range(n)
            for j in range(n)
        ):
            continue
        G = [
            [u + v for u, v in zip(row, delta, strict=True)]
            for row, delta in zip(S, D, strict=True)
        ]
        inv = _inverse_spd(G)
        if inv is None:
            continue
        valid += 1
        for j in range(n):
            for side in (-1, 1):
                v = [side * _sign(x) * w for x, w in zip(inv[j], e, strict=True)]
                rhs = [x + y for x, y in zip(r, v, strict=True)]
                beta = [_dot(row, rhs) for row in inv]
                if any(
                    _dot(row, b) != q
                    for row, b, q in zip(G, [beta] * n, rhs, strict=True)
                ):
                    continue
                if any(abs(a) > b for a, b in zip(v, e, strict=True)):
                    continue
                if structural and any(
                    _dot(row, beta) > x for row, x in zip(*structural, strict=True)
                ):
                    continue
                item = (beta[j], _world(D, v, beta, j, cutoff))
                if lower[j] is None or item[0] < lower[j][0]:
                    lower[j] = item
                if upper[j] is None or item[0] > upper[j][0]:
                    upper[j] = item
    ambiguous = []
    for j, (lo, hi) in enumerate(zip(lower, upper, strict=True)):
        if (
            lo is not None
            and hi is not None
            and lo[1].practical_class != hi[1].practical_class
        ):
            ambiguous.append(AmbiguityWitness(j, lo[1], hi[1]))
    return WitnessResult(
        tuple(ambiguous),
        len(matrices),
        valid,
        "conditional_exact_ambiguity_witness_search",
    )
