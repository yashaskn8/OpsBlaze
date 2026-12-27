"""Replay the same XII raw OpenStack VM IDs, plus a normal-only timing comparator."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from sklearn.metrics import average_precision_score

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.evaluation.lifecycle_timing import LifecycleTimingModel
from backend.telemetry_intelligence import (
    _OS_INST_RE,
    _OS_TS_RE,
    _bounded_log_lines,
    parse_raw_openstack_sessions,
    run_openstack_sequence_recovery,
    sanitize_log_line,
)
from scripts.run_omega_xiii_nab import counts, frontier


def parse_events(root):
    events = defaultdict(list)
    total = 0
    for f in sorted(root.glob("*.log")):
        if f.stat().st_size > 256 * 1024**2:
            raise ValueError("oversized archival log")
        for raw in _bounded_log_lines(f):
            m = _OS_INST_RE.search(raw)
            if not m:
                continue
            ts = _OS_TS_RE.search(raw)
            if not ts:
                raise ValueError("missing timestamp on grouped observation")
            t = datetime.fromisoformat(ts.group()).replace(tzinfo=UTC).timestamp()
            key = sanitize_log_line(raw[m.end() :].strip())
            if len(key) > 1024:
                raise ValueError("template exceeds input budget")
            events[m.group(1).lower()].append((t, key or "<empty>"))
            total += 1
            if total > 2_000_000:
                raise ValueError("input exceeds corpus budget")
    for seq in events.values():
        seq.sort(key=lambda e: e[0])
    return events


def main():
    p = argparse.ArgumentParser()
    p.add_argument("raw", type=Path)
    p.add_argument("--baseline-cache", type=Path)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    expected = {
        "anomaly_labels.txt": "92610786e4458ac561c231e1e0df4d427525ae42fd92393ca22228d30fc95303",
        "openstack_abnormal.log": "7ab718fbb2f2b804893955cecf37ad9533cfa0efaf5b03009474d5bb019b6af4",
        "openstack_normal1.log": "4e4d47347bdae198056bb3b0a8a755e1cb0100d6c6a30bbd4058684234769199",
        "openstack_normal2.log": "3c51741dcea1fb0731d1f86588b12587707e7abea01e725ee16c9441b8b68db7",
    }
    files = {path.name: path for path in args.raw.iterdir() if path.is_file()}
    if files.keys() != expected.keys():
        raise ValueError("expected the pinned four OpenStack files")
    hashes = {}
    for name, path in files.items():
        if path.stat().st_size > 256 * 1024**2:
            raise ValueError("oversize archive input")
        with path.open("rb") as handle:
            hashes[name] = hashlib.file_digest(handle, "sha256").hexdigest()
    if hashes != expected:
        raise ValueError("OpenStack archive differs from pinned source")
    if args.baseline_cache:
        old = json.loads(args.baseline_cache.read_text())
        if old["hashes"] != hashes:
            raise ValueError("unbound baseline")
        n, a = old["normal_order"], old["abnormal_order"]
        base = old["result"]
    else:
        nr, ar = parse_raw_openstack_sessions(args.raw)
        base = run_openstack_sequence_recovery(nr, ar)
        n, a = [r["instance_id"] for r in nr], [r["instance_id"] for r in ar]
    if len(n) != 2065 or len(a) != 4:
        raise ValueError("raw archive population differs")
    events = parse_events(args.raw)
    if set(events) != set(n + a):
        raise ValueError("session identity mismatch")
    cut1, cut2 = len(n) // 2, int(0.7 * len(n))
    cut3 = max(1, int(0.3 * len(a)))
    train = n[:cut1]
    val = n[cut1:cut2] + a[:cut3]
    test = n[cut2:] + a[cut3:]
    m = LifecycleTimingModel()
    m.fit([events[k] for k in train])
    validation = np.array([m.scores(events[k]) for k in val])
    vy = np.array([int(k in a) for k in val])
    methods = ["transition_tail", "total_span", "combined"]
    comp = {}
    for i, name in enumerate(methods):
        th, tp, fp, tn, fn = frontier(vy, validation[:, i])
        ok = np.flatnonzero(fp <= 0.005 * (fp + tn))
        f1 = 2 * tp / np.maximum(1, 2 * tp + fp + fn)
        j = ok[np.argmax(f1[ok])]
        comp[name] = {
            "th": float(th[j]),
            "validation_f1": float(f1[j]),
            "validation": counts(vy, validation[:, i] >= th[j]),
        }
    winner = max(methods, key=lambda name: comp[name]["validation_f1"])
    scores = np.array([m.scores(events[k])[methods.index(winner)] for k in test])
    truth = np.array([int(k in a) for k in test])
    pred = scores >= comp[winner]["th"]
    max_train_end = max(events[k][-1][0] for k in train)
    max_val_end = max(events[k][-1][0] for k in val)
    out = {
        "source": "https://github.com/aaron-y-chen/deeplog/tree/0fcb35db66123be4ce37173f49a4f93bdbb8514c/example/data/OpenStack",
        "hashes": hashes,
        "training": "First 50% of XII normal VM IDs only; label-independent event-time/transition fit.",
        "evaluation": "Same file-derived XII population order, not claimed globally chronological; VM-level annotations only.",
        "temporal_audit": {
            "validation_starts_before_latest_training_completion": sum(
                events[k][0][0] < max_train_end for k in val
            ),
            "evaluation_starts_before_latest_validation_completion": sum(
                events[k][0][0] < max_val_end for k in test
            ),
            "interpretation": "Not chronological qualification; historical file order retained solely to pair the original 623 cases.",
        },
        "validation": comp,
        "winner": winner,
        "split_n": [len(train), len(val), len(test)],
        "test_id_sha256": hashlib.sha256("\n".join(test).encode()).hexdigest(),
        "incumbent": base["selected_heldout_metrics"],
        "candidate": counts(truth, pred),
        "candidate_ap": float(average_precision_score(truth, scores)),
        "error_or_positive": [
            {
                "case_id_sha256": hashlib.sha256(k.encode()).hexdigest(),
                "actual": int(y),
                "predicted": int(h),
            }
            for k, y, h in zip(test, truth, pred)
            if y or h
        ],
        "upper_generalization_limit": "Only four true annotated positive VM instances in full corpus, one validation and three exposed evaluation positives. No evidence of adequate unseen positive population.",
        "external_qualification": False,
        "promotion_eligible": False,
    }
    args.out.write_text(json.dumps(out, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
