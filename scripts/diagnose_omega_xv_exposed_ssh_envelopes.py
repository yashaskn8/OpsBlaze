"""EXPOSED root-cause replay, not a protected benchmark or promotion result.

Reuses the exact Wazuh roster whose first identical parser result has already
been adjudicated. New normalization is applied equally to old/new credential
parsers to isolate input representation from outcome vocabulary.
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import importlib.util
import json
from pathlib import Path

from backend.archived_auth import access_evidence_kind, reported_access_outcome
from backend.archived_ssh_envelope import extract_archived_ssh_message
from scripts.qualify_omega_xv_wazuh_auth import fixtures, grade

PINNED_INCUMBENT = "c86359025fc13a6c45bca08c44f0e44a46423ac2894628673f78085098c7607d"


def exposed(directory, baseline):
    rows = []
    envelopes = Counter()
    for filename, ordinal, record in fixtures(directory):
        log = record.get("log")
        extracted = extract_archived_ssh_message(log)
        envelope = extracted.envelope if extracted else "unsupported"
        envelopes[envelope] += 1
        body = extracted.body if extracted else ""
        rows.append(
            {
                "filename": filename,
                "ordinal": ordinal,
                "baseline": baseline(body),
                "candidate": reported_access_outcome(body),
                "kind": access_evidence_kind(body),
                "log_present": log is not None,
            }
        )
    outcome = grade(directory, rows)
    outcome.update(
        {
            "evaluation_status": "EXPOSED ROOT-CAUSE DIAGNOSTIC ONLY",
            "first_frozen_result_preserved": True,
            "qualified_generalization_gain": False,
            "envelope_formats": dict(envelopes),
            "promotion_eligible": False,
            "effect_authorized": False,
        }
    )
    return outcome


if __name__ == "__main__":
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    args = parser.parse_args()
    if hashlib.sha256(args.baseline.read_bytes()).hexdigest() != PINNED_INCUMBENT:
        raise ValueError("unexpected frozen comparator")
    spec = importlib.util.spec_from_file_location("wazuh_diagnostic_old", args.baseline)
    if spec is None or spec.loader is None:
        raise ValueError("missing frozen comparator")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    print(
        json.dumps(
            exposed(args.directory, module.reported_access_outcome), sort_keys=True
        )
    )
