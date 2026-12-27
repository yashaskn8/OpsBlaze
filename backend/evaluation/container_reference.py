"""Job-level multiple-instance normal-neighbour summaries; container boundaries are strict."""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
from sklearn.feature_extraction.text import HashingVectorizer, TfidfTransformer

from backend.evaluation.session_features import job_features


def _terms(seq):
    p, q = "START", "START"
    for t in (*seq, "END"):
        yield "u:" + t
        yield "b:" + q + ":" + t
        yield "t:" + p + ":" + q + ":" + t
        p, q = q, t


class ContainerReference:
    """Fit one reference dictionary on development jobs; exclude a job from its own neighbours."""

    def __init__(self) -> None:
        self.state = None

    def fit(
        self, jobs: dict[str, Sequence[Sequence[str]]], labels: dict[str, int]
    ) -> None:
        if (
            not 3 <= len(jobs) <= 2000
            or jobs.keys() != labels.keys()
            or not all(type(t) is int and t in (0, 1) for t in labels.values())
            or len([v for v in labels.values() if not v]) < 2
        ):
            raise ValueError(
                "need aligned development jobs and at least two normal references"
            )
        normal = []
        owners = []
        all_containers = []
        total = 0
        for k, seqs in jobs.items():
            job_features(seqs)
            total += sum(map(len, seqs))
            if total > 1_000_000 or len(all_containers) + len(seqs) > 8192:
                raise ValueError("development budget exceeded")
            all_containers.extend(seqs)
            if labels[k] == 0:
                normal.extend(seqs)
                owners.extend([k] * len(seqs))
        vec = HashingVectorizer(
            analyzer=_terms, n_features=32768, alternate_sign=False, norm=None
        )
        tfidf = TfidfTransformer(sublinear_tf=True)
        tfidf.fit(vec.transform(all_containers))
        ref = tfidf.transform(vec.transform(normal))
        self.state = vec, tfidf, ref, np.asarray(owners)

    def features(
        self, seqs: Sequence[Sequence[str]], exclude: str | None = None
    ) -> np.ndarray:
        if self.state is None:
            raise ValueError("fit development references")
        basic = job_features(seqs)
        vec, tdf, ref, owners = self.state
        selected = ref if exclude is None else ref[owners != exclude]
        if not selected.shape[0]:
            raise ValueError("empty normal reference set")
        nearest = []
        second = []
        for offset in range(0, len(seqs), 32):
            x = tdf.transform(vec.transform(seqs[offset : offset + 32]))
            sim = (x @ selected.T).toarray()
            nearest.extend(1 - np.max(sim, axis=1))
            k = min(3, selected.shape[0])
            second.extend(1 - np.mean(np.partition(sim, -k, axis=1)[:, -k:], axis=1))
        # Sparse localized departures can be diluted in merged per-job templates.
        # Avoid assuming every container in a fault-injected job is anomalous.
        result = []
        for d in (nearest, second):
            v = np.clip(np.asarray(d), 0, 1)
            result.extend(
                [
                    float(np.max(v)),
                    float(np.mean(np.sort(v)[-3:])),
                    float(np.quantile(v, 0.9)),
                    float(np.mean(v)),
                    float(np.median(v)),
                ]
            )
        return np.asarray(
            [*result, basic["length"], basic["containers"], basic["longest"]]
        )
