"""Memory-bounded HTTP Range Backblaze Q2 2025 & Q3 2025 selective ingestor (outside OneDrive).

Streams ONLY:
- `2025-05-01..2025-05-14` from `data_Q2_2025.zip` (prospective calibration & threshold freeze)
- `2025-08-18..2025-08-31` from `data_Q3_2025.zip` (untouched final prospective holdout)
Preserves existing `q1_2025_smart.parquet` untouched! Zero CSVs persisted, zero OneDrive storage.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

from scripts.genesis17_backblaze_ingest import (
    _list_zip_members,
    _stream_member_to_table,
)

CACHE_DIR = (
    Path(os.environ.get("LOCALAPPDATA", ".venv/cache")) / "OpsBlazeCache" / "backblaze"
)
SLICES = (
    (
        "q2_2025_cal",
        "https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data/data_Q2_2025.zip",
        tuple(f"2025-05-{d:02d}" for d in range(1, 15)),
    ),
    (
        "q3_2025_final",
        "https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data/data_Q3_2025.zip",
        tuple(f"2025-08-{d:02d}" for d in range(18, 32)),
    ),
)


def ingest_slice(tag: str, url: str, days: tuple[str, ...]) -> dict[str, Any]:
    out_pq = CACHE_DIR / f"{tag}_smart.parquet"
    mf_p = CACHE_DIR / f"{tag}_manifest.json"
    if out_pq.exists() and mf_p.exists():
        print(
            f"ALREADY_CACHED {tag}: {out_pq.stat().st_size / 1048576:.2f} MB",
            flush=True,
        )
        return json.loads(mf_p.read_text(encoding="utf-8"))

    t0 = time.perf_counter()
    members = _list_zip_members(url)
    want = set(days)
    sel = sorted(
        (m for m in members if any(d in m["name"] for d in want)),
        key=lambda m: m["name"],
    )
    print(
        f"[{tag}] Selected {len(sel)} members (~{sum(m['comp_sz'] for m in sel) / 1048576:.1f} MB compressed)",
        flush=True,
    )
    writer: pq.ParquetWriter | None = None
    day_stats: list[dict[str, Any]] = []
    tot_rows = tot_fails = 0
    try:
        for i, m in enumerate(sel):
            tbl, csha, nf = _stream_member_to_table(url, m)
            if writer is None:
                writer = pq.ParquetWriter(out_pq, tbl.schema, compression="zstd")
            writer.write_table(tbl)
            tot_rows += tbl.num_rows
            tot_fails += nf
            day_stats.append(
                {
                    "member": m["name"],
                    "rows": tbl.num_rows,
                    "failures": nf,
                    "comp_bytes": m["comp_sz"],
                    "comp_sha16": csha,
                }
            )
            if (i + 1) % 7 == 0 or i + 1 == len(sel):
                print(
                    f"  [{tag} {i + 1:2d}/{len(sel)}] {m['name']} rows={tbl.num_rows} fails={nf} cum_fails={tot_fails}",
                    flush=True,
                )
    finally:
        if writer is not None:
            writer.close()

    pq_sha = hashlib.sha256(out_pq.read_bytes()).hexdigest()
    mf = {
        "tag": tag,
        "source_url": url,
        "days": list(days),
        "total_rows": tot_rows,
        "total_failures": tot_fails,
        "parquet_bytes": out_pq.stat().st_size,
        "parquet_sha256": pq_sha,
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "members": day_stats,
    }
    mf_p.write_text(json.dumps(mf, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"DONE {tag}: {out_pq.stat().st_size / 1048576:.2f} MB rows={tot_rows} fails={tot_fails} in {mf['elapsed_s']}s",
        flush=True,
    )
    return mf


def main() -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    for tag, url, days in SLICES:
        ingest_slice(tag, url, days)


if __name__ == "__main__":
    main()
