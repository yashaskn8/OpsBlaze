"""Predict on a pinned archive, explicitly excluding all outcome label fields.

Source: Wiefling et al., Pump Up Password Security! (ACM TOPS), synthesized
archive CC BY 4.0. Converted mirror ersindemirel94/rba-dataset, revision
1a695b2438c77898b31010b3d42808d9a5bd5098/default/partial-train/0005.parquet.
Research only, no identity output, no production promotion or effects.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import os
import tempfile
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

from backend.evaluation.causal_login_risk import LoginObservation, LoginRiskReplay
from backend.evaluation.login_context_prior import LoginContextPrior
from backend.evaluation.login_review_queue import ClosedHourReview
from scripts.qualify_omega_xiii_rba import boolean, instant, optional

SOURCE_HASH = "7248c91f0c42c32e7557f52529a003a475c73bfe86e83cfb83991eedfc21510d"
FEATURES = (
    "User ID",
    "Login Timestamp",
    "Country",
    "ASN",
    "Browser Name and Version",
    "Device Type",
    "Login Successful",
)
# Prior study committed, validation-only threshold for the corroborated rank.
INCUMBENT = 4.0010809898376465


def predict(path: Path, output: Path, *, include_partial_archive_edges: bool = False,
            source_size: int = 89_429_220, source_hash: str = SOURCE_HASH):
    """Run the same frozen unlabelled projection against a caller-pinned archive."""
    if path.stat().st_size != source_size:
        raise ValueError("unexpected source size")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != source_hash:
            raise ValueError("unexpected archive digest")
        stream.seek(0)
        source = pq.ParquetFile(stream)
        if not 1 <= source.metadata.num_rows <= 2_500_000:
            raise ValueError("source outside preregistered bounds")
        model, prior, queue = LoginRiskReplay(), LoginContextPrior(), ClosedHourReview()
        pending = []
        hour_rows = []
        prev_t = -1.0
        prev_m = -1
        prev_h = -1
        count = 0
        first_hour = True

        def close_minute():
            cold = prior.observe_minute(prev_m, (r for _, r in pending))
            warm = []
            for t, group in itertools.groupby(pending, key=lambda z: z[0]):
                warm.extend(model.observe_batch(t, (r for _, r in group)))
            if len(hour_rows) + len(pending) > 100_000:
                raise ValueError("oversized closed hour")
            for h, c in zip(warm, cold, strict=True):
                hour_rows.append(
                    (h[1] if h is not None else -1, c if c is not None else -1)
                )
            pending.clear()

        def close_hour(out, *, end_of_archive=False):
            nonlocal first_hour
            full = np.asarray(hour_rows, dtype=np.float32)
            w, c = full[:, 0], full[:, 1]
            b, a = queue.decide(
                prev_h,
                w,
                c,
                complete=not first_hour and not end_of_archive,
                include_partial_archive_edges=include_partial_archive_edges,
            )
            first_hour = False
            flags = (
                (w >= INCUMBENT).astype(np.uint8)
                | (b.astype(np.uint8) << 1)
                | (a.astype(np.uint8) << 2)
            )
            out.write(flags.tobytes())
            hour_rows.clear()

        # Only reveal a fully completed prediction file; refuses overwriting it.
        fd, tmp = tempfile.mkstemp(prefix=".w4-partial-", dir=output.parent)
        try:
            with os.fdopen(fd, "wb") as out:
                for chunk in source.iter_batches(
                    batch_size=4096, columns=list(FEATURES), use_threads=False
                ):
                    if tuple(chunk.schema.names) != FEATURES:
                        raise ValueError("unexpected feature projection")
                    for user, stamp, co, asn, br, dev, ok in zip(
                        *(a.to_pylist() for a in chunk.columns), strict=True
                    ):
                        t = instant(stamp)
                        if t < prev_t or type(user) not in (str, int):
                            raise ValueError("invalid source chronology or identity")
                        m, h = int(t // 60), int(t // 3600)
                        if pending and prev_m != m:
                            close_minute()
                        if hour_rows and prev_h != h:
                            close_hour(out)
                        if len(pending) >= 20_000:
                            raise ValueError("oversized source minute")
                        pending.append(
                            (
                                t,
                                LoginObservation(
                                    str(user),
                                    optional(co),
                                    optional(asn),
                                    optional(br),
                                    optional(dev),
                                    boolean(ok),
                                ),
                            )
                        )
                        prev_t, prev_m, prev_h = t, m, h
                        count += 1
                if not pending or count != source.metadata.num_rows:
                    raise ValueError("incomplete source")
                close_minute()
                close_hour(out, end_of_archive=True)
                if out.tell() != count:
                    raise ValueError("prediction count differs from source")
            os.link(tmp, output)
        finally:
            os.unlink(tmp)
    return count


if __name__ == "__main__":
    p = argparse.ArgumentParser(__doc__)
    p.add_argument("--archive", required=True, type=Path)
    p.add_argument("--predictions", required=True, type=Path)
    p.add_argument(
        "--include-partial-archive-edges",
        action="store_true",
        help="reproduce the original archive-fragment comparator; "
        "otherwise uncertain first/last hourly queues abstain",
    )
    args = p.parse_args()
    print(
        "bounded queue edge policy:",
        "include archive fragments"
        if args.include_partial_archive_edges
        else "abstain",
        "ordinal prediction bytes:",
        predict(
            args.archive,
            args.predictions,
            include_partial_archive_edges=args.include_partial_archive_edges,
        ),
        flush=True,
    )
