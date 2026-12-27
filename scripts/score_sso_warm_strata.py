"""Independent paired attribution for a frozen, strictly label-free eligibility mask."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from scripts.score_archived_sso_queue import (
    METHODS,
    SOURCE_SHA,
    file_hash,
    parse_label,
    wilson,
)


def score(source, flags, auxiliary):
    import pyarrow.parquet as pq

    pinned = {
        source: SOURCE_SHA,
        flags: "72ed5d4a9f5249c849a004dce9de82849ca7d79c708e028c7bc73ecd86bb54f8",
        auxiliary: "244195ce4130cc93408fe26fd50ae602183c1b1a68ade4cd0a2ff4a85ce1cf87",
    }
    for path, digest in pinned.items():
        if file_hash(path) != digest:
            raise ValueError("archive, decisions or stratum mask changed")
    outcomes = pq.ParquetFile(source)
    predicted, warm = flags.read_bytes(), auxiliary.read_bytes()
    if not (len(predicted) == len(warm) == outcomes.metadata.num_rows == 1_650_000):
        raise ValueError("unpaired rows")
    if max(warm) > 1 or max(predicted) > 7:
        raise ValueError("unrecognized mask bits")
    counts = Counter()
    i = 0
    for batch in outcomes.iter_batches(
        columns=["Is Account Takeover"], batch_size=32768
    ):
        for raw in batch.column(0).to_pylist():
            counts[(warm[i], parse_label(raw), predicted[i])] += 1
            i += 1
    if i != len(warm):
        raise ValueError("incomplete source")
    strata = {}
    for eligible in (0, 1):
        subset = {k[1:]: v for k, v in counts.items() if k[0] == eligible}
        n = sum(subset.values())
        pos = sum(v for (y, _), v in subset.items() if y)
        methods = {}
        for j, name in enumerate(METHODS):
            tp = sum(v for (y, d), v in subset.items() if y and d & 1 << j)
            fp = sum(v for (y, d), v in subset.items() if not y and d & 1 << j)
            methods[name] = {
                "tp": tp,
                "fp": fp,
                "fn": pos - tp,
                "tn": n - pos - fp,
                "recall": tp / pos if pos else None,
                "recall_wilson_95": wilson(tp, pos),
                "precision": tp / (tp + fp) if tp + fp else None,
                "false_per_1000_negatives": 1000 * fp / (n - pos) if n > pos else None,
            }
        strata[str(eligible)] = {"rows": n, "positives": pos, "methods": methods}
    return {
        "public_source_sha256": pinned[source],
        "decision_sha256": pinned[flags],
        "auxiliary_sha256": pinned[auxiliary],
        "strata": strata,
        "scope": "Same privacy-synthesized provider. Auxiliary 1 = successful event with >=2 previously retained successful observations; 0 includes unsuccessful, sparse and evicted histories, not necessarily a new person. No production inference or threshold selection.",
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "flags", "auxiliary"):
        p.add_argument(name, type=Path)
    args = p.parse_args()
    print(
        json.dumps(
            score(args.source, args.flags, args.auxiliary),
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
    )
