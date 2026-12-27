"""Assess a frozen message grammar on a pinned, strictly bounded gzip prefix.

Only public archival measurements. The outcome code supplies the *reference*,
never classifier input, and does not represent an incident or malicious use.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import zlib
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from backend.archived_auth import reported_access_outcome
from backend.archived_windows_auth import windows_logon_outcome
from scripts.baselines.omega_xiii_windows_frozen import (
    windows_logon_outcome as frozen_windows_outcome,
)

PREFIX_LIMIT = 16 * 1024**2
INFLATED_LIMIT = 768 * 1024**2
MAX_LINE = 512 * 1024


def rows(path):
    if not 1 <= path.stat().st_size <= PREFIX_LIMIT:
        raise ValueError("invalid archive prefix")
    dz = zlib.decompressobj(31)
    pending = b""
    total = 0
    with path.open("rb") as f:
        while block := f.read(32768):
            content = dz.decompress(block, 4 * 1024**2)
            if dz.unconsumed_tail:
                raise ValueError("excessive expansion in archive block")
            total += len(content)
            if total > INFLATED_LIMIT:
                raise ValueError("archive expansion exceeds budget")
            lines = (pending + content).split(b"\n")
            pending = lines.pop()
            if len(pending) > MAX_LINE:
                raise ValueError("oversized unfinished record")
            for line in lines:
                if not 1 <= len(line) <= MAX_LINE:
                    raise ValueError("invalid or empty complete row")
                export = json.loads(line)
                if not isinstance(export, dict) or export.get("preview") is not False:
                    raise ValueError("expected final archived event")
                yield export["result"]
    # Compressed range need not end at a row or gzip member. Never count a partial row.


def interval(k, n):
    if not n:
        return None
    z = 1.959963984540054
    p = k / n
    d = 1 + z * z / n
    h = z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n) / d
    m = (p + z * z / (2 * n)) / d
    return [round(max(0, m - h), 8), round(min(1, m + h), 8)]


def measure(groups):
    totals = sum((c for c in groups.values()), Counter())

    def rate(c):
        d = c["failure_fp"] + c["failure_tn"]
        return c["failure_fp"] / d if d else None

    keys = sorted(groups)
    rng = random.Random(317)
    stats = []
    if len(keys) >= 4:
        for _ in range(400):
            n = Counter()
            for _ in keys:
                n.update(groups[rng.choice(keys)])
            v = rate(n)
            if v is not None:
                stats.append(v)
    stats.sort()
    return {
        "counts": dict(sorted(totals.items())),
        "represented_five_minute_blocks": len(keys),
        "failure_fpr_over_nonfailure_codes": rate(totals),
        "failure_fpr_wilson_95_iid_sensitivity": interval(
            totals["failure_fp"], totals["failure_fp"] + totals["failure_tn"]
        ),
        "failure_fpr_timeblock_bootstrap_95_sensitivity": [
            stats[int(0.025 * (len(stats) - 1))],
            stats[int(0.975 * (len(stats) - 1))],
        ]
        if stats
        else None,
        "logon_decision_coverage_wilson_95_iid_sensitivity": interval(
            totals["eligible_decided"], totals["eligible"]
        ),
        "failure_recall_wilson_95_iid_sensitivity": interval(
            totals["failure_tp"], totals["failure_tp"] + totals["failure_fn"]
        ),
        "record_weighted_accuracy_on_eligible": totals["eligible_correct"]
        / totals["eligible"]
        if totals["eligible"]
        else None,
        "failure_fp_per_1000_examined": 1000 * totals["failure_fp"] / totals["all"]
        if totals["all"]
        else None,
    }


def parse_export_time(value: str) -> datetime:
    """Handle BOTS exporter offset spellings explicitly; reject unknown/naive zones."""
    if not isinstance(value, str) or not 1 <= len(value) <= 64:
        raise ValueError("invalid export time")
    for label, offset in ((" MDT", "-06:00"), (" MST", "-07:00"), (" UTC", "+00:00")):
        if value.endswith(label):
            value = value[: -len(label)] + offset
            break
    instant = datetime.fromisoformat(value)
    if instant.utcoffset() is None:
        raise ValueError("timestamp without timezone")
    return instant


def evaluate(path):
    old = defaultdict(Counter)
    new = defaultdict(Counter)
    frozen = defaultdict(Counter)
    cohorts = Counter()
    hosts = set()
    units = set()
    dups = 0
    times = []
    missing = Counter()
    for i, r in enumerate(rows(path)):
        if i >= 500000:
            raise ValueError("record budget")
        required = (
            "EventCode",
            "SourceName",
            "LogName",
            "Message",
            "_time",
            "host",
            "RecordNumber",
        )
        for k in required:
            if not isinstance(r.get(k), str):
                missing[k] += 1
        # Avoid cherry-picking. Missing/inconsistent producer schema invalidates replay.
        if missing:
            raise ValueError(f"missing archived fields: {sorted(missing)}")
        when = parse_export_time(r["_time"])
        if when.utcoffset() is None:
            raise ValueError("timestamp without timezone")
        ts = int(when.timestamp())
        times.append(ts)
        host = r["host"]
        hosts.add(host)
        key = (host, r["RecordNumber"], r["LogName"])
        if key in units:
            dups += 1
        units.add(key)
        code = r["EventCode"]
        if not code.isascii() or not code.isdigit() or len(code) > 8:
            raise ValueError("invalid reference code")
        truth = {"4624": "success", "4625": "failure"}.get(code, "unclassified")
        cohorts[truth] += 1
        for groups, answer in (
            (old, reported_access_outcome(r["Message"])),
            (
                frozen,
                frozen_windows_outcome(
                    r["Message"], provider=r["SourceName"], channel=r["LogName"]
                ),
            ),
            (
                new,
                windows_logon_outcome(
                    r["Message"], provider=r["SourceName"], channel=r["LogName"]
                ),
            ),
        ):
            group = groups[ts // 300]
            group["all"] += 1
            group[
                "failure_" + ("tp" if answer == "failure" else "fn")
                if truth == "failure"
                else "failure_" + ("fp" if answer == "failure" else "tn")
            ] += 1
            if truth != "unclassified":
                group["eligible"] += 1
                group["eligible_decided"] += int(answer != "unclassified")
                group["eligible_correct"] += int(answer == truth)
            elif answer != "unclassified":
                group["nonlogon_claims"] += 1
    if not times:
        raise ValueError("no complete final records")
    return {
        "scope": "Exposed after one frozen evaluation; publisher's forensic competition environment, not a production bank, prospective attack test, or randomized event sample.",
        "source": "https://github.com/splunk/botsv1/tree/f2ce34ca1e98d25a4ddb78f6fc32efe1b5800e05",
        "license": "CC0-1.0; only aggregate measurements redistributed",
        "artifact": "https://s3.amazonaws.com/botsdataset/botsv1/json-by-sourcetype/botsv1.WinEventLog-Security.json.gz",
        "source_etag": "e5d60a04b6fe22700129856f9107c40a-240",
        "total_compressed_bytes": 4021886837,
        "contiguous_compressed_prefix_bytes": path.stat().st_size,
        "prefix_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "frozen_classifier_commit": "1bfc8d2de29cb01981337f4abb545786fc61dfbe",
        "frozen_classifier_sha256": "d4ec805cb58191864ddea74e312f7e118057aa3ecc57e1e33057ef0353fe519c",
        "reference_documentation": [
            "https://learn.microsoft.com/en-us/windows/security/threat-protection/auditing/event-4624",
            "https://learn.microsoft.com/en-us/windows/security/threat-protection/auditing/event-4625",
        ],
        "reference": "Security audit provider event codes 4624 and 4625 designate successful and failed logon reports. All other codes count as non-4625 controls, not proof of benign actors; rendered text and event code are two representations of the same event, not independent indicators of compromise.",
        "performance_population": {
            "complete_records": len(times),
            "source_hosts": len(hosts),
            "source_windows_record_ids": len(units),
            "repeated_host_channel_record_keys": dups,
            "reference_counts": dict(cohorts),
            "unique_seconds": len(set(times)),
            "observed_time_span_hours": round((max(times) - min(times)) / 3600, 3),
        },
        "previous_posix_extractor": measure(old),
        "frozen_windows_extractor": measure(frozen),
        "bounded_header_revision": measure(new),
        "limitations": [
            "Contiguous byte prefix, not all events or necessarily chronological. Uses English provider rendering only.",
            "CI sensitivity only: events and time blocks are not independent representative estates. A zero observed FP count does not establish zero FPR.",
            "No confirmed intrusions, production alert labels, or complete asset exposure time: no incident precision, calibrated compromise probability, or operational alerts/day claimed.",
            "No comparison to Windows event-code lookup as a predictive model: lookup is the reference decoder. The result tests text-only interoperability, not anomaly discrimination.",
        ],
        "effect_authorized": False,
        "promotion_eligible": False,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--prefix", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    a.output.write_text(
        json.dumps(evaluate(a.prefix), indent=2, sort_keys=True, allow_nan=False) + "\n"
    )
