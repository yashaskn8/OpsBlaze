"""One-shot, non-authorizing prospective replay of a fixed archival login-review rule.

Predictions contain one byte per source ordinal; no raw identity or features are
written. This is offline research, not a deployment or source of breach labels.
"""
from __future__ import annotations

import argparse
from pathlib import Path

from scripts.qualify_omega_xiv_rba_queue import predict

PIN = "0b565ad3135648b1505d887872cfd6a174d561459db4ba3312b2b561db142638"
BYTES = 90_414_280
ROWS = 1_690_000


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    count = predict(args.archive, args.output, source_hash=PIN, source_size=BYTES)
    if count != ROWS:
        raise ValueError("observed row count differs from pinned input manifest")
    print(f"frozen closed-hour risk review: {count} decision bytes, no identity output")


if __name__ == "__main__":
    main()
