"""Offline, supervised log exemplar candidate. No runtime effect authority."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer

from backend.telemetry_intelligence import sanitize_log_line


@dataclass(frozen=True)
class LogObservation:
    level: str
    component: str
    message: str

    def text(self) -> str:
        return f"{self.level[:32]} {self.component[:64]} {sanitize_log_line(self.message[:4096])}"


class ContrastiveExemplars:
    """Compare positive *and normal* normalized development exemplars, not raw severity.

    Annotations only enter fit(). Deduplication keeps frequent benign repeats
    from dominating distance. Mixed-label exact exemplars retain both classes.
    """

    def __init__(self, analyzer: str = "word"):
        if analyzer not in {"word", "char_wb"}:
            raise ValueError("unsupported exemplar representation")
        self.vectorizer = TfidfVectorizer(
            analyzer=analyzer,
            ngram_range=(1, 2) if analyzer == "word" else (3, 5),
            max_features=8192,
            sublinear_tf=True,
            dtype=np.float32,
        )
        self.references = None

    def fit(self, observations: list[LogObservation], annotations: list[int]) -> None:
        if (
            not observations
            or len(annotations) != len(observations)
            or set(annotations) != {0, 1}
        ):
            raise ValueError("both classes and paired annotated observations required")
        examples = sorted(
            set((o.text(), label) for o, label in zip(observations, annotations))
        )
        matrix = self.vectorizer.fit_transform([text for text, _ in examples])
        labels = np.array([label for _, label in examples])
        self.references = tuple(matrix[labels == label].T for label in (0, 1))

    def scores(self, observations: Iterable[LogObservation]) -> np.ndarray:
        if self.references is None:
            raise ValueError("fit on development observations first")
        # Bound dense intermediates by processing no more than 64 unique queries at a time.
        texts = [o.text() for o in observations]
        unique = list(Counter(texts))
        cache = {}
        for start in range(0, len(unique), 64):
            batch = unique[start : start + 64]
            queries = self.vectorizer.transform(batch)
            normal, abnormal = [
                (queries @ refs).max(axis=1).toarray().ravel()
                for refs in self.references
            ]
            cache.update(zip(batch, (abnormal - normal).tolist()))
        return np.array([cache[text] for text in texts])
