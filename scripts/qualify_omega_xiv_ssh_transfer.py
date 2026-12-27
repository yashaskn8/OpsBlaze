"""Measure only producer-asserted authentication outcomes, without running assertions.

CrowdSecurity/hub 77ee937e97baac5346a30e426a371cf8d3792e3a,
.tests/sshd-logs/. This is parser interoperability on producer examples,
not real incidents or independently adjudicated malicious activity.
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re

from backend.archived_auth import reported_access_outcome

MANIFEST = {
    "log": (5156, "4cd0836239af338083414ea6600be91ebe6788007a54c4e03583327e999665c2"),
    "assert": (
        88941,
        "e8ecb6f803b9fe5f52096f821cd9dfaa108162d4c6c2c80b2ec61a14c516fcf6",
    ),
}
RAW = re.compile(
    r'^results\["s00-raw"\]\["crowdsecurity/syslog-logs"\]\[(\d+)\]\.Evt\.Parsed\["message"\] == (".*")$'
)
KIND = re.compile(
    r'^results\["s01-parse"\]\["crowdsecurity/sshd-logs"\]\[(\d+)\]\.Evt\.Meta\["log_type"\] == "([a-z_-]+)"$'
)


def _read(path: Path, key: str):
    n, pin = MANIFEST[key]
    with path.open("rb") as handle:
        data = handle.read(n + 1)
    if len(data) != n or hashlib.sha256(data).hexdigest() != pin:
        raise ValueError("not the pinned producer fixture")
    return data.decode("utf-8").splitlines()


def evaluate(log_path: Path, assertion_path: Path):
    logs, assertions = _read(log_path, "log"), _read(assertion_path, "assert")
    bodies, labels = {}, {}
    for assertion in assertions:
        if match := RAW.fullmatch(assertion):
            idx, text = int(match[1]), json.loads(match[2])
            if idx in bodies or not isinstance(text, str) or text not in logs[idx]:
                raise ValueError("misaligned or duplicated upstream message ordinal")
            bodies[idx] = text
        if match := KIND.fullmatch(assertion):
            idx, label = int(match[1]), match[2]
            if idx in labels or not 0 <= idx < len(logs):
                raise ValueError("duplicate or out-of-range producer outcome ordinal")
            labels[idx] = label
    if len(logs) != 40 or not all(i in bodies for i in labels):
        raise ValueError("incomplete producer-label join")
    counts = Counter()
    for idx, name in labels.items():
        outcome = {"ssh_failed-auth": "failure", "ssh_successful-auth": "success"}.get(
            name
        )
        if outcome is not None:
            counts[f"{outcome}->{reported_access_outcome(bodies[idx])}"] += 1
    return {
        "source_rows": len(logs),
        "rows_with_provider_type": len(labels),
        "provider_type_distribution": dict(sorted(Counter(labels.values()).items())),
        "explicit_auth_outcomes": sum(counts.values()),
        "confusion": dict(sorted(counts.items())),
        "non_auth_or_unlabeled_excluded": len(logs) - sum(counts.values()),
        "scope": "Provider access-auth outcome extraction, not detection of attack or confirmed compromise. No precision or specificity without representative negatives.",
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--log", required=True, type=Path)
    p.add_argument("--assertions", required=True, type=Path)
    args = p.parse_args()
    print(json.dumps(evaluate(args.log, args.assertions), sort_keys=True))
