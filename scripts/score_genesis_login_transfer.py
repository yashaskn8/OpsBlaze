"""Aggregate-only grading after the ordinal forecast was frozen; no producer reuse."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

from scripts.genesis_login_transfer import BYTES, PIN, ROWS
from scripts.qualify_omega_xiii_rba import boolean, instant

ARMS = ("raw_warm", "capped_warm", "capped_hybrid")


def ratio(top, bottom):
    return float(top / bottom) if bottom else None


def wilson(k: int, n: int):
    if not n:
        return None
    z = 1.959963984540054
    center, half = (
        (k + z * z / 2) / (n + z * z),
        z * ((k * (1 - k / n) + z * z / 4) ** 0.5) / (n + z * z),
    )
    return [max(0.0, center - half), min(1.0, center + half)]


def grade(path: Path, flags_path: Path, decision_sha: str, expected_rows: int = ROWS):
    if path.stat().st_size != BYTES or expected_rows != ROWS:
        raise ValueError("unexpected public source size or rows")
    with path.open("rb") as handle:
        if hashlib.file_digest(handle, "sha256").hexdigest() != PIN:
            raise ValueError("unexpected public source hash")
        handle.seek(0)
        source = pq.ParquetFile(handle)
        if source.metadata.num_rows != ROWS:
            raise ValueError("incomplete source rows")
        if flags_path.stat().st_size != ROWS:
            raise ValueError("incomplete prediction rows")
        raw = flags_path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != decision_sha:
            raise ValueError("unverified ordinal decision bytes")
        flags = np.frombuffer(raw, dtype=np.uint8)
        if np.any(flags > 7):
            raise ValueError("invalid decision bitfield")
        # h => [rows, true, successful, trueSuccessful, review[3], hit[3],
        #       hybrid-only/ incumbent-only hits, hybrid-only/warm-only false].
        hours = {}
        last_time = float("-inf")
        start = 0
        for batch in source.iter_batches(
            batch_size=8192,
            columns=["Login Timestamp", "Login Successful", "Is Account Takeover"],
            use_threads=False,
        ):
            clocks = np.asarray([instant(t) for t in batch.column(0).to_pylist()])
            if (
                not np.isfinite(clocks).all()
                or clocks[0] < last_time
                or np.any(clocks[1:] < clocks[:-1])
            ):
                raise ValueError("ungraded chronology")
            last_time = clocks[-1]
            ok = np.fromiter(
                (boolean(v) for v in batch.column(1).to_pylist()),
                bool,
                count=len(batch),
            )
            truth = np.fromiter(
                (boolean(v) for v in batch.column(2).to_pylist()),
                bool,
                count=len(batch),
            )
            f = flags[start : start + len(batch)]
            if np.any((f != 0) & ~ok):
                raise ValueError("method referred an unsuccessful login")
            start += len(batch)
            h = (clocks // 3600).astype(np.int64)
            boundaries = np.r_[0, np.flatnonzero(h[1:] != h[:-1]) + 1, len(h)]
            for lo, hi in zip(boundaries[:-1], boundaries[1:], strict=True):
                key = int(h[lo])
                o, y, ff = ok[lo:hi], truth[lo:hi], f[lo:hi]
                d = hours.setdefault(key, np.zeros(14, dtype=np.int64))
                d[:4] += [len(y), y.sum(), o.sum(), (y & o).sum()]
                calls = np.vstack([(ff & (1 << arm)) != 0 for arm in range(3)])
                d[4:7] += calls.sum(axis=1)
                d[7:10] += (calls & y).sum(axis=1)
                hitgain, hitloss = calls[2] & ~calls[1], calls[1] & ~calls[2]
                d[10:] += [
                    (hitgain & y).sum(),
                    (hitloss & y).sum(),
                    (hitgain & ~y).sum(),
                    (hitloss & ~y).sum(),
                ]
    if start != ROWS:
        raise ValueError("evaluation count mismatch")
    return summarize(hours)


def summarize(hours):
    if not hours:
        raise ValueError("no graded hour")
    by_day = {}
    expected = np.zeros(3)
    cap = np.zeros(3, dtype=int)
    for key, h in sorted(hours.items()):
        by_day.setdefault(key // 24, np.zeros(14, dtype=np.int64))[:] += h
        if h[2] > 0:
            expected += h[4:7] * h[3] / h[2]
        cap = np.maximum(cap, h[4:7] - h[0] // 1000)
    if any(hours[idx][5:7].any() for idx in [min(hours), max(hours)]):
        raise ValueError("capped queue used incomplete boundary hour")
    days = np.stack(list(by_day.values()))
    n, p, s, ps, *rest = (int(x) for x in days.sum(axis=0))
    refs, hits = rest[:3], rest[3:6]
    shared = {
        "rows": n,
        "positive_rows": p,
        "successful_logins": s,
        "positive_successful_rows": ps,
        "hours": len(hours),
        "days": len(days),
        "positive_days": int(np.count_nonzero(days[:, 1])),
    }
    arms = {}
    for j, arm in enumerate(ARMS):
        tp, reviews = hits[j], refs[j]
        fp, fn = reviews - tp, p - tp
        arms[arm] = {
            "tp": tp,
            "fp": fp,
            "tn": n - p - fp,
            "fn": fn,
            "reviews": reviews,
            "precision": ratio(tp, reviews),
            "precision_wilson95": wilson(tp, reviews),
            "recall": ratio(tp, p),
            "recall_wilson95": wilson(tp, p),
            "reviews_per_1000": ratio(1000 * reviews, n),
            "fp_per_1000_negative": ratio(1000 * fp, n - p),
            "max_hourly_excess_over_common_cap": int(cap[j]),
            "matched_uniform_successful_expected_hits": float(expected[j]),
        }
    # Resample entire time blocks, paired across all methods. Rows within days
    # and users are not IID; this is a day-block sensitivity, not external validity.
    rng = np.random.default_rng(20261228)
    selections = rng.integers(0, len(days), (4000, len(days)))
    draws = days[selections].sum(axis=1)
    valid = draws[:, 1] > 0
    diff = draws[valid, 9] - draws[valid, 8]
    conditional = (
        np.quantile(diff / draws[valid, 1], [0.025, 0.975]).tolist()
        if len(days) >= 2 and valid.any()
        else None
    )
    # A resampled block may contain no positive labels. Silently dropping it
    # would make the apparent interval collapse to +1 on a single positive day.
    # Preserve all draws for a conservative range; report the conditional CI separately.
    ci = None
    if conditional is not None:
        low = np.full(len(draws), -1.0)
        high = np.full(len(draws), 1.0)
        low[valid] = high[valid] = diff / draws[valid, 1]
        ci = [float(np.quantile(low, 0.025)), float(np.quantile(high, 0.975))]
    dominated = (
        ci is not None
        and ci[0] > 0
        and hits[2] > hits[1]
        and refs[2] - hits[2] <= refs[1] - hits[1]
    )
    return {
        "population": shared,
        "arms": arms,
        "paired_hybrid_minus_warm": {
            "new_hits": rest[6],
            "lost_hits": rest[7],
            "extra_false": rest[8],
            "avoided_false": rest[9],
            "delta_recall_day_bootstrap95": ci,
            "conditional_on_positive_draw_delta_recall95": conditional,
            "bootstrap_draws": len(draws),
            "draws_with_positive_eligible": int(valid.sum()),
            "within_shard_joint_superiority_rule_met": bool(dominated),
        },
        "production_accepted": False,
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
        "classification": "same-provider privacy-synthesized retrospective referrals, not confirmed real compromise",
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("archive", type=Path)
    ap.add_argument("predictions", type=Path)
    ap.add_argument("--frozen-sha256", required=True)
    args = ap.parse_args()
    print(
        json.dumps(
            grade(args.archive, args.predictions, args.frozen_sha256),
            indent=2,
            allow_nan=False,
        )
    )
