"""Experimental local ranker for RCA evidence; no service IDs, fault labels, trained weights or external APIs in inference.

Fixed regularized pairwise logistic objective. Each known training incident carries the same
total weight regardless of fleet size. Inputs are contemporaneous cross-entity deviations.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterable
from dataclasses import dataclass
from statistics import median

from backend.evaluation.causal_evidence_contract import (
    resolve_metric_entity,
    valid_identifier,
    validate_metric_input,
)
from backend.evaluation.causal_rca_engine import _kpi_family_key

SIGNALS = (
    "early_level",
    "sustained_level",
    "transient",
    "boundary",
    "rate",
    "early_local",
    "sustained_local",
    "corroboration",
    "prevalence",
    "resource",
    "traffic",
    "latency",
    "errors",
    "rank_anchor",
)
N_FEATURES = len(SIGNALS)
MAX_TRAIN_CASES = 2048
EPOCHS = 80
L2 = 0.10


def _cap(z: float) -> float:
    return min(8.0, math.log1p(max(0.0, z)))


def _metric_class(family: str) -> str:
    # Generic observability semantics, never component, benchmark, scenario or fault IDs.
    name = family.lower()
    if any(
        k in name
        for k in ("error", "failed", "failures", "exception", "timeout", "reject")
    ):
        return "errors"
    if any(
        k in name
        for k in (
            "latency",
            "response time",
            "responsetime",
            "elapsed",
            "duration",
            "wait time",
        )
    ):
        return "latency"
    if any(
        k in name
        for k in (
            "memory",
            "heap",
            "cpu",
            "disk",
            "swap",
            "iowait",
            "util",
            "buffer",
            "pool",
        )
    ):
        return "resource"
    if any(
        k in name
        for k in ("traffic", "throughput", "request", "byte", "packet", "qps", "queue")
    ):
        return "traffic"
    return "other"


def _stats(pre: list[float], post: list[float]) -> tuple[tuple[float, ...], int]:
    base = median(pre)
    mad = median(abs(x - base) for x in pre)
    spread = max(1.4826 * mad, 0.05 * abs(base), 1e-6)
    early = median(post[: min(3, len(post))]) - base
    full = median(post) - base
    post_abs = sorted(abs(x - base) for x in post)
    peak = post_abs[int(0.85 * (len(post_abs) - 1))]
    norm_steps = [abs(y - x) for x, y in itertools.pairwise(pre)]
    local = median(pre[-min(3, len(pre)) :])
    boundary = abs(median(post[: min(3, len(post))]) - local)
    rate = abs(
        median(y - x for x, y in itertools.pairwise(post))
        - median(y - x for x, y in itertools.pairwise(pre))
    )
    return (
        _cap(abs(early) / spread),
        _cap(abs(full) / spread),
        _cap(peak / spread),
        _cap(boundary / max(spread, median(norm_steps))),
        _cap(rate / max(median(norm_steps), 0.15 * spread)),
    ), (early > 0) - (early < 0)


def candidate_features(
    candidates: list[str],
    series: dict[str, tuple[list[float], list[float]]],
    incumbent_ranking: list[str],
) -> dict[str, tuple[float, ...]]:
    """Per-incident features with fixed units; training/labels/identity strings are never features."""
    validate_metric_input(candidates, series)
    entities = set(candidates)
    if set(incumbent_ranking) != entities or len(incumbent_ranking) != len(entities):
        raise ValueError("incumbent ranking is not a permutation of candidates")
    # Keep at most one observation per physical entity, sensor family and directional class.
    groups: dict[str, dict[str, dict[int, tuple[float, ...]]]] = {}
    for column, (pre, post) in series.items():
        entity = resolve_metric_entity(column, entities)
        if entity is None or min(len(pre), len(post)) < 5:
            continue
        family = _kpi_family_key(column, entity)
        vals, sign = _stats(pre, post)
        bucket = groups.setdefault(family, {}).setdefault(entity, {})
        old = bucket.get(sign)
        bucket[sign] = (
            vals if old is None else tuple(max(a, b) for a, b in zip(vals, old))
        )
    feats = {s: [0.0] * N_FEATURES for s in candidates}
    strengths = {s: [] for s in candidates}
    for fam, members in groups.items():
        category = _metric_class(fam)
        # Direction-specific population median estimated once per family; zeros represent measured opposite signals.
        common = {
            sign: tuple(
                median(d.get(sign, (0.0,) * 5)[j] for d in members.values())
                if len(members) >= 4
                else 0.0
                for j in (0, 1)
            )
            for sign in (-1, 0, 1)
        }
        for entity, d in members.items():
            f = feats[entity]
            best = 0.0
            for sign, vals in d.items():
                p, q = common[sign]
                loc = max(0.0, vals[0] - p)
                sust = max(0.0, vals[1] - q)
                for i, v in enumerate((*vals, loc, sust)):
                    f[i] = max(f[i], v)
                best = max(best, 0.5 * (loc + sust))
                if category != "other":
                    f[SIGNALS.index(category)] = max(
                        f[SIGNALS.index(category)], 0.5 * (vals[0] + vals[1])
                    )
            strengths[entity].append(best)
    anchor_index = {s: i for i, s in enumerate(incumbent_ranking)}
    for entity, f in feats.items():
        a = sorted(strengths[entity], reverse=True)
        # Different families, not multiplied aliases of an existing series.
        f[7] = sum(a[1:4]) / 3 if a else 0.0
        f[8] = sum(x >= math.log1p(3.5) for x in a) / max(1, len(a))
        f[13] = 1 / (1 + anchor_index[entity]) if a else 0.0
    # Robust bounded features and local rank/scale; unobserved features remain literal zeros.
    for i in range(N_FEATURES - 1):
        max_val = max((f[i] for f in feats.values()), default=0.0)
        if max_val > 0:
            for f in feats.values():
                f[i] /= max_val
    return {k: tuple(v) for k, v in feats.items()}


@dataclass(frozen=True)
class EvidenceRanker:
    weights: tuple[float, ...]

    def __post_init__(self):
        if len(self.weights) != N_FEATURES or not all(
            type(w) in (int, float) and -32 <= w <= 32 and math.isfinite(w)
            for w in self.weights
        ):
            raise ValueError("invalid ranker weights")

    def rank(
        self, features: dict[str, tuple[float, ...]], incumbent: list[str]
    ) -> tuple[list[str], bool, float]:
        if (
            len(incumbent) > 500
            or set(features) != set(incumbent)
            or len(set(incumbent)) != len(incumbent)
        ):
            raise ValueError("ranker cohort not aligned")
        scores = {}
        for name, v in features.items():
            if (
                not valid_identifier(name)
                or len(v) != N_FEATURES
                or not all(type(x) in (int, float) and 0 <= x <= 1 for x in v)
            ):
                raise ValueError("ranker evidence is not bounded")
            scores[name] = sum(x * w for x, w in zip(v, self.weights))
        # Stable sort preserves frozen ordering when evidence cannot distinguish explanations.
        order = sorted(incumbent, key=scores.__getitem__, reverse=True)
        # A missing or measured-but-stable entity can outrank genuinely anomalous
        # candidates under negative learned coefficients. Neither an absent sensor
        # nor the incumbent rank is positive support for the winning explanation.
        # Do not reorder the incumbent or advertise a confidence margin on fallback.
        if not order or not any(features[order[0]][:-1]):
            return list(incumbent), True, 0.0
        margin = scores[order[0]] - (scores[order[1]] if len(order) > 1 else 0.0)
        # This is a bounded rank margin, *not* a calibrated probability of correctness.
        strength = 1 - math.exp(-max(0.0, margin))
        return order, margin < 0.10, strength


def fit_ranker(
    labeled: Iterable[tuple[dict[str, tuple[float, ...]], str]],
) -> EvidenceRanker:
    """A bounded, regularized linear pairwise scorer; training labels are separate from inference."""
    cases = []
    n_pairs = 0
    total = 0
    for feature, truth in labeled:
        total += 1
        if total > MAX_TRAIN_CASES:
            raise ValueError("ranker training budget exceeded")
        if len(feature) > 500:
            raise ValueError("ranker cohort too large")
        for v in feature.values():
            if len(v) != N_FEATURES or not all(
                type(x) in (int, float) and 0 <= x <= 1 for x in v
            ):
                raise ValueError("invalid training feature")
        if truth not in feature:
            continue
        n_pairs += len(feature) - 1
        if n_pairs > 50000:
            raise ValueError("ranker training pair budget exceeded")
        diffs = [
            tuple(a - b for a, b in zip(feature[truth], v))
            for k, v in sorted(feature.items())
            if k != truth
        ]
        if diffs:
            cases.append(diffs)
    if not cases:
        raise ValueError("no eligible training comparisons")
    weights = [0.0] * N_FEATURES
    weights[-1] = 1.0
    prior = weights.copy()
    for epoch in range(EPOCHS):
        grad = [0.0] * N_FEATURES
        for diffs in cases:
            w = 1 / (len(cases) * len(diffs))
            for diff in diffs:
                z = max(-40.0, min(40.0, sum(a * b for a, b in zip(weights, diff))))
                mult = w / (1 + math.exp(z))
                for j, x in enumerate(diff):
                    grad[j] += mult * x
        step = 1.0 / math.sqrt(1 + epoch * 0.05)
        weights = [
            a + step * (g - L2 * (a - p)) for a, g, p in zip(weights, grad, prior)
        ]
    return EvidenceRanker(tuple(weights))
