"""Independent row-level recheck of the archived authentication extraction comparison.

Use a checkout containing the XIII candidate (after integration), and a local
copy of the pinned Elastic fixtures. No dataset or credential is fetched.
"""

import argparse
import hashlib
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path


def evaluate(checkout, fixture_dir):
    sys.path.insert(0, str(checkout))
    # Read the actual XII rule constants from the frozen source instead of a
    # copy in the competing evaluation implementation.
    import ast
    import re

    from backend.archived_auth import reported_access_outcome
    from scripts.baselines.omega_xiii_auth_frozen import auth_outcome

    baseline = "757900dbf4c6c4ab808cdf2a596dd2321f047117"
    src = subprocess.check_output(
        [
            "git",
            "-C",
            str(checkout),
            "show",
            baseline + ":backend/omega_xii_security_and_stats.py",
        ],
        text=True,
    )
    patterns = {}
    for node in ast.parse(src).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in {"_SSH_FAIL_RE", "_SSH_ACCEPT_RE"}:
                patterns[name] = re.compile(
                    ast.literal_eval(node.value.args[0]), re.IGNORECASE
                )
    root = checkout / "docs/engineering"
    manifest = json.loads((root / "omega_xiii_auth_fixture_manifest.json").read_text())[
        "files"
    ]
    report = json.loads((root / "TITAN_OMEGA_XIII_AUTH_TRANSFER.json").read_text())
    counts = {name: Counter() for name in ("xii", "xiii", "xiii_revised_exposed")}
    unique, rows = set(), 0
    for filename in sorted(manifest):
        if filename != Path(filename).name:
            raise ValueError("invalid pinned fixture filename")
        raw = (fixture_dir / filename).read_bytes()
        pin = manifest[filename]
        if (
            len(raw) != pin["bytes"]
            or hashlib.sha1(
                b"blob %d\0" % len(raw) + raw, usedforsecurity=False
            ).hexdigest()
            != pin["git_blob"]
        ):
            raise ValueError("local fixture does not match manifest")
        for row in json.loads(raw)["expected"]:
            rows += 1
            body = row.get("message")
            event = row.get("event", {})
            category = event.get("category", [])
            if isinstance(category, str):
                category = [category]
            actual = event.get("outcome")
            if (
                "authentication" not in category
                or actual not in {"failure", "success"}
                or not isinstance(body, str)
                or not body.strip()
            ):
                continue
            unique.add((body, actual))
            old = (
                "failure"
                if patterns["_SSH_FAIL_RE"].search(body)
                else "success"
                if patterns["_SSH_ACCEPT_RE"].search(body)
                else "unclassified"
            )
            frozen = auth_outcome(body)
            for name, pred in {
                "xii": old,
                "xiii": "failure" if frozen == "failure_summary" else frozen,
                "xiii_revised_exposed": reported_access_outcome(body),
            }.items():
                counts[name]["total"] += 1
                counts[name][
                    "correct"
                    if pred == actual
                    else "incorrect"
                    if pred in {"failure", "success"}
                    else "abstain"
                ] += 1
    for name, c in counts.items():
        archived = report["all_eligible"][name]
        if (
            c["abstain"] != archived["abstained"]
            or c["correct"] / c["total"]
            != archived["accuracy_all_rows_including_abstention_as_not_correct"]
        ):
            raise ValueError("independent replay disagrees with published counts")
    return {
        "status": "MATCHED_PROVIDER_AUTH_OUTCOME_EXTRACTION_NOT_COMPROMISE",
        "provided_fixtures": len(manifest),
        "rows_in_provider_fixtures": rows,
        "unique_eligible_body_label_pairs": len(unique),
        "scored": counts,
        "limits": "Frozen candidate lost comparator coverage on initial transfer. Revised results use exposed rows, not independent validation. No enterprise compromise labels.",
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--checkout", type=Path, default=Path(__file__).resolve().parents[1])
    p.add_argument("--fixtures", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    args.output.write_text(
        json.dumps(evaluate(args.checkout.resolve(), args.fixtures), indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
