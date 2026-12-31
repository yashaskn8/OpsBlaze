"""Lawfully archive RIPE Atlas 1001 multimodal telemetry (loss + RTT + jitter + TTL + timeout)
for the EXACT existing Genesis VII 32-probe roster and 2025-11-10..2025-11-17 8-day window.
Strictly read-only GET requests to public historic RIPE Atlas archive API.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import Request, urlopen

import numpy as np

G7_CACHE = Path(".venv/g7")
CACHE = Path(os.environ.get("G11_CACHE", ".venv/g11"))
START = int(datetime(2025, 11, 10, tzinfo=UTC).timestamp())
SLOTS = 8 * 288
# Channels: 0=loss_frac, 1=rtt_avg_ms, 2=rtt_max_ms, 3=rtt_jitter_ms(max-min), 4=ttl, 5=timeout_any(rcvd<sent)
N_CH = 6


def _fetch(probes: list[int], stop: int) -> tuple[list[dict], str]:
    url = (
        f"https://atlas.ripe.net/api/v2/measurements/1001/results/"
        f"?start={START}&stop={stop}&probe_ids={','.join(map(str, probes))}"
    )
    req = Request(url, headers={"User-Agent": "OpsBlaze-Research/1.0"})
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            with urlopen(req, timeout=120) as resp:
                raw = resp.read(64_000_001)
            if len(raw) > 64_000_000:
                raise ValueError("archive over 64MB budget")
            rows = json.loads(raw)
            if not isinstance(rows, list) or not rows:
                raise ValueError("empty RIPE Atlas response")
            return rows, hashlib.sha256(raw).hexdigest()
        except Exception as exc:
            last_err = exc
            time.sleep(2.0 * (attempt + 1))
    assert last_err is not None
    raise last_err


def capture_multimodal() -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    roster = json.loads((G7_CACHE / "roster.local").read_text(encoding="utf-8"))
    probes: list[int] = roster[0]
    stop = START + 300 * SLOTS
    manifest: dict[str, str] = {"roster_sha256": roster[1], "start_utc": "2025-11-10T00:00:00Z", "slots": str(SLOTS)}
    for part in range(8):
        dst = CACHE / f"atlas11_mm_{part}.npy"
        sha_p = dst.with_suffix(".sha256")
        if dst.exists() and sha_p.exists():
            manifest[f"part_{part}"] = sha_p.read_text(encoding="utf-8").strip()
            print(f"part {part} cached", flush=True)
            continue
        subset = probes[4 * part : 4 * part + 4]
        rows, raw_sha = _fetch(subset, stop)
        arr = np.full((4, SLOTS, N_CH), np.nan, dtype=float)
        for r in rows:
            t = (r["timestamp"] - START) // 300
            sent, recv = r.get("sent"), r.get("rcvd")
            if (
                r.get("msm_id") != 1001
                or not 0 <= t < SLOTS
                or r.get("prb_id") not in subset
                or type(sent) is not int
                or type(recv) is not int
                or not 0 <= recv <= sent
                or sent <= 0
            ):
                continue
            i = subset.index(r["prb_id"])
            loss = (sent - recv) / sent
            arr[i, t, 0] = np.fmax(arr[i, t, 0], loss)
            arr[i, t, 5] = np.fmax(arr[i, t, 5], 1.0 if recv < sent else 0.0)
            avg_v, max_v, min_v, ttl_v = r.get("avg"), r.get("max"), r.get("min"), r.get("ttl")
            if isinstance(avg_v, (int, float)) and np.isfinite(avg_v) and avg_v >= 0:
                arr[i, t, 1] = np.fmax(arr[i, t, 1], float(avg_v))
            if isinstance(max_v, (int, float)) and np.isfinite(max_v) and max_v >= 0:
                arr[i, t, 2] = np.fmax(arr[i, t, 2], float(max_v))
            if (
                isinstance(max_v, (int, float))
                and isinstance(min_v, (int, float))
                and np.isfinite(max_v)
                and np.isfinite(min_v)
                and max_v >= min_v >= 0
            ):
                arr[i, t, 3] = np.fmax(arr[i, t, 3], float(max_v - min_v))
            if isinstance(ttl_v, (int, float)) and np.isfinite(ttl_v) and ttl_v > 0:
                arr[i, t, 4] = float(ttl_v)
        np.save(dst, arr, allow_pickle=False)
        sha_p.write_text(raw_sha, encoding="utf-8")
        manifest[f"part_{part}"] = raw_sha
        print(f"part {part} fetched rows={len(rows)} sha={raw_sha[:12]}", flush=True)
    (CACHE / "atlas11_manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print("DONE atlas11 multimodal", flush=True)


if __name__ == "__main__":
    capture_multimodal()
