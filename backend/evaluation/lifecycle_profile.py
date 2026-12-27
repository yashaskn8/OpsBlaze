"""Typed fixed-budget normal-lifecycle reference model for completed VM sessions."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence

import numpy as np
from scipy.spatial.distance import cdist
from sklearn.feature_extraction import DictVectorizer

from backend.evaluation.lifecycle_timing import Event, _gaps


def signature(events: Sequence[Event]) -> dict[str, float]:
    gaps = _gaps(events)
    n = len(events)
    start, end = events[0][0], events[-1][0]
    elapsed = np.asarray([t - start for t, _ in events])
    # All values are relative to this lifecycle; never absolute dates, source,
    # VM identity, or split membership. No adjacency crosses session boundaries.
    f = {"length": float(np.log1p(n)), "span": float(np.log1p(end - start))}
    idx = np.rint(np.linspace(0, n - 1, 9)).astype(int)
    for i, q in enumerate(idx[1:-1]):
        f[f"elapsed:{i}"] = float(np.log1p(elapsed[q]))
        f[f"progress:{i}"] = float(elapsed[q] / max(0.001, end - start))
    by = defaultdict(list)
    for (a, b), v in gaps:
        by[(a, b)].append(v)
    for (a, b), v in by.items():
        k = a + "\0" + b
        f["mean:" + k] = float(np.mean(v))
        f["peak:" + k] = max(v)
        f["edge:" + k] = float(np.sqrt(len(v) / max(1, n - 1)))
    for label, c in Counter(key for _, key in events).items():
        f["token:" + label] = float(np.sqrt(c / n))
    return f


class LifecycleReferences:
    """Nearest complete normal trajectories and median-of-neighbours distance.

    Signature vocabulary is fit only on normal development observations. New
    transitions remain an explicit unknown-mass term rather than mapping to
    zero evidence. IQR scaling and clipping bound outlier leverage.
    """

    def __init__(self) -> None:
        self.state = None

    def fit(self, sessions: Sequence[Sequence[Event]]) -> None:
        if not 5 <= len(sessions) <= 4096 or sum(map(len, sessions)) > 250000:
            raise ValueError("normal reference budget exceeded")
        signatures = [signature(s) for s in sessions]
        # Long-tail template strings are not a fixed feature dictionary.
        # Bound dense fitting to frequent development keys; retain unknown
        # mass separately at inference instead of dropping an entire corpus.
        support = Counter(k for row in signatures for k in row)
        limit = min(1024, 2_000_000 // len(signatures))
        selected = set(
            sorted(
                (k for k, v in support.items() if v >= 2),
                key=lambda k: (-support[k], k),
            )[:limit]
        )
        selected.update(("length", "span"))
        vec = DictVectorizer(sparse=False)
        x = vec.fit_transform(
            [{k: v for k, v in row.items() if k in selected} for row in signatures]
        )
        q1, q3 = np.quantile(x, [0.25, 0.75], axis=0)
        scale = np.maximum(q3 - q1, 0.12)
        center = np.median(x, axis=0)
        self.state = (vec, np.clip((x - center) / scale, -20, 20), scale, center)

    def scores(self, sessions: Sequence[Sequence[Event]]) -> np.ndarray:
        if self.state is None:
            raise ValueError("fit normal development references first")
        if len(sessions) > 4096 or sum(map(len, sessions)) > 250000:
            raise ValueError("evaluation signature budget exceeded")
        vec, train, scale, center = self.state
        out = []
        for offset in range(0, len(sessions), 16):
            fs = [signature(s) for s in sessions[offset : offset + 16]]
            x = np.clip((vec.transform(fs) - center) / scale, -20, 20)
            distances = cdist(x, train, metric="euclidean") / np.sqrt(x.shape[1])
            for f, row in zip(fs, distances, strict=True):
                near = np.partition(row, 4)[:5]
                unknown = sum(
                    v * v
                    for k, v in f.items()
                    if k.startswith(("token:", "edge:")) and k not in vec.vocabulary_
                )
                out.append(
                    [
                        float(np.min(near)),
                        float(np.median(near)),
                        float(np.median(near) + unknown),
                    ]
                )
        return np.asarray(out, dtype=float).reshape((-1, 3))
