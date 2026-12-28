"""Additional point-block uncertainty and same-event delay diagnostics for locked PSM."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np


def summarize(initial, manifest, payload, labels):
    report = json.loads(initial.read_text())
    meta = json.loads(manifest.read_text())
    if (
        hashlib.sha256(manifest.read_bytes()).hexdigest()
        != report["prediction_manifest_sha256"]
    ):
        raise ValueError("manifest mismatch")
    if (
        hashlib.sha256(payload.read_bytes()).hexdigest()
        != meta["cases"]["psm01"]["prediction_sha256"]
    ):
        raise ValueError("payload mismatch")
    if (
        hashlib.sha256(labels.read_bytes()).hexdigest()
        != report["label_sha256"]["psm01"]
    ):
        raise ValueError("label mismatch")
    y = np.loadtxt(labels, dtype=np.int8) == 1
    with np.load(payload, allow_pickle=False) as b:
        score, flags = b["scores"], b["flags"]
    names = meta["column_order"]
    if (
        score.shape != flags.shape
        or score.shape != (len(y), len(names))
        or flags.dtype != bool
    ):
        raise ValueError("matrix integrity")
    start = np.flatnonzero(y & ~np.r_[False, y[:-1]])
    end = np.flatnonzero(y & ~np.r_[y[1:], False]) + 1
    delays = {}
    counts = {}
    block = 1440
    parts = np.arange(len(y)) // block
    n_groups = int(parts[-1]) + 1
    for i, n in enumerate(names):
        a = flags[:, i]
        starts = np.flatnonzero(a & ~np.r_[False, a[:-1]])
        delays[n] = {
            int(s): int(sub[0] - s)
            for s, e in zip(start, end, strict=True)
            if len(sub := starts[(starts >= s) & (starts < e)])
        }
        counts[n] = np.array(
            [
                [
                    int((mask & a & y).sum()),
                    int((mask & a & ~y).sum()),
                    int((mask & ~a & y).sum()),
                ]
                for j in range(n_groups)
                if (mask := parts == j).any()
            ]
        )
    draw = np.random.default_rng(20261228).integers(0, n_groups, (4000, n_groups))

    def boot(c):
        t, f, n = c[draw].sum(axis=1).T
        return np.divide(
            2 * t, 2 * t + f + n, out=np.zeros(len(t)), where=(2 * t + f + n) > 0
        )

    ci = {}
    paired = {}
    for name in names:
        if name == "fast_reference":
            continue
        a, b = delays["fast_reference"], delays[name]
        ids = sorted(a.keys() & b.keys())
        paired[name] = {
            "common_detected": len(ids),
            "fast_only": len(a.keys() - b.keys()),
            "comparator_only": len(b.keys() - a.keys()),
            "neither": len(start) - len(a.keys() | b.keys()),
            "paired_delay_delta_median_p90_samples": np.quantile(
                [a[k] - b[k] for k in ids], [0.5, 0.9]
            ).tolist()
            if ids
            else None,
        }
        ci[name] = np.quantile(
            boot(counts["fast_reference"]) - boot(counts[name]), [0.025, 0.975]
        ).tolist()
    report.pop(
        "paired_machine_bootstrap", None
    )  # One system cannot yield a meaningful machine-bootstrap CI.
    report["paired_point_f1_delta_block_95"] = ci
    report["within_stream_block_bootstrap"] = {
        "block_samples": block,
        "blocks": n_groups,
        "draws": 4000,
        "scope": "Descriptive paired whole-day blocks within one pooled source. Not independent-machine or external uncertainty. Last partial day retained.",
    }
    report["same_event_strict_start_delay_comparison"] = paired
    report["frozen_costs"] = meta["cases"]["psm01"]["arms"]
    report["limits"] = (
        "50,000 source test samples from one pooled server population, nominal train first 50,000 minute-index rows, no source-train labels. Each event gets at most one fresh start; duplicate starts are counted, carry-in overlap separately. Individual-arm median delay conditioned on different detected episode sets; compare matched delays above. ROC operating coordinates retrospective diagnostic only. VUS-PR w20/t250 compatible local implementation, not external leaderboard. No production qualification."
    )
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("initial", "manifest", "payload", "labels"):
        p.add_argument(name, type=Path)
    a = p.parse_args()
    print(
        json.dumps(
            summarize(a.initial, a.manifest, a.payload, a.labels),
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()
