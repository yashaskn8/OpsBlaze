"""Read public historic RIPE Atlas packet counters. No new measurements or probing."""

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import urlopen

import numpy as np

CACHE = Path(os.environ.get("G7_CACHE", ".venv/g7"))
START = int(datetime(2025, 11, 10, tzinfo=UTC).timestamp())
SLOTS = 8 * 288


def load(start, stop, probes=()):
    url = f"https://atlas.ripe.net/api/v2/measurements/1001/results/?start={start}&stop={stop}"
    if probes:
        url += "&probe_ids=" + ",".join(map(str, probes))
    with urlopen(url, timeout=120) as source:
        raw = source.read(32_000_001)
    if len(raw) > 32_000_000:
        raise ValueError("archive over budget")
    rows = json.loads(raw)
    if not rows or not isinstance(rows, list):
        raise ValueError("no results")
    return rows, hashlib.sha256(raw).hexdigest()


def capture():
    CACHE.mkdir(exist_ok=True, parents=True)
    roster = CACHE / "roster.local"
    if not roster.exists():
        data, sha = load(START - 300, START)
        ids = {r["prb_id"] for r in data if r["timestamp"] < START and r["msm_id"] == 1001}
        probes = sorted(ids, key=lambda i: hashlib.sha256(f"g7-{i}".encode()).digest())[:32]
        if len(probes) != 32:
            raise ValueError("incomplete roster")
        roster.write_text(json.dumps([probes, sha]))
    probes, sha = json.loads(roster.read_text())
    print("roster", sha, flush=True)
    for part in range(8):
        dst = CACHE / f"atlas7-{part}.npy"
        if dst.exists():
            continue
        subset = probes[4 * part : 4 * part + 4]
        data, sha = load(START, START + 300 * SLOTS, subset)
        values = np.full((4, SLOTS), np.nan)
        for r in data:
            t = (r["timestamp"] - START) // 300
            sent, recv = r.get("sent"), r.get("rcvd")
            if (
                r["msm_id"] != 1001
                or not 0 <= t < SLOTS
                or r["prb_id"] not in subset
                or type(sent) is not int
                or type(recv) is not int
                or not 0 <= recv <= sent
                or not sent
            ):
                continue
            i = subset.index(r["prb_id"])
            values[i, t] = np.fmax(values[i, t], (sent - recv) / sent)
        if not np.isfinite(values).any():
            raise ValueError("empty partition")
        dst.with_suffix(".sha256").write_text(sha)
        np.save(dst, values, allow_pickle=False)
        print(part, len(data), sha, flush=True)


if __name__ == "__main__":
    capture()
