"""Validate optional request trace receipts against the pre-run file manifest."""

import argparse
import json
import re
from pathlib import Path


def verify_receipts(case_ids, manifest_lines, predictions):
    """Return the number of complete trace receipts verified."""
    expected = {}
    for line in manifest_lines:
        match = re.fullmatch(r"([0-9a-f]{64})  cases/([a-z0-9-]{1,80})/traces\.csv", line)
        if match is None or match[2] in expected:
            raise ValueError("Invalid or duplicate frozen trace path")
        expected[match[2]] = match[1]
    ids = set(case_ids)
    if len(ids) != len(case_ids) or expected.keys() != ids:
        raise ValueError("Frozen trace manifest does not match task cases")

    seen = set()
    verified = 0
    for row in predictions:
        cid = row["case_id"]
        if cid in seen or cid not in ids:
            raise ValueError("Duplicate or unrelated trace receipt")
        seen.add(cid)
        reason = json.loads(row["reasoning"])
        diagnostics = reason.get("trace_request_diagnostics", {})
        if reason.get("trace_request_input_state") == "complete":
            if diagnostics.get("input_sha256") != expected[cid]:
                raise ValueError(f"Complete trace receipt does not match frozen input: {cid}")
            verified += 1
        elif "input_sha256" in diagnostics:
            raise ValueError(f"Unexpected full trace receipt for incomplete input: {cid}")
    if seen != ids:
        raise ValueError("Missing trace receipt cases")
    return verified


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("frozen_hashes", type=Path)
    parser.add_argument("predictions", type=Path)
    args = parser.parse_args()
    try:
        case_ids = json.loads(args.manifest.read_text(encoding="utf-8"))["case_ids"]
        manifest_lines = args.frozen_hashes.read_text(encoding="utf-8").splitlines()
        with args.predictions.open(encoding="utf-8") as predictions:
            verified = verify_receipts(case_ids, manifest_lines, map(json.loads, predictions))
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise SystemExit(str(exc)) from None
    print(json.dumps({"verified_complete_trace_receipts": verified}))


if __name__ == "__main__":
    main()
