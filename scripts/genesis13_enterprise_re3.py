"""Matched RE3 code-fault transfer across all three architectures in the publisher's mirror."""

from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scripts.genesis12_openrca_ingest import _get_bytes

REV = "8b6c06a7a15bcecdbf70b611a13b789c5925dc17"
SOURCE = "phamquiluan/RCAEval"
ROSTER = "5595bc748a3c2b8c80afe8fadf919176edefa31c894aa9a3c71be1b73471cfd1"


def acquire(cache: Path):
    start = time.monotonic()
    cache.mkdir(parents=True, exist_ok=True)
    meta = json.loads(
        _get_bytes(
            f"https://huggingface.co/api/datasets/{SOURCE}/revision/{REV}",
            max_bytes=1_000_000,
        )
    )
    files = sorted(
        item["rfilename"]
        for item in meta["siblings"]
        if item["rfilename"].startswith("re3")
    )
    folders = sorted({file.split("/")[0] for file in files})
    if len(folders) != 90 or len(files) > 370:
        raise ValueError("unexpected RE3 roster")

    def get(rel):
        if not re.fullmatch(
            r"re3(?:ob|tt|ss)_[A-Za-z0-9_-]+/(?:inject_time\.txt|(?:metrics|traces|logs)\.parquet)",
            rel,
        ):
            raise ValueError("unexpected RE3 file")
        folder, name = rel.split("/")
        dst = cache / str(folders.index(folder)) / name
        dst.parent.mkdir(exist_ok=True)
        if dst.exists() and dst.stat().st_size <= 40_000_000:
            data = dst.read_bytes()
        else:
            for attempt in range(3):
                try:
                    data = _get_bytes(
                        f"https://huggingface.co/datasets/{SOURCE}/resolve/{REV}/{rel}",
                        max_bytes=40_000_000,
                        timeout=50,
                    )
                    break
                except OSError:
                    if attempt == 2:
                        raise
                    time.sleep(2**attempt)
            dst.write_bytes(data)
        return hashlib.sha256(data).hexdigest()

    files = [f for f in files if not f.endswith("/root_cause.txt")]
    with ThreadPoolExecutor(5) as pool:
        hashes = dict(zip(files, pool.map(get, files), strict=True))
    (cache / "roster.json").write_text(
        json.dumps(hashes, sort_keys=True, indent=2) + "\n"
    )
    print(len(files), "files", round(time.monotonic() - start, 1), "seconds")


