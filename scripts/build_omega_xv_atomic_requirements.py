"""Create a lossless, line-addressed Omega XV requirement intake ledger.

The intake is not completion evidence. Subsequent adjudication must preserve all
rows, including unsatisfied requirements and context, and attach exact evidence.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

BASELINE = "7d1e950f3bfcc6b3f8ba281b72876cfacef26a6e"
SECTION_OWNERS = {
    1: ["root", "W6"],
    2: ["W1", "W3", "W6"],
    3: ["W1", "W2", "W3", "W4", "W5", "W6"],
    4: ["root", "W6"],
    5: ["W1", "W3"],
    6: ["W1", "W6"],
    7: ["W3", "W1"],
    8: ["W1", "W3", "W6"],
    9: ["W1", "W6"],
    10: ["W2", "W4"],
    11: ["W6", "W1"],
    12: ["W3", "W6"],
    13: ["W5", "W1", "W3"],
    14: ["W5", "W6"],
    15: ["W1", "W5", "W6"],
    16: ["W5", "W6"],
    17: ["W1", "W2", "W3", "W4", "W5", "W6"],
    18: ["W5", "W6"],
    19: ["W2", "W4", "W6"],
    20: ["W6", "root"],
    21: ["W1", "W3", "W6"],
    22: ["W6"],
    23: ["W1", "W2", "W3", "W4", "W5", "W6"],
    24: ["root", "W6"],
    25: ["root", "W6"],
    26: ["W5", "W6"],
    27: ["root", "W6"],
    28: ["root", "W1", "W2", "W3", "W4", "W5", "W6"],
}
ARTIFACT_OWNERS = {
    "AGENT_COLLABORATION_MATRIX": ["W1", "W3"],
    "COLLECTIVE_INTELLIGENCE_EVALUATION": ["W6", "W1"],
    "AGENT_DEPENDENCY_GRAPH": ["W1", "W3"],
    "COMMON_MODE_FAILURE_ANALYSIS": ["W1", "W5"],
    "FAILURE_MODE_ANALYSIS": ["W5", "W6"],
    "INDIVIDUAL_AGENT_QUALIFICATION": ["W3", "W6"],
    "JOINT_ABLATION": ["W6", "W3"],
    "EVIDENCE_FUSION_COMPARISON": ["W1", "W6"],
    "DISAGREEMENT_QUALIFICATION": ["W1", "W6"],
    "GRACEFUL_DEGRADATION": ["W1", "W3", "W6"],
    "INTELLIGENCE_BOTTLENECKS": ["W2", "W4"],
    "ACCURACY_COMPARISON": ["W2", "W4", "W6"],
    "NATIVE_RELIABILITY": ["W5", "W6"],
    "CODE_QUALITY_REPORT": ["W5", "W6"],
    "DEFENSIVE_SCAN": ["W5", "W6"],
    "REMEDIATION_LEDGER": ["W5", "W6"],
    "POST_REMEDIATION_RESCAN": ["W5", "W6"],
    "CUMULATIVE_REGRESSION": ["W6"],
    "ATOMIC_REQUIREMENTS": ["root", "W6"],
    "EVIDENCE_MANIFEST": ["root", "W6"],
    "FINAL_REPORT": ["root", "W6"],
}


def intake(raw: bytes) -> dict:
    lines = raw.decode("utf-8").splitlines()
    sec = 0
    sub = ""
    worker = None
    rows = []
    for i, original in enumerate(lines, 1):
        s = original.strip()
        if not s:
            continue
        section = re.match(r"^##\s+(\d+)\.", s)
        if section:
            sec, sub, worker = int(section[1]), "", None
        elif s.startswith("## FINAL ABSOLUTE"):
            sec, sub, worker = 28, "", None
        elif s.startswith("### "):
            sub = s[4:]
            match = re.match(r"WORKER\s+(\d)", sub)
            worker = f"W{match[1]}" if match else None
        assigned = (
            [worker] if sec == 4 and worker else SECTION_OWNERS.get(sec, ["root"])
        )
        if sec == 7:
            if sub.startswith("Component 19"):
                assigned = ["W5", "W3", "W1"]
            elif any(sub.startswith(f"Agent {r:02}") for r in (8, 10)):
                assigned = ["W3", "W2" if sub.startswith("Agent 08") else "W4", "W1"]
            elif any(sub.startswith(f"Agent {r:02}") for r in (1, 5, 7, 13)):
                assigned = ["W3", "W4", "W1"]
        if (
            sec == 19
            and s.startswith("|")
            and not s.startswith("| Metric")
            and not re.match(r"^\|[- :|]+\|$", s)
        ):
            if "Forecast" in s:
                assigned = ["W4", "W6"]
            elif any(
                v in s
                for v in (
                    "Collective intelligence",
                    "Evidence verification",
                    "Runtime responsibility",
                )
            ):
                assigned = ["W1", "W3", "W6"]
            elif any(
                v in s
                for v in ("critical local", "Unauthorized effects", "Cross-tenant")
            ):
                assigned = ["W5", "W6"]
        artifact = re.search(r"TITAN_OMEGA_XV_([A-Z_]+)\.(json|md)", s)
        if sec == 25 and artifact:
            assigned = ARTIFACT_OWNERS[artifact[1]]
        context = (
            s.startswith(
                ("#", "| Metric | Required research objective", "https://github.com/")
            )
            or s == "---"
            or bool(re.match(r"^\|[- :|]+\|$", s))
            or s == "Repository:"
        )
        rows.append(
            {
                "requirement_id": f"XV-L{i:04}",
                "original_line": i,
                "section": sec,
                "subsection": sub or None,
                "original_requirement": original,
                "record_kind": "context" if context else "requirement",
                "assigned_worker": assigned,
                "baseline": {"published_main": BASELINE, "claim": None},
                "implementation": None,
                "source_location": [],
                "actual_command": [],
                "test_evidence": [],
                "measured_result": None,
                "reviewer": None,
                "remaining_limitation": "Not yet independently adjudicated in this brief."
                if not context
                else None,
                "final_disposition": "open" if not context else "context_not_scored",
            }
        )
    if len(rows) != sum(bool(l.strip()) for l in lines):
        raise RuntimeError("Lossless source-line coverage failed")
    return {
        "schema": 1,
        "brief_sha256": hashlib.sha256(raw).hexdigest(),
        "logical_lines": len(lines),
        "nonblank_records": len(rows),
        "requirement_denominator": sum(r["record_kind"] == "requirement" for r in rows),
        "context_records": sum(r["record_kind"] == "context" for r in rows),
        "baseline_commit": BASELINE,
        "intake_only": True,
        "disposition_policy": "Every nonblank original line survives. Context rows not scored; conservatively retained directive introductions are not silently dropped. Only reproducible independently reviewed evidence can change an open disposition. Nested qualifications and compound constraints must all be satisfied before closing a row.",
        "prior_evidence_not_auto_credit": [
            "docs/engineering/OMEGA_XV_FINAL_SOURCE_GATE.md",
            "docs/engineering/OMEGA_XV_FROZEN_AFFECTED_FIRST_PASS.json",
            "docs/engineering/OMEGA_XIV_ONGOING_CUMULATIVE_CHECKPOINT.json",
            "docs/engineering/OMEGA_XIV_CURRENT_DASHBOARD.md",
        ],
        "records": rows,
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("brief", type=Path)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    ledger = intake(args.brief.read_bytes())
    records = ledger.pop("records")
    header = json.dumps(ledger, indent=2, ensure_ascii=False).removesuffix("\n}")
    body = ",\n".join(
        "    " + json.dumps(row, ensure_ascii=False, separators=(",", ":"))
        for row in records
    )
    args.output.write_text(
        header + ',\n  "records": [\n' + body + "\n  ]\n}\n", encoding="utf-8"
    )
    print(
        f"{ledger['requirement_denominator']} requirement rows, {ledger['context_records']} context rows, {ledger['logical_lines']} original lines"
    )


if __name__ == "__main__":
    main()
