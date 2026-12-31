"""Project public historical Atlas results to per-window counters and RTT only."""

import hashlib
import json
import math
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import urlopen


def project(month):
    start = int(datetime(2025, month, 1, tzinfo=UTC).timestamp())
    url = f"https://atlas.ripe.net/api/v2/measurements/1001/results/?start={start}&stop={start + 300}"
    with urlopen(url, timeout=60) as response:
        blob = response.read(32_000_001)
    if len(blob) > 32_000_000:
        raise ValueError("oversized capture")
    records = json.loads(blob)
    if not isinstance(records, list) or not records:
        raise ValueError("missing measurement archive")
    groups = defaultdict(list)
    for r in records:
        sent, received, high = r.get("sent"), r.get("rcvd"), r.get("max")
        if not (
            r["msm_id"] == 1001
            and start <= r["timestamp"] < start + 300
            and type(sent) is type(received) is int
            and 0 <= received <= sent
            and sent > 0
        ):
            continue
        if (
            not received
            or type(high) not in (int, float)
            or not math.isfinite(high)
            or not 0 <= high <= 3600000
        ):
            high = None
        groups[r["prb_id"]].append((sent, received, high))
    # No network address, probe identifier or wall-clock data in the projection.
    panel = [v for _, v in sorted(groups.items())]
    if not panel:
        raise ValueError("no eligible counters")
    return {"sha256": hashlib.sha256(blob).hexdigest(), "records": len(records), "panel": panel}


if __name__ == "__main__":
    for month in (2, 5, 8):
        path = Path(f".venv/g6/atlas{month}.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            record = project(month)
            print(month, record["records"], len(record["panel"]), flush=True)
            with path.open("x", encoding="utf8") as output:
                json.dump(record, output)
