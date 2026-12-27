"""Bounded per-job sequence evidence, preserving per-container boundaries."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence


def job_features(containers: Sequence[Sequence[str]]) -> dict[str, float]:
    if (
        not isinstance(containers, Sequence)
        or isinstance(containers, (str, bytes))
        or not containers
        or len(containers) > 2048
    ):
        raise ValueError("job requires 1..2048 container traces")
    counts: Counter[str] = Counter()
    observed = 0
    longest = 0
    for seq in containers:
        if (
            not isinstance(seq, Sequence)
            or isinstance(seq, (str, bytes))
            or not seq
            or len(seq) > 131072
            or observed + len(seq) > 250000
        ):
            raise ValueError("empty or oversized trace")
        prev = "START"
        for token in seq:
            if (
                not isinstance(token, str)
                or not token.isascii()
                or not token.isdigit()
                or len(token) > 6
            ):
                raise ValueError("expected a bounded publisher event ID")
            counts[f"token:{token}"] += 1
            counts[f"edge:{prev}:{token}"] += 1
            prev = token
        counts[f"edge:{prev}:END"] += 1
        observed += len(seq)
        longest = max(longest, len(seq))
    # Relative count features model event mixture; absolute size is explicit
    # instead of creating artificial transitions between containers.
    features = {key: math.sqrt(value / observed) for key, value in counts.items()}
    features.update(
        containers=math.log1p(len(containers)),
        length=math.log1p(observed),
        longest=math.log1p(longest),
    )
    return features
