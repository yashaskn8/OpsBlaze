"""Offline SMD cohort admission against supplied earlier, adjudicated result files.

Exit 1 on known unit reuse or an unresolved label collision, 2 on invalid
receipts, 0 only on no match in the supplied priors. Never proves global novelty.
Reads manifests, not labels or model predictions; no network or model fitting.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate manifest key: {key}")
        out[key] = value
    return out


def _read(path):
    with path.open("rb") as f:
        data = f.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        raise ValueError("manifest exceeds file budget")
    return json.loads(data, object_pairs_hook=_unique), hashlib.sha256(data).hexdigest()


def _validated(roster, pairs):
    if not isinstance(roster, list) or not roster or any(
        not isinstance(key, str) or not key or len(key) > 256 for key in roster
    ) or len(roster) != len(set(roster)):
        raise ValueError("invalid or repeated cohort identity")
    labels: dict[str, str] = {}
    for machine, digest in pairs:
        if machine in labels or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("duplicate label record or invalid content digest")
        labels[machine] = digest
    if set(roster) != labels.keys():
        raise ValueError("cohort roster differs from test-label roster")
    return labels


def _historical(data):
    if not isinstance(data["machines"], dict):
        raise ValueError("historical result lacks machine adjudications")
    if "label_sha256" in data:
        pairs = data["label_sha256"].items()
    else:
        pairs = ((key.removeprefix("test_label/"), digest) for key, digest in data["sha256"].items()
                 if key.startswith("test_label/"))
    return _validated(list(data["machines"]), pairs)


def audit(provenance: Path, cohort_key: str, priors: list[Path]) -> dict[str, Any]:
    if not priors:
        raise ValueError("at least one historical adjudication required")
    source, candidate_sha = _read(provenance)
    cohort = source[cohort_key]
    candidate = _validated(cohort["machines"], (
        (row["machine"], row["sha256"]) for row in cohort["files"] if row["role"] == "test_label"
    ))
    by_machine = defaultdict(set)
    by_label = defaultdict(set)
    fingerprints = {}
    for path in priors:
        if path.name in fingerprints:
            raise ValueError("duplicate or ambiguous historical receipt name")
        data, fingerprints[path.name] = _read(path)
        for machine, digest in _historical(data).items():
            record = (path.name, machine, digest)
            by_machine[machine].add(record)
            by_label[digest].add(record)
    rows = []
    for machine, digest in sorted(candidate.items()):
        matches = []
        for receipt, prior_machine, prior_digest in sorted(by_machine[machine] | by_label[digest]):
            if prior_machine == machine and prior_digest == digest:
                reason = "same_unit_and_label"
            elif prior_machine == machine:
                reason = "previous_unit_different_label"
            else:
                # Labels alone (e.g. all-negative runs) do not establish sample identity.
                reason = "label_collision_review_required"
            matches.append({"prior_receipt": receipt, "prior_machine": prior_machine,
                            "prior_label_sha256": prior_digest, "reason": reason})
        rows.append({"machine": machine, "label_sha256": digest, "matches": matches})
    blocked = sum(bool(row["matches"]) for row in rows)
    return {
        "cohort": cohort_key, "original_exposure_claim": cohort.get("exposure_status"),
        "candidate_provenance_sha256": candidate_sha, "historical_receipts_sha256": fingerprints,
        "units": len(rows), "units_with_matches": blocked,
        "units_with_same_id_and_label": sum(any(m["reason"] == "same_unit_and_label" for m in row["matches"])
                                             for row in rows),
        "exposure_gate": "BLOCKED" if blocked else "NO_OVERLAP_IN_SUPPLIED_RECEIPTS",
        "limits": "Not a complete global exposure inventory; no-match cannot establish blinded evaluation.",
        "rows": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("provenance", type=Path)
    parser.add_argument("cohort_key")
    parser.add_argument("prior", type=Path, nargs="+")
    args = parser.parse_args()
    try:
        result = audit(args.provenance, args.cohort_key, args.prior)
    except (AttributeError, KeyError, TypeError, OSError, ValueError) as exc:
        parser.exit(2, f"Invalid exposure receipt: {exc}\n")
    print(json.dumps(result, sort_keys=True, indent=2))
    return int(result["exposure_gate"] == "BLOCKED")


if __name__ == "__main__":
    raise SystemExit(main())
