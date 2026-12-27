"""Independently score frozen per-ordinal review flags against an offline SSO archive."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

METHODS = ("raw_incumbent", "capped_warm", "capped_warm_cold")
SOURCE_SHA = "7248c91f0c42c32e7557f52529a003a475c73bfe86e83cfb83991eedfc21510d"


def file_hash(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def parse_label(v):
    if type(v) is bool:
        return v
    if isinstance(v, str) and v.lower() in {"true", "false"}:
        return v.lower() == "true"
    raise ValueError("missing or ambiguous outcome")


def wilson(k, n):
    if not n:
        return None
    z = 1.959963984540054
    p = k / n
    c = (p + z * z / (2 * n)) / (1 + z * z / n)
    h = z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n) / (1 + z * z / n)
    return [max(0, c - h), min(1, c + h)]


def score(source, flags, expected):
    import pyarrow.parquet as pq

    if file_hash(flags) != expected or file_hash(source) != SOURCE_SHA:
        raise ValueError("source or predictions changed")
    file = pq.ParquetFile(source)
    decisions = flags.read_bytes()
    if len(decisions) != file.metadata.num_rows:
        raise ValueError("ordinal count mismatch before outcomes")
    if any(x > 7 for x in decisions):
        raise ValueError("unknown decision bit")
    confusion = {m: Counter({"tp": 0, "fp": 0, "tn": 0, "fn": 0}) for m in METHODS}
    hours = defaultdict(lambda: [0, 0, 0, 0])
    hour_outcomes = defaultdict(lambda: [0, 0, 0, 0])
    wins = Counter()
    idx = 0
    for block in file.iter_batches(
        columns=["Login Timestamp", "Is Account Takeover"], batch_size=32768
    ):
        for t, label in zip(
            block.column(0).to_pylist(), block.column(1).to_pylist(), strict=True
        ):
            at = datetime.fromisoformat(t) if isinstance(t, str) else t
            if at.tzinfo is None:
                at = at.replace(tzinfo=UTC)
            hour = int(at.timestamp() // 3600)
            h = hours[hour]
            h[0] += 1
            v = parse_label(label)
            if v:
                hour_outcomes[hour][0] += 1
            d = decisions[idx]
            for j, m in enumerate(METHODS):
                take = bool(d & (1 << j))
                h[j + 1] += take
                if v and take:
                    hour_outcomes[hour][j + 1] += 1
                confusion[m][
                    ("tp" if take else "fn") if v else ("fp" if take else "tn")
                ] += 1
            if v:
                wins[d] += 1
            idx += 1
    if idx != len(decisions):
        raise ValueError("ordinal mismatch after outcomes")
    stats = {}
    for j, m in enumerate(METHODS):
        c = confusion[m]
        tp, fp, tn, fn = (c[k] for k in ("tp", "fp", "tn", "fn"))
        violations = [v for v in hours.values() if v[j + 1] > v[0] // 1000]
        stats[m] = dict(
            c,
            precision=tp / (tp + fp) if tp + fp else None,
            recall=tp / (tp + fn) if tp + fn else None,
            descriptive_recall_wilson_95=wilson(tp, tp + fn),
            descriptive_precision_wilson_95=wilson(tp, tp + fp),
            descriptive_fpr_wilson_95=wilson(fp, fp + tn),
            review_count=tp + fp,
            false_per_1000_negatives=1000 * fp / (fp + tn) if fp + tn else None,
            reviews_per_1000_all=1000 * (tp + fp) / idx,
            hours_above_one_per_1000_floor=len(violations),
        )
    boundaries = {min(hours), max(hours)}
    interior = [k for k in hours if k not in boundaries]

    def group_metrics(keys):
        n = sum(hours[k][0] for k in keys)
        positives = sum(hour_outcomes[k][0] for k in keys)
        decisions = {}
        for j, method in enumerate(METHODS):
            taken = sum(hours[k][j + 1] for k in keys)
            tp = sum(hour_outcomes[k][j + 1] for k in keys)
            decisions[method] = {
                "reviews": taken,
                "tp": tp,
                "fp": taken - tp,
                "fn": positives - tp,
                "tn": n - positives - taken + tp,
                "false_per_1000_negatives": 1000 * (taken - tp) / (n - positives)
                if n > positives
                else None,
            }
        return {"n": n, "positive": positives, "decisions": decisions}

    return {
        "boundary_buckets_secondary": {
            str(k): group_metrics([k]) for k in sorted(boundaries)
        },
        "interior_only_secondary": group_metrics(interior),
        "endpoint_note": "First and last observed hour may be incomplete. Ranking is delayed until each observed hour closes (or archive EOF); no real-time or watermark claim.",
        "total": idx,
        "hours": len(hours),
        "stats": stats,
        "paired_positive_bitmask_counts": dict(wins),
        "source_sha256": SOURCE_SHA,
        "prediction_sha256": expected,
        "notes": "Public privacy-synthesized archive, same provider. Hour batching, no real-time or compromise assertion; Wilson interval is descriptive and assumes independent rows.",
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("flags", type=Path)
    p.add_argument("sha256")
    args = p.parse_args()
    print(
        json.dumps(
            score(args.source, args.flags, args.sha256),
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
    )
