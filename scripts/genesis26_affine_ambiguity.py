"""Constructive exact coefficient ambiguity within the affine calibration domain."""

from dataclasses import dataclass
from fractions import Fraction
from itertools import combinations

from scripts.genesis21_moment_bounds import _dot, _q
from scripts.genesis24_ambiguity_witness import _inverse_spd
from scripts.genesis26_affine_moment_bounds import _parse, _vertices


@dataclass(frozen=True)
class AffineWorld:
    nuisance: tuple[str, ...]
    gram: tuple[tuple[str, ...], ...]
    rhs: tuple[str, ...]
    coefficients: tuple[str, ...]
    practical_class: str


@dataclass(frozen=True)
class AffineAmbiguity:
    coordinate: int
    lower_world: AffineWorld
    higher_world: AffineWorld


@dataclass(frozen=True)
class AmbiguityResult:
    ambiguous: tuple[AffineAmbiguity, ...]
    checked_worlds: int
    total_candidates: int
    disposition: str
    certified: bool = False


def _class(x, margin):
    return "positive" if x > margin else "negative" if x < -margin else "within_margin"


def find_witnesses(S, r, D, V, bounds, A=None, lower=None, upper=None, *, margin=0.1):
    """Construct actual admissible SPD worlds; failure to find does not prove uniqueness."""
    if type(margin) is bool or not 0 <= margin < float("inf"):
        raise ValueError("finite nonnegative practical margin required")
    S, r, D, V, bounds, extra, h = _parse(S, r, D, V, bounds, A, lower, upper)
    verts = _vertices(bounds, extra, h)
    if not verts:
        return AmbiguityResult((), 0, 0, "inconsistent_calibration_constraints")
    n = len(S)
    m = len(D)
    threshold = _q(margin)
    centroid = tuple(
        sum((t[j] for t in verts), start=Fraction()) / len(verts) for j in range(m)
    )
    points = set(verts)
    points.add(centroid)
    # Convex combinations remain admissible. Bounded deterministic interior
    # exploration is not an optimizer or sharp identified-set computation.
    for t in verts:
        points.add(tuple((a + b) / 2 for a, b in zip(t, centroid, strict=True)))
    for u, v in combinations(verts[: min(8, len(verts))], 2):
        points.add(tuple((a + b) / 2 for a, b in zip(u, v, strict=True)))
    lows = [None] * n
    highs = [None] * n
    checked = 0
    for t in sorted(points):
        if any(not lo <= x <= hi for (lo, hi), x in zip(bounds, t, strict=True)) or any(
            _dot(row, t) > value for row, value in zip(extra, h, strict=True)
        ):
            continue
        G = [
            [S[i][j] + _dot([x[i][j] for x in D], t) for j in range(n)]
            for i in range(n)
        ]
        rhs = [r[i] + _dot([v[i] for v in V], t) for i in range(n)]
        inv = _inverse_spd(G)
        if inv is None:
            continue
        beta = [_dot(row, rhs) for row in inv]
        if any(_dot(row, beta) != v for row, v in zip(G, rhs, strict=True)):
            continue
        checked += 1
        for j, x in enumerate(beta):

            def world(t=t, G=G, rhs=rhs, beta=beta, x=x):
                return AffineWorld(
                    tuple(map(str, t)),
                    tuple(tuple(map(str, row)) for row in G),
                    tuple(map(str, rhs)),
                    tuple(map(str, beta)),
                    _class(x, threshold),
                )

            if lows[j] is None or x < lows[j][0]:
                lows[j] = (x, world())
            if highs[j] is None or x > highs[j][0]:
                highs[j] = (x, world())
    ambiguous = []
    for j, (lo, hi) in enumerate(zip(lows, highs, strict=True)):
        if (
            lo is not None
            and hi is not None
            and lo[1].practical_class != hi[1].practical_class
        ):
            ambiguous.append(AffineAmbiguity(j, lo[1], hi[1]))
    return AmbiguityResult(
        tuple(ambiguous),
        checked,
        len(points),
        "conditional_exact_affine_ambiguity_search",
    )
