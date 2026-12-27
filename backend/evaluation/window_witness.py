"""Offline multiple-instance learning for labeled log windows without line annotations."""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression


@dataclass
class WindowWitness:
    """An abnormal window may contain one diagnostic message among benign traffic.

    Unique observations contribute at most once per window. Training votes pick
    witnesses from positive windows, while complete negative windows provide
    explicit counterexamples. Inference needs only normalized observation strings.
    """

    vectorizer: TfidfVectorizer
    model: LogisticRegression
    votes: dict[str, tuple[float, float]]
    lexicon: frozenset[str]

    @classmethod
    def fit(cls, observed_windows: Sequence[Sequence[str]], annotations: Sequence[int]):
        if len(observed_windows) != len(annotations) or set(annotations) != {0, 1}:
            raise ValueError("paired development windows of both classes required")
        bags = [tuple(sorted(set(window))) for window in observed_windows]
        if any(not bag for bag in bags):
            raise ValueError("empty windows are not valid annotated observations")
        texts = sorted({t for bag in bags for t in bag})
        index = {t: i for i, t in enumerate(texts)}
        pos_frequency = Counter()
        neg_frequency = Counter()
        for bag, label in zip(bags, annotations, strict=True):
            (pos_frequency if label else neg_frequency).update(bag)
        # Normalize by class sizes. Smoothing lets novel and rare words share information.
        cases = np.bincount(np.asarray(annotations, dtype=int))
        scores = {
            t: np.log((pos_frequency[t] + 1) / (cases[1] + 2))
            - np.log((neg_frequency[t] + 1) / (cases[0] + 2))
            for t in texts
        }
        vec = TfidfVectorizer(
            analyzer="char_wb",
            ngram_range=(3, 5),
            max_features=8192,
            sublinear_tf=True,
            dtype=np.float64,
        )
        features = vec.fit_transform(texts)
        normal = np.asarray([float(neg_frequency[t]) for t in texts])
        model = LogisticRegression(max_iter=300, random_state=13)
        for _ in range(3):  # precommitted, not selected using later labels
            positive = Counter(
                max(bag, key=lambda t: scores[t])
                for bag, y in zip(bags, annotations, strict=True)
                if y
            )
            votes = np.array([float(positive[t]) for t in texts])
            row = np.r_[np.flatnonzero(normal), np.flatnonzero(votes)]
            target = np.r_[
                np.zeros(np.count_nonzero(normal), dtype=int),
                np.ones(np.count_nonzero(votes), dtype=int),
            ]
            weight = np.log1p(np.r_[normal[normal > 0], votes[votes > 0]])
            mass = np.bincount(target, weights=weight)
            weight *= weight.sum() / (2 * mass[target])
            model.fit(features[row], target, sample_weight=weight)
            lexical = model.predict_proba(features)[:, 1]
            hist = (votes + 2 * lexical) / (normal + votes + 2)
            scores = {t: float((lexical[i] + hist[i]) / 2) for t, i in index.items()}
        return cls(
            vec,
            model,
            {t: (normal[i], votes[i]) for t, i in index.items()},
            frozenset(texts),
        )

    def line_scores(self, texts: Sequence[str]):
        output = {}
        for start in range(0, len(texts), 512):
            batch = texts[start : start + 512]
            lexical = self.model.predict_proba(self.vectorizer.transform(batch))[:, 1]
            for text, score in zip(batch, lexical, strict=True):
                clean, witness = self.votes.get(text, (0, 0))
                historical = (witness + 2 * score) / (clean + witness + 2)
                output[text] = float((score + historical) / 2)
        return output

    def windows(self, observed_windows: Sequence[Sequence[str]]):
        vocabulary = sorted({t for bag in observed_windows for t in bag})
        line = self.line_scores(vocabulary)
        return np.array(
            [max((line[t] for t in bag), default=0.0) for bag in observed_windows]
        )
