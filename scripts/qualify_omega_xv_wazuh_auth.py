"""Read-only aggregate authentication fixture transfer; never execute fixtures."""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import importlib.util
import json
from pathlib import Path
import re

from backend.archived_auth import access_evidence_kind, reported_access_outcome

SOURCES = {
    "sshd.ini": (4843, "7098e66fc749972c49f289b2a5c4fcf05f357a97"),
    "macos-sshd.ini": (3921, "fee459d3ada04b0a54200449a8ee245b1e03ba37"),
}
SUCCESS = {5715, 64256}
FAILURE = {5710, 5716, 5718, 5728, 5738, 5755, 5758, 64251, 64253, 64254, 64260}
NONFINAL = {5701, 5704, 5706, 5717, 5721, 5722, 5723, 5724, 5739, 64255}
ENVELOPE = re.compile(
    r"^(?:[A-Z][a-z]{2}\s{1,2}\d{1,2}\s\d{2}:\d{2}:\d{2}\s\S{1,128}\s)?"
    r"(?:sshd|sshd-session|com\.openssh\.sshd)(?:\[\d{1,12}\])?:\s*"
)


def fixtures(directory):
    for filename, (size, blob) in SOURCES.items():
        with (directory / filename).open("rb") as handle:
            raw = handle.read(size + 1)
        if (
            len(raw) != size
            or hashlib.sha1(
                b"blob " + str(size).encode() + b"\0" + raw, usedforsecurity=False
            ).hexdigest()
            != blob
        ):
            raise ValueError("unverified producer fixture")
        # Producer schema intentionally permits repeated "log N pass/fail"
        # keys in one INI section. A generic strict INI map cannot preserve
        # them. Read every literal line once, without interpreting or executing.
        sections = []
        active = None
        for line in raw.decode().splitlines():
            text = line.strip()
            if not text or text.startswith(("#", ";")):
                continue
            if text.startswith("[") and text.endswith("]"):
                active = {"meta": {}, "logs": []}
                sections.append(active)
                continue
            if active is None or "=" not in text:
                raise ValueError("unrecognized fixture record schema")
            key, value = (part.strip() for part in text.split("=", 1))
            log = re.fullmatch(r"log\s+(\d{1,5})\s+(pass|fail)", key, re.I)
            if log:
                active["logs"].append((int(log[1]), log[2].lower(), value))
            elif (
                key.lower() in ("rule", "alert", "decoder")
                and key.lower() not in active["meta"]
            ):
                active["meta"][key.lower()] = value
            else:
                raise ValueError("unrecognized or duplicate fixture metadata")
        ordinal = 0
        for section in sections:
            for repeat, assertion, log in section["logs"] or [(0, "unknown", None)]:
                rule = (
                    section["meta"].get("rule")
                    if repeat == 1 and assertion == "pass"
                    else None
                )
                yield filename, ordinal, {"log": log, "rule": rule}
                ordinal += 1


def history_only(directory, baseline):
    # The ordinals are stable even if a case lacks a parseable log or label.
    for filename, ordinal, row in fixtures(directory):
        log = row.get("log")
        body = ENVELOPE.sub("", log.strip(), count=1) if isinstance(log, str) else ""
        yield {
            "filename": filename,
            "ordinal": ordinal,
            "baseline": baseline(body),
            "candidate": reported_access_outcome(body),
            "kind": access_evidence_kind(body),
            "log_present": log is not None,
        }


def grade(directory, predictions):
    truth = {}
    all_rule_counts = Counter()
    for filename, ordinal, row in fixtures(directory):
        key = (filename, ordinal)
        rule = row.get("rule") or ""
        # Only a single explicitly named producer rule. No scenario-dependent
        # guesses based on section names, log contents or predicted class.
        rule_id = int(rule) if re.fullmatch(r"\d{1,8}", rule.strip()) else None
        expected = (
            "success"
            if rule_id in SUCCESS
            else "failure"
            if rule_id in FAILURE
            else "unclassified"
            if rule_id in NONFINAL
            else None
        )
        truth[key] = expected
        all_rule_counts[str(rule_id)] += 1
    seen = set()
    metrics = {a: Counter() for a in ("baseline", "candidate")}
    kinds = Counter()
    counts = Counter()
    for row in predictions:
        key = (row["filename"], row["ordinal"])
        if key in seen or key not in truth:
            raise ValueError("invalid ordinal prediction roster")
        seen.add(key)
        expected = truth[key]
        if not row["log_present"]:
            counts["missing_log"] += 1
        counts[str(expected)] += 1
        kinds[row["kind"]] += 1
        for arm in metrics:
            metrics[arm][f"{expected}->{row[arm]}"] += 1
    if seen != set(truth):
        raise ValueError("incomplete ordinal roster")
    return {
        "all_rows": len(truth),
        "producer_counts": dict(counts),
        "rule_counts": dict(all_rule_counts),
        "paired_confusions": {k: dict(v) for k, v in metrics.items()},
        "typed_evidence_counts": dict(kinds),
        "authority": "Provider-authored finite examples only; not attack, compromise, unique-attempt or deployment evidence.",
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(__doc__)
    p.add_argument("--directory", type=Path, required=True)
    p.add_argument("--baseline", type=Path, required=True)
    p.add_argument("--baseline-sha256", required=True)
    p.add_argument("--predictions", type=Path, required=True)
    p.add_argument("--score", action="store_true")
    p.add_argument("--predictions-sha256")
    a = p.parse_args()
    if a.score:
        with a.predictions.open("rb") as stream:
            raw = stream.read(1_048_577)
        if (
            len(raw) > 1_048_576
            or hashlib.sha256(raw).hexdigest() != a.predictions_sha256
        ):
            raise ValueError("unverified ordinal prediction bytes")
        rows = [json.loads(l) for l in raw.splitlines()]
        print(json.dumps(grade(a.directory, rows), sort_keys=True))
    else:
        if hashlib.sha256(a.baseline.read_bytes()).hexdigest() != a.baseline_sha256:
            raise ValueError("unexpected frozen comparator")
        spec = importlib.util.spec_from_file_location("wazuh_frozen_auth", a.baseline)
        if spec is None or spec.loader is None:
            raise ValueError("unavailable comparator")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        rows = list(history_only(a.directory, module.reported_access_outcome))
        with a.predictions.open("x", encoding="utf-8") as out:
            for row in rows:
                out.write(json.dumps(row, sort_keys=True) + "\n")
