"""Reconstruct a disjoint ping panel from the public RIPE Atlas results archive."""

from __future__ import annotations

import hashlib
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import Request, urlopen

import numpy as np

START = int(datetime(2025, 12, 8, tzinfo=UTC).timestamp())
N = 9 * 288
OUT = Path(".venv/g13")
URL = "https://atlas.ripe.net/api/v2/measurements/1001/results/"


def digest(b):
    return hashlib.sha256(b).hexdigest()


def fetch(query):
    for attempt in range(3):
        try:
            with urlopen(
                Request(URL + query, headers={"User-Agent": "OpsBlaze-Research/1.0"}),
                timeout=90,
            ) as r:
                raw = r.read(32_000_001)
            if len(raw) > 32_000_000:
                raise ValueError("archive page exceeded budget")
            rows = json.loads(raw)
            if not isinstance(rows, list):
                raise TypeError("expected archive records")
            return rows, digest(raw)
        except (OSError, ValueError):
            if attempt == 2:
                raise
            time.sleep(3 * (attempt + 1))


def project(rows, ids, start=START):
    a = np.full((len(ids), N, 7), np.nan)
    for r in sorted(rows, key=lambda x: x["timestamp"]):
        t = (r["timestamp"] - start) // 300
        if not 0 <= t < N or r.get("msm_id") != 1001 or r.get("prb_id") not in ids:
            continue
        s, k = r.get("sent"), r.get("rcvd")
        if type(s) is not int or type(k) is not int or s <= 0 or not 0 <= k <= s:
            continue
        v = a[ids.index(r["prb_id"]), t]
        v[0] = np.fmax(v[0], (s - k) / s)
        v[5] = float(v[0] > 0)
        if (s - k) / s >= 0.10 and np.isnan(v[6]):
            v[6] = (r["timestamp"] - start) % 300
        avg, mx, mn, ttl = (r.get(key) for key in ("avg", "max", "min", "ttl"))
        for i, x in ((1, avg), (2, mx)):
            if isinstance(x, (int, float)) and np.isfinite(x) and x >= 0:
                v[i] = np.fmax(v[i], x)
        if (
            all(isinstance(x, (int, float)) and np.isfinite(x) for x in (mx, mn))
            and mx >= mn >= 0
        ):
            v[3] = np.fmax(v[3], mx - mn)
        if isinstance(ttl, (int, float)) and np.isfinite(ttl) and ttl > 0:
            v[4] = ttl
    return a


def main():
    import sys

    name = "w4" if "--later" in sys.argv else "w3"
    start = START + (14 * 86400 if name == "w4" else 0)
    path = OUT / "sealed.local"
    seed = json.loads(
        (
            path if path.exists() else Path("docs/engineering/genesis_xiii/seeds.json")
        ).read_text()
    )["prediction"]
    old = json.loads(Path(".venv/g7/roster.local").read_text())[0]
    rows, h = fetch(f"?start={START - 300}&stop={START}")
    eligible = {
        r["prb_id"] for r in rows if r.get("msm_id") == 1001 and r["timestamp"] < START
    }
    ids = sorted(
        eligible.difference(old), key=lambda i: digest(f"{seed}/{i}".encode())
    )[:48]
    if len(ids) != 48:
        raise ValueError("insufficient sites")
    report = {
        "start": start,
        "slots": N,
        "roster_source": h,
        "eligible": len(eligible),
        "sites": len(ids),
        "overlap": len(set(ids).intersection(old)),
        "roster": digest(json.dumps(ids).encode()),
        "pages": [],
    }
    if (
        name == "w4"
        and report["roster"] != json.loads((OUT / "w3.json").read_text())["roster"]
    ):
        raise ValueError("probe cohort changed")
    batches = []
    for i in range(0, len(ids), 4):
        subset = ids[i : i + 4]
        key = digest(json.dumps(subset).encode())
        p = OUT / (("w4-" if name == "w4" else "") + f"slots-{key}.npy")
        receipt = p.with_suffix(".json")
        if not receipt.exists():
            rows, sha = fetch(
                f"?start={start}&stop={start + 300 * N}&probe_ids="
                + ",".join(map(str, subset))
            )
            np.save(p, project(rows, subset, start))
            receipt.write_text(
                json.dumps(
                    {"source": sha, "rows": len(rows), "array": digest(p.read_bytes())}
                )
            )
        entry = json.loads(receipt.read_text())
        if digest(p.read_bytes()) != entry["array"]:
            raise ValueError("cache mismatch")
        batches.append(np.load(p, allow_pickle=False))
        report["pages"].append(entry)
        print("page", len(batches), "of 12", flush=True)
    panel = np.concatenate(batches)
    np.save(OUT / f"{name}.npy", panel)
    report.update(
        sha256=digest((OUT / f"{name}.npy").read_bytes()),
        observed=int(np.isfinite(panel[:, :, 0]).sum()),
    )
    (OUT / f"{name}.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
