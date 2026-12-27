"""Development-supervised, offline log signature evidence. No deployment or effect API."""

from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass

import numpy as np
from sklearn.feature_extraction.text import CountVectorizer
from sklearn.linear_model import LogisticRegression


@dataclass(frozen=True)
class SignatureEvidence:
    """An auditable lexical score and an exact-history score shrunk toward that lexical score."""

    lexical: float
    smoothed_history: float


class SupervisedLogSignatures:
    """Score normalized observations without passing current incident labels to inference."""

    def __init__(self, vector, classifier, ratio, history, metadata):
        self._vector = vector
        self._classifier = classifier
        self._ratio = ratio
        self._history = history
        self.metadata = metadata

    @classmethod
    def fit(cls, development_counts: Iterable[tuple[str, int, int]]):
        counts = Counter()
        for text, label, frequency in development_counts:
            if (
                not isinstance(text, str)
                or not text
                or label not in (0, 1)
                or not isinstance(frequency, int)
                or isinstance(frequency, bool)
                or frequency <= 0
            ):
                raise ValueError(
                    "normalized text, binary annotations and positive integral counts are required"
                )
            counts[text, label] += frequency
        pairs = sorted(counts)
        labels = np.asarray([label for _, label in pairs], dtype=int)
        if set(labels) != {0, 1}:
            raise ValueError("development examples of both classes required")
        frequencies = np.asarray([counts[p] for p in pairs], dtype=float)
        vector = CountVectorizer(binary=True, ngram_range=(1, 2), max_features=8192)
        matrix = vector.fit_transform([text for text, _ in pairs])
        pos = np.asarray(matrix[labels == 1].T @ frequencies[labels == 1]).ravel() + 1
        neg = np.asarray(matrix[labels == 0].T @ frequencies[labels == 0]).ravel() + 1
        ratio = np.log((pos / pos.sum()) / (neg / neg.sum()))
        # Limit the influence of massively repeated development jobs, then balance classes.
        weights = np.log1p(frequencies)
        totals = np.bincount(labels, weights=weights)
        weights *= weights.sum() / (2 * totals[labels])
        classifier = LogisticRegression(C=1, max_iter=400, random_state=19)
        classifier.fit(matrix.multiply(ratio), labels, sample_weight=weights)
        history = {}
        for (text, label), frequency in counts.items():
            history.setdefault(text, [0, 0])[label] = frequency
        metadata = {
            "annotated_development_rows": sum(counts.values()),
            "unique_annotated_pairs": len(pairs),
            "unique_development_signatures": len(history),
            "word_features": matrix.shape[1],
        }
        return cls(vector, classifier, ratio, history, metadata)

    def score(self, texts: Sequence[str]) -> Iterator[SignatureEvidence]:
        """Yield pairwise evidence, bounding the sparse intermediate independently of input length."""
        for start in range(0, len(texts), 512):
            batch = texts[start : start + 512]
            features = self._vector.transform(batch).multiply(self._ratio)
            for text, lexical in zip(
                batch, self._classifier.predict_proba(features)[:, 1], strict=True
            ):
                normal, abnormal = self._history.get(text, (0, 0))
                posterior = (abnormal + 2 * lexical) / (abnormal + normal + 2)
                yield SignatureEvidence(float(lexical), float(posterior))
