"""Offline scoring against independently supplied monitoring triage labels."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re

DECISIONS = ("REVIEW_FIRING", "REVIEW_METRICS", "REVIEW_PENDING", "INSUFFICIENT_TELEMETRY", "NO_ACTIVE_ALERTS", "ABSTAIN")
STATUSES = ("COMPLETED", "FAILED_CLOSED", "TURN_LIMIT")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
MAX_BYTES = 8 * 1024 * 1024
MAX_CASES = 10000


def canonical_digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def valid_digest(value):
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


def evaluate(oracle, reports, expected_oracle_digest):
    """Match every report to one frozen label. Never infer labels from model output."""
    if not valid_digest(expected_oracle_digest) or canonical_digest(oracle) != expected_oracle_digest:
        raise ValueError("oracle digest mismatch")
    if not isinstance(oracle, list) or not 1 <= len(oracle) <= MAX_CASES:
        raise ValueError("invalid oracle size")
    labels = {}
    for row in oracle:
        if not isinstance(row, dict) or set(row) != {"snapshot_sha256", "expected"}:
            raise ValueError("invalid oracle record")
        key = row["snapshot_sha256"]
        if not valid_digest(key) or key in labels or row["expected"] not in DECISIONS[:-1]:
            raise ValueError("invalid or duplicate oracle case")
        labels[key] = row["expected"]
    if not isinstance(reports, list) or len(reports) != len(labels):
        raise ValueError("incomplete or excessive evaluation trials")
    seen = set()
    models = set()
    totals = Counter(labels.values())
    correct = Counter()
    baseline_correct = Counter()
    counts = Counter()
    for row in reports:
        if (not isinstance(row, dict) or type(row.get("schema_version")) is not int or row["schema_version"] != 1
                or row.get("scope") != "READ_ONLY_OPERATOR_TRIAGE"):
            raise ValueError("invalid triage report schema")
        key, status, decision, reference, model = (row.get(field) for field in (
            "snapshot_sha256", "status", "decision", "reference_decision", "model"))
        if (not valid_digest(key) or key not in labels or key in seen or status not in STATUSES
                or decision not in DECISIONS or reference not in DECISIONS[:-1]
                or not isinstance(model, str) or not 1 <= len(model) <= 128
                or any(c.isspace() or not c.isprintable() for c in model)):
            raise ValueError("invalid, unknown or duplicate evaluation trial")
        agreement = row.get("reference_agreement")
        if status == "COMPLETED":
            if type(agreement) is not bool or agreement != (decision == reference):
                raise ValueError("invalid reported reference agreement")
        elif decision != "ABSTAIN" or agreement is not None:
            raise ValueError("failed run cannot claim a decision")
        seen.add(key)
        models.add(model)
        expected = labels[key]
        candidate_ok = status == "COMPLETED" and decision == expected
        baseline_ok = reference == expected
        correct[expected] += candidate_ok
        baseline_correct[expected] += baseline_ok
        counts["answered"] += status == "COMPLETED" and decision != "ABSTAIN"
        counts["failed"] += status != "COMPLETED"
        counts["abstained"] += decision == "ABSTAIN"
        counts["false_no_alerts"] += status == "COMPLETED" and decision == "NO_ACTIVE_ALERTS" and expected != decision
        counts["reference_false_no_alerts"] += reference == "NO_ACTIVE_ALERTS" and expected != reference
        counts["candidate_only_correct"] += candidate_ok and not baseline_ok
        counts["reference_only_correct"] += baseline_ok and not candidate_ok
    if len(models) != 1:
        raise ValueError("one model per evaluation required")
    n = len(labels)
    hits = sum(correct.values())
    return {"scope": "OFFLINE_TRIAGE_LABEL_AGREEMENT", "promotion_eligible": False,
            "oracle_sha256": expected_oracle_digest, "reports_sha256": canonical_digest(reports),
            "model": next(iter(models)), "cases": n, "correct": hits, "accuracy": hits / n,
            "reported_reference_accuracy": sum(baseline_correct.values()) / n,
            "coverage": counts["answered"] / n,
            "selective_accuracy": hits / counts["answered"] if counts["answered"] else None,
            "counts": {name: counts[name] for name in ("answered", "failed", "abstained", "false_no_alerts",
                       "reference_false_no_alerts", "candidate_only_correct", "reference_only_correct")},
            "by_expected": {label: {"support": total, "correct": correct[label],
                            "reported_reference_correct": baseline_correct[label]} for label, total in sorted(totals.items())}}


def unique_pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def read_json(path):
    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("evaluation input exceeds size bound")
    return json.loads(raw, object_pairs_hook=unique_pairs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--oracle", required=True)
    parser.add_argument("--oracle-sha256", required=True)
    parser.add_argument("--reports", required=True)
    args = parser.parse_args()
    try:
        result = evaluate(read_json(args.oracle), read_json(args.reports), args.oracle_sha256)
    except (ValueError, TypeError, OverflowError, RecursionError, OSError):
        print(json.dumps({"state": "INVALID", "promotion_eligible": False}))
        return 2
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
