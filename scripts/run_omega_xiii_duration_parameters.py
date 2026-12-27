"""Normal-only calibration of observable lifecycle durations and transition lags.

No log key, particular template, source filename, calendar time, or VM identity
is used as a predictor; identifiers only preserve the historical grouping.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from sklearn.metrics import average_precision_score

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.evaluation.calibration_boundary import above_normal_max
from backend.evaluation.lifecycle_timing import LifecycleTimingModel
from backend.telemetry_intelligence import (
    _OS_INST_RE,
    _bounded_log_lines,
    parse_raw_openstack_sessions,
    sanitize_log_line,
)
from scripts.run_omega_xiii_nab import counts
from scripts.run_omega_xiii_openstack_timing import parse_events

DURATION = re.compile(
    r"\b(?:took|elapsed(?:\s+time)?\s*[:=]?|duration\s*[:=]|time\s*[:=])\s*(\d{1,8}(?:\.\d{1,12})?)\s*(milliseconds?|ms|microseconds?|us|seconds?|secs?|s)?\b",
    re.IGNORECASE,
)


def parameters(raw):
    out = defaultdict(list)
    total = 0
    for f in sorted(raw.glob("*.log")):
        for text in _bounded_log_lines(f):
            vm = _OS_INST_RE.search(text)
            if not vm:
                continue
            payload = text[vm.end() :].strip()
            matches = list(DURATION.finditer(payload))
            if not matches:
                continue
            template = sanitize_log_line(DURATION.sub("<DURATION>", payload))
            for m in matches:
                t = float(m[1])
                u = (m[2] or "seconds").lower()
                t /= (
                    1e6
                    if u == "us" or u.startswith("micro")
                    else 1e3
                    if u == "ms" or u.startswith("milli")
                    else 1
                )
                if not math.isfinite(t) or t > 86400 * 365:
                    raise ValueError("duration out of bounds")
                out[vm.group(1).lower()].append((template, math.log1p(t)))
                total += 1
                if total > 2_000_000:
                    raise ValueError("corpus limit exceeded")
    return out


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
                raise ValueError("source hash mismatch")
    normal, abnormal = parse_raw_openstack_sessions(a.raw)
    ns = [r["instance_id"] for r in normal]
    pos = [r["instance_id"] for r in abnormal]
    train = ns[: len(ns) // 2]
    normals = ns[len(ns) // 2 : int(0.7 * len(ns))]
    val = normals + pos[:1]
    test = ns[int(0.7 * len(ns)) :] + pos[1:]
    if hashlib.sha256("\n".join(test).encode()).hexdigest() != prior["test_id_sha256"]:
        raise ValueError("population mismatch")
    events = parse_events(a.raw)
    params = parameters(a.raw)
    instances = defaultdict(list)
    for k in train:
        for t, d in params[k]:
            instances[t].append(d)
    normal_params = {}
    for key, values in instances.items():
        if len(values) >= 6:
            med = np.median(values)
            mad = np.median(abs(np.asarray(values) - med))
            normal_params[key] = (med, max(0.025, mad * 1.4826))
    m = LifecycleTimingModel()
    m.fit([events[k] for k in train])

    def raw_scores(k):
        timing = m.scores(events[k])[0]
        z = [
            max(0, min(50, (d - normal_params[t][0]) / normal_params[t][1]))
            for t, d in params[k]
            if t in normal_params
        ]
        z.sort(reverse=True)
        param = z[0] if z else 0.0
        return [timing, param, max(timing, param)]

    v = np.asarray([raw_scores(k) for k in val])
    vy = np.asarray([int(k in pos) for k in val])
    profile = {}
    for i, name in enumerate(
        ("transition_timing", "typed_duration", "either_evidence")
    ):
        cut = above_normal_max(v[vy == 0, i])
        profile[name] = {
            "index": i,
            "threshold": cut,
            "validation": counts(vy, v[:, i] >= cut),
            "validation_ap": float(average_precision_score(vy, v[:, i])),
        }
    # Normal-only thresholds are not set to the one validation positive's score.
    # Choose among modalities using validation alone; fixed order on ties
    # favors the simpler original timing score rather than two branches.
    selected = max(
        profile,
        key=lambda k: (profile[k]["validation"]["f1"], profile[k]["validation_ap"]),
    )
    scores = np.asarray([raw_scores(k) for k in test])[:, profile[selected]["index"]]
    y = np.asarray([int(k in pos) for k in test])
    pred = scores >= profile[selected]["threshold"]
    out = {
        "source_hashes": prior["hashes"],
        "population_hash": prior["test_id_sha256"],
        "method": "Per-template normal duration median/MAD and observed transition timing. Median/MAD use only normal development VMs. The publication motivated numeric parameters; no benchmark-specific template identifiers selected.",
        "source_publication": "https://www.flux.utah.edu/paper/du-ccs17/paper.pdf",
        "training_vms": len(train),
        "validation_normal_vms": len(normals),
        "parameter_coverage": {
            "training_vms_with_measured_duration": sum(bool(params[k]) for k in train),
            "training_supported_templates": len(normal_params),
            "test_vms_with_measured_duration": sum(bool(params[k]) for k in test),
        },
        "threshold_policy": "Smallest representable threshold above the max normal calibration score (0 observed calibration FP). This does not promise 0 FPR on new data, especially with temporal shifts.",
        "validation": profile,
        "chosen": selected,
        "candidate": counts(y, pred),
        "candidate_ap": float(average_precision_score(y, scores)),
        "prior_timing": prior["candidate"],
        "original_incumbent": prior["incumbent"],
        "split_note": "All four true fault VMs occur before normal training. Three exposed evaluation positives are insufficient for generalization.",
        "promotion_eligible": False,
    }
    a.out.write_text(json.dumps(out, indent=2, allow_nan=False) + "\n")
    print(selected, out["candidate"], out["candidate_ap"], flush=True)


if __name__ == "__main__":
    main()
