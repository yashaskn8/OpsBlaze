"""Paired normal-reference OpenStack experiment; never train on fault-run membership."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
from sklearn.metrics import average_precision_score

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.evaluation.lifecycle_profile import LifecycleReferences
from backend.telemetry_intelligence import parse_raw_openstack_sessions
from scripts.run_omega_xiii_nab import counts, frontier
from scripts.run_omega_xiii_openstack_timing import parse_events


def main():
    p = argparse.ArgumentParser()
    p.add_argument("raw", type=Path)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    prior = json.loads(
        (
            ROOT / "docs/engineering/TITAN_OMEGA_XIII_OPENSTACK_TIMING_REPLAY.json"
        ).read_text()
    )
    for k, h in prior["hashes"].items():
        with (a.raw / k).open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != h:
                raise ValueError("OpenStack source differs")
    normal, abnormal = parse_raw_openstack_sessions(a.raw)
    n = [r["instance_id"] for r in normal]
    pos = [r["instance_id"] for r in abnormal]
    events = parse_events(a.raw)
    train = n[: len(n) // 2]
    val = n[len(n) // 2 : int(0.7 * len(n))] + pos[:1]
    test = n[int(0.7 * len(n)) :] + pos[1:]
    if hashlib.sha256("\n".join(test).encode()).hexdigest() != prior["test_id_sha256"]:
        raise ValueError("not identical paired cases")
    clf = LifecycleReferences()
    clf.fit([events[k] for k in train])
    val_scores = clf.scores([events[k] for k in val])
    y = np.array([int(k in pos) for k in val])
    choices = []
    for i, name in enumerate(
        ("nearest_normal", "median_5_normal", "unseen_and_timing")
    ):
        th, tp, fp, _tn, fn = frontier(y, val_scores[:, i])
        candidates = np.flatnonzero(fp == 0)  # strict no false positives on validation
        f1 = 2 * tp / np.maximum(1, 2 * tp + fp + fn)
        j = candidates[np.argmax(f1[candidates])]
        choices.append(
            {
                "method": name,
                "column": i,
                "threshold": th[j],
                "validation": counts(y, val_scores[:, i] >= th[j]),
                "ap": float(average_precision_score(y, val_scores[:, i])),
            }
        )
    pick = max(choices, key=lambda c: (c["validation"]["f1"], c["ap"]))
    sc = clf.scores([events[k] for k in test])[:, pick["column"]]
    truth = np.array([int(k in pos) for k in test])
    decision = sc >= pick["threshold"]
    result = {
        "source_hashes": prior["hashes"],
        "test_id_sha256": prior["test_id_sha256"],
        "method": "Exact normal development trajectory and transition-timing signature k-nearest references; no test labels used in fit/threshold/model selection.",
        "selection": "Require zero validation FP, maximize validation F1, break ties with validation average precision. Only one positive for validation.",
        "validation": choices,
        "chosen": pick["method"],
        "candidate": counts(truth, decision),
        "candidate_ap": float(average_precision_score(truth, sc)),
        "prior_incumbent": prior["incumbent"],
        "prior_timing_candidate": prior["candidate"],
        "temporal_audit": prior["temporal_audit"],
        "positive_before_training": sum(
            events[k][-1][0] < min(events[j][0][0] for j in train) for k in pos
        ),
        "qualification": "Three exposed test positives; not a forward-time or adequately independently labeled population.",
        "promotion_eligible": False,
    }
    a.out.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    print(result["candidate"], result["candidate_ap"], flush=True)


if __name__ == "__main__":
    main()
