"""Weak signals can be lost in a frequent-template summary of a log window.

Fit a supervised character n-gram model on *development* line annotations.
Score every observable line, then pool the strongest evidence. Never accept
label strings, event IDs, timestamps, host IDs or evaluation split as features.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from numbers import Integral

from sklearn.base import clone
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline

from backend.telemetry_intelligence import sanitize_log_line


def observation(level: str, component: str, message: str) -> str:
    for field, limit in ((level, 32), (component, 64), (message, 4096)):
        if not isinstance(field, str) or not field.strip() or len(field) > limit:
            raise ValueError("empty, invalid, or oversized telemetry field")
    return f"{level} {component} {sanitize_log_line(message)}"


class LineEvidenceModel:
    def __init__(self) -> None:
        self.classifier = make_pipeline(
            TfidfVectorizer(
                analyzer="char_wb",
                ngram_range=(3, 5),
                min_df=2,
                sublinear_tf=True,
                max_features=8192,
            ),
            LogisticRegression(
                C=5, class_weight="balanced", max_iter=300, random_state=42
            ),
        )

    def fit(self, lines: list[str], annotations: list[int]) -> None:
        if not 2 <= len(lines) <= 100000 or len(lines) != len(annotations):
            raise ValueError("aligned bounded development set required")
        if any(
            isinstance(y, bool) or not isinstance(y, Integral) or y not in (0, 1)
            for y in annotations
        ) or set(annotations) != {0, 1}:
            raise ValueError("distinct integer binary development annotations required")
        if (
            any(
                not isinstance(line, str) or not line.strip() or len(line) > 4200
                for line in lines
            )
            or sum(map(len, lines)) > 20_000_000
        ):
            raise ValueError("development text exceeds input budget")
        # Never leave a vectorizer refitted but a downstream classifier stale.
        fitted = clone(self.classifier)
        fitted.fit(lines, annotations)
        self.classifier = fitted

    def score_window(self, lines: Iterable[str]) -> float:
        if isinstance(lines, (str, bytes)):
            raise TypeError("expected a sequence of lines, not one string")
        batch = []
        best = 0.0
        count = 0
        for line in lines:
            count += 1
            if count > 65536:
                raise ValueError("window exceeds 65536 lines")
            if (
                not isinstance(line, str)
                or not 0 < len(line) <= 4200
                or not line.strip()
            ):
                raise ValueError("empty, invalid, or oversized observable line")
            batch.append(re.sub(r"\s+", " ", line))
            if len(batch) == 128:
                best = max(
                    best, float(self.classifier.predict_proba(batch)[:, 1].max())
                )
                batch = []
        if batch:
            best = max(best, float(self.classifier.predict_proba(batch)[:, 1].max()))
        if not count:
            raise ValueError("empty telemetry is not a normal observation")
        return best
