"""Summarize actual confidence values, not probability calibration or new cases."""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from statistics import median

from backend.agentic_defense import AgenticDefenseControlPlane
from scripts.qualify_genesis_collective import CUTOFF, native_events


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("projections", type=Path)
    ap.add_argument("audit", type=Path)
    args = ap.parse_args()
    inputs = [json.loads(p.read_bytes()) for p in sorted(args.projections.glob("*.json"))]
    rows = [r for r in inputs if r["split"] == "held"]
    if len(rows) != 36:
        raise ValueError("expected full paired-case window roster")
    plane = AgenticDefenseControlPlane()
    seen = defaultdict(lambda: defaultdict(list))
    for row in rows:
        out = plane.investigate(tenant="genesis-lab", until=CUTOFF, include_extended_agents=True,
                                events=[e for family in row["records"].values() for e in native_events(family)])
        if out["effect_authorized"]:
            raise RuntimeError("unexpected effect authority")
        for role, rec in out["agent_outputs"].items():
            seen[role][rec["execution_status"]].append(rec["confidence"])
    audit = json.loads(args.audit.read_bytes())
    for role, statuses in seen.items():
        audit["role_audit"][role]["observed_native_confidence_by_status"] = {
            status:{"n":len(v), "min":min(v), "median":median(v), "max":max(v)}
            for status,v in statuses.items()
        }
    audit["confidence_measurement"] = ("36 additional nominal read-only invocations of the same 36 corrected held windows "
                                       "solely to observe role confidence; not additional evaluation cases. "
                                       "Detection reliability is not the native role confidence field.")
    args.audit.write_text(json.dumps(audit, indent=2, sort_keys=True)+"\n")


if __name__ == "__main__":
    main()
