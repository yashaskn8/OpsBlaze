"""Stream public benchmark observations only. Keep compact per-operation counts locally."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from backend.investigator.multimodal_rca import SpanSample, summarize_spans
from scripts.titan_hardening_nezha_eval import _norm_svc

REV = "d8140101fdb4e7dfb60d3ef9f64706f382b68470"
BASE = f"https://raw.githubusercontent.com/IntelligentDDS/Nezha/{REV}/rca_data"
CACHE = Path(os.environ.get("LOCALAPPDATA", ".")) / "OpsBlazeCache"
ORIGIN = re.compile(
    r"threw exception|caused by:|traceback \(most recent call last\)|\b\w+Exception\b|panic:", re.IGNORECASE
)
REMOTE = re.compile(
    r"remote|restclient|httpservererror|feign|bad gateway|upstream|downstream|received status", re.IGNORECASE
)
ERROR = re.compile(r"\b(?:ERROR|FATAL|SEVERE)\b")


def _minute(rows, kind):
    counts = defaultdict(Counter)
    spans = {}
    conflicts = set()
    for row in rows:
        service = _norm_svc(row["PodName"])
        if not service:
            continue
        if kind == "log":
            msg = row["Log"][:8192]
            ts = int(row["TimeUnixNano"]) // 10**9
            kind_log = "line"
            if ORIGIN.search(msg):
                kind_log = "remote" if REMOTE.search(msg) else "exception"
            elif ERROR.search(msg):
                kind_log = "error"
            counts[ts][service, kind_log, ""] += 1
        else:
            key = row["TraceID"], row["SpanID"]
            if not all(key):
                continue
            value = (
                row["ParentID"],
                service,
                row["OperationName"][:96],
                int(row["StartTimeUnixNano"]) // 10**9,
                int(row["Duration"]),
            )
            if key in spans and spans[key] != value:
                conflicts.add(key)
            spans[key] = value
    for key in conflicts:
        spans.pop(key)
    parents = {(tid, v[0]) for (tid, _), v in spans.items()}
    for (tid, sid), (pid, service, op, ts, dur) in spans.items():
        if dur < 0 or not op:
            continue
        c = counts[ts]
        c[service, "calls", op] += 1
        c[service, "duration", op] += dur
        if (tid, sid) in parents:
            c[service, "continued", op] += 1
        parent = spans.get((tid, pid))
        if parent and parent[1] != service:
            c[service, "incoming", parent[1]] += 1
    return {str(t): [[*key, n] for key, n in c.items()] for t, c in counts.items()}


def _normalized(rows):
    for row in rows:
        yield SpanSample(
            row["TraceID"],
            row["SpanID"],
            row["ParentID"] or "root",
            _norm_svc(row["PodName"]),
            row["OperationName"][:80],
            int(row["StartTimeUnixNano"]),
            int(row["EndTimeUnixNano"]),
            int(row["Duration"]),
        )


def _fetch(item):
    day, name = item.split("|")
    if not re.fullmatch(r"\d{4}-\d\d-\d\d", day) or not re.fullmatch(r"\d\d_\d\d_(?:trace|log)\.csv", name):
        raise ValueError("unexpected minute name")
    kind = name[6:-4]
    path = Path(".venv/o3/minutes") / f"{day}-{name}.json"
    edges = Path(".venv/o3/edges") / path.name
    if path.exists() and (kind == "log" or edges.exists()):
        return
    for attempt in range(3):
        try:
            with httpx.stream("GET", f"{BASE}/{day}/{kind}/{name}", timeout=45) as response:
                response.raise_for_status()
                data = bytearray()
                for chunk in response.iter_bytes():
                    if len(data) + len(chunk) > 32_000_000:
                        raise ValueError("minute exceeds bound")
                    data.extend(chunk)
            digest = hashlib.sha256(data).hexdigest()
            source = data.decode("utf-8-sig")
            if path.exists():
                if json.loads(path.read_text(encoding="utf-8"))["sha256"] != digest:
                    raise RuntimeError("observation source changed")
            else:
                obs = _minute(csv.DictReader(io.StringIO(source)), kind)
                out = {"sha256": digest, "observations": obs}
                path.with_suffix(".tmp").write_text(json.dumps(out), encoding="utf-8")
                path.with_suffix(".tmp").replace(path)
            if kind == "trace":
                window = summarize_spans(_normalized(csv.DictReader(io.StringIO(source))), max_spans=75_000)
                edges.with_suffix(".tmp").write_text(
                    json.dumps({"sha256": digest, "summary": window}), encoding="utf-8"
                )
                edges.with_suffix(".tmp").replace(edges)
            return
        except (httpx.HTTPError, ValueError, KeyError, csv.Error) as exc:
            if attempt == 2:
                print(item, type(exc).__name__, flush=True)


if __name__ == "__main__":
    csv.field_size_limit(2_000_000)
    Path(".venv/o3/minutes").mkdir(parents=True, exist_ok=True)
    Path(".venv/o3/edges").mkdir(parents=True, exist_ok=True)
    cache = json.loads((CACHE / "nezha_multimodal_summaries.json").read_text(encoding="utf-8"))
    with ThreadPoolExecutor(5) as pool:
        list(pool.map(_fetch, sorted(set(cache["logs"]) | set(cache["traces"]), reverse=True)))
