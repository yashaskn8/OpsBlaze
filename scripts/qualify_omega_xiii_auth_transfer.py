"""One-shot frozen transfer on external provider-authored auth pipeline fixtures."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from backend.archived_auth import reported_access_outcome
from scripts.baselines.omega_xiii_auth_frozen import auth_outcome
from scripts.qualify_omega_xiii_defense import LEGACY

PARSER_SHA = "31af2620a4bb57eba6561e42cbfcd8c1a3a1ad45eb7b1c09b73794d80df4d51a"
ROOT = Path(__file__).resolve().parents[1]


def classify(row, method):
    msg = row["message"]
    if method == "xiii_revised":
        return reported_access_outcome(msg)
    if method == "xiii":
        verdict = auth_outcome(msg)
        return "failure" if verdict == "failure_summary" else verdict
    if LEGACY.search(msg):
        return "failure"
    import re

    return (
        "success"
        if re.search(r"Accepted (?:password|publickey)", msg, re.IGNORECASE)
        else "unclassified"
    )


def evaluate(directory):
    if (
        hashlib.sha256(
            (ROOT / "scripts/baselines/omega_xiii_auth_frozen.py").read_bytes()
        ).hexdigest()
        != PARSER_SHA
    ):
        raise ValueError("frozen parser changed; do not reuse transfer results")
    manifest = json.loads(
        (ROOT / "docs/engineering/omega_xiii_auth_fixture_manifest.json").read_text()
    )
    counts = Counter()
    cases = []
    unique = set()
    dups = 0
    for name, pin in manifest["files"].items():
        b = (directory / name).read_bytes()
        if (
            len(b) != pin["bytes"]
            or hashlib.sha1(
                b"blob " + str(len(b)).encode() + b"\0" + b, usedforsecurity=False
            ).hexdigest()
            != pin["git_blob"]
        ):
            raise ValueError("fixture digest mismatch")
        for i, row in enumerate(json.loads(b)["expected"]):
            e = row.get("event", {})
            cat = e.get("category", [])
            counts["provider_records"] += 1
            if "authentication" not in ([cat] if isinstance(cat, str) else cat):
                counts["not_authentication_category"] += 1
                continue
            if e.get("outcome") not in {"success", "failure"}:
                counts["no_binary_outcome"] += 1
                continue
            if not isinstance(row.get("message"), str) or not row["message"].strip():
                counts["no_message_body"] += 1
                continue
            key = (row["message"], e["outcome"])
            new = key not in unique
            unique.add(key)
            dups += int(not new)
            cases.append(
                (
                    name,
                    i,
                    new,
                    e["outcome"],
                    classify(row, "xii"),
                    classify(row, "xiii"),
                    classify(row, "xiii_revised"),
                )
            )

    def scored(records, column):
        confusion = Counter((r[3], r[column]) for r in records)
        errors = [
            {"file": r[0], "index": r[1], "expected": r[3], "predicted": r[column]}
            for r in records
            if r[3] != r[column]
        ]
        n = len(records)
        abstain = sum(v for (_, out), v in confusion.items() if out == "unclassified")
        correct = n - len(errors)
        return {
            "n": n,
            "matched": correct,
            "abstained": abstain,
            "coverage": (n - abstain) / n if n else None,
            "accuracy_all_rows_including_abstention_as_not_correct": correct / n
            if n
            else None,
            "accuracy_when_decided": correct / (n - abstain) if n > abstain else None,
            "counts": {f"{a}->{b}": c for (a, b), c in sorted(confusion.items())},
            "all_missed_or_abstained": errors,
        }

    return {
        "frozen_parser_sha256": PARSER_SHA,
        "frozen_before_fixture_access": True,
        "parser_freeze_revision": "392d1d09d022862a5020ac0a89da0c73af7708bb",
        "source": manifest["repository"]
        + "/tree/"
        + manifest["reference"]
        + "/"
        + manifest["path"],
        "producer_fixture_semantics": "https://github.com/elastic/elastic-package/blob/main/docs/howto/pipeline_testing.md",
        "license": "Upstream Elastic License 2.0 by default unless otherwise noted. Expected JSON read locally only; no raw records redistributed.",
        "admission": "All producer-labeled authentication success/failure rows with nonempty message in every -expected.json file; frozen before downloading fixtures. Preserve all exclusions, abstentions and matched pairs.",
        "counts": dict(counts),
        "qualified_rows": len(cases),
        "qualified_unique_body_label_pairs": len(unique),
        "duplicates": dups,
        "all_eligible": {
            s: scored(cases, i)
            for s, i in (("xii", 4), ("xiii", 5), ("xiii_revised_exposed", 6))
        },
        "deduplicated": {
            s: scored([r for r in cases if r[2]], i)
            for s, i in (("xii", 4), ("xiii", 5), ("xiii_revised_exposed", 6))
        },
        "revised_candidate_status": "EXPOSED after diagnosis. New policy-denial extractor separates denied account access from explicit failed credential messages, with no promotion authority. This is not a new hidden evaluation.",
        "limit": "Producer-generated integration test expectations; not real enterprise compromise labels or protected external production acceptance. Syntax and semantics can differ by OS/service. Do not tune on this result and call it unseen.",
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--input-dir", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    a = ap.parse_args()
    a.output.write_text(
        json.dumps(evaluate(a.input_dir), indent=2, sort_keys=True) + "\n"
    )