def predict(folder):
    """Only numeric folder aliases enter the reader. No service or fault directory labels."""
    import math
    from collections import defaultdict

    import numpy as np
    import pyarrow.parquet as pq

    from scripts.genesis13_enterprise import ERROR, score, supplement
    from scripts.genesis13_enterprise_model import metric_evidence, spans

    def batches(name, cols):
        file = pq.ParquetFile(folder / f"{name}.parquet")
        if file.metadata.num_rows > 250000 or file.metadata.num_columns > 400:
            raise ValueError("unexpected table dimensions")
        for part in file.iter_batches(
            batch_size=32768, columns=cols, use_threads=False
        ):
            yield [column.to_numpy(zero_copy_only=False) for column in part.columns]

    onset = int((folder / "inject_time.txt").read_text())
    table = pq.ParquetFile(folder / "metrics.parquet")
    names = table.schema.names
    samples = next(batches("metrics", names))
    ts = samples[names.index("time")]
    windows = {}
    baro = {}
    for name, y in zip(names, samples, strict=True):
        if "_" not in name:
            continue
        service, kpi = name.rsplit("_", 1)
        sel = np.isfinite(y)
        x, z = y[sel & (ts < onset)], y[sel & (ts >= onset)]
        if len(x) < 5 or len(z) < 2:
            continue
        windows[service, kpi] = (x, z)
        if np.ptp(x) > 0 and np.ptp(z) > 0:
            low, mid, high = np.quantile(x, [0.25, 0.5, 0.75])
            scale = high - low if high - low > 1e-14 else 1
            baro[service] = max(baro.get(service, -math.inf), (max(z) - mid) / scale)
    services, zscore, g10 = metric_evidence(windows)
    events = defaultdict(lambda: [[], []])
    edges = {}
    for t, names, messages in batches(
        "logs", ["timestamp", "container_name", "message"]
    ):
        for stamp, s, message in zip(t, names, messages, strict=True):
            if s in services and message is not None:
                events[s, "log"][int(stamp >= onset)].append(
                    int(bool(ERROR.search(message[:4096])))
                )
    if (folder / "traces.parquet").exists():
        cols = [
            "traceID",
            "serviceName",
            "spanID",
            "parentSpanID",
            "startTime",
            "duration",
            "statusCode",
        ]
        for block in batches("traces", cols):
            groups = [[], []]
            for tx, s, span, parent, start, dur, status in zip(*block, strict=True):
                if s and start and dur >= 0:
                    phase = int(start >= onset * 1e6)
                    failed = math.isfinite(status) and (
                        400 <= status < 600 or 1 <= status < 17
                    )
                    groups[phase].append(
                        (tx, s, span, parent, start / 1000, dur / 1000, failed)
                    )
            for phase, group in enumerate(groups):
                for s, duration, failed in spans(group, edges):
                    events[s, "trace"][phase].append(math.log1p(duration))
                    events[s, "failed"][phase].append(int(failed))
    supplement(services, events)
    result, stats, roots = score(services, edges, zscore, g10)
    result["baro_metric_core"] = sorted(
        services, key=lambda s: (-baro.get(s, -math.inf), s)
    )
    result["log_only"] = sorted(services, key=lambda s: (-(services[s].log or 0.0), s))
    return result, stats, roots


def evaluate(cache):
    from collections import Counter

    from scripts.genesis13_enterprise import file_hash, pinned_json, summarize

    start = time.monotonic()
    hashes = pinned_json(cache / "roster.json", ROSTER)
    folders = sorted({rel.split("/")[0] for rel in hashes})
    if len(folders) != 90 or len(hashes) != 330:
        raise ValueError("incomplete RE3 archive")
    report = {
        "source": SOURCE,
        "revision": REV,
        "roster_sha256": file_hash(cache / "roster.json"),
        "exposure": "EXPOSED_REGRESSION_ONLY",
        "promotion_eligible": False,
        "systems": {},
    }
    for group in ("re3ob", "re3ss", "re3tt"):
        results = []
        truth = []
        counts = Counter()
        for i, folder in enumerate(folders):
            if not folder.startswith(group):
                continue
            path = cache / str(i)
            for name in (
                "inject_time.txt",
                "metrics.parquet",
                "logs.parquet",
                "traces.parquet",
            ):
                key = folder + "/" + name
                if (
                    key not in hashes
                    and name == "traces.parquet"
                    and not (path / name).exists()
                ):
                    continue
                if file_hash(path / name) != hashes[key]:
                    raise ValueError("corrupt RE3 partition")
            pred, stats, roots = predict(path)
            truth.append(folder.split("_")[1])
            results.append((pred, roots))
            counts.update(stats)
        if len(results) != 30:
            raise ValueError("RE3 environment count drifted")
        report["systems"][group] = summarize(results, truth, counts, "baro_metric_core")
        print(group, round(time.monotonic() - start, 2), flush=True)
    report["seconds"] = round(time.monotonic() - start, 2)
    return report


if __name__ == "__main__":
    if sys.argv[1] == "acquire":
        acquire(Path(sys.argv[2]))
    elif sys.argv[1] == "score":
        result = evaluate(Path(sys.argv[2]))
        Path(sys.argv[3]).write_text(
            json.dumps(result, sort_keys=True, indent=2) + "\n"
        )
        print(json.dumps(result))
