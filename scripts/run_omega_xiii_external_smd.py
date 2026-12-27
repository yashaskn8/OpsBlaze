"""Frozen NAB-to-machine transfer stress test. No SMD fit, search, online self-labels or IPC."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
from sklearn.metrics import average_precision_score

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.evaluation.multiscale_stream import ewma, multiscale_features
from backend.evaluation.signal_regimes import joint_alert_state
from scripts.run_omega_xiii_nab import counts, legacy, source_revision
from scripts.run_omega_xiii_nab_transfer import fit_occupancy_model, read_series
from scripts.run_omega_xiii_separate_heads import point_scores

MACHINES = ("machine-1-1", "machine-2-1", "machine-3-1")


def identity(path):
    if not path.is_file() or path.stat().st_size > 22_000_000:
        raise ValueError("missing or oversized published source")
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verify_smd_root(path: Path) -> None:
    root = Path(
        subprocess.check_output(
            ["git", "-C", str(path), "rev-parse", "--show-toplevel"],
            text=True,
            timeout=15,
        ).strip()
    )
    if path.resolve() != root / "ServerMachineDataset":
        raise ValueError("expected the original SMD data directory")
    revision = subprocess.check_output(
        ["git", "-C", str(root), "rev-parse", "HEAD"], text=True, timeout=15
    ).strip()
    if revision != "7fb0e0acf89ea49908896bcc9f9e80fcfff6baf4":
        raise ValueError("unexpected SMD source revision")
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "diff",
            "--quiet",
            "HEAD",
            "--",
            "ServerMachineDataset",
        ],
        check=True,
        timeout=45,
    )


def cutoff_score(cols, required):
    values = np.column_stack(cols)
    if not 1 <= required <= values.shape[1]:
        raise ValueError("invalid channel aggregation")
    return np.partition(values, -required, axis=1)[:, -required]


def vote(states, required):
    if (
        states.ndim != 2
        or states.dtype.kind != "b"
        or not 1 <= required <= states.shape[1]
    ):
        raise ValueError("invalid machine vote")
    return states.sum(axis=1) >= required


def starts(decisions):
    return np.flatnonzero(decisions & ~np.r_[False, decisions[:-1]])


def evaluate(y, p, pages, s):
    on = starts(pages)
    lo = starts(y.astype(bool))
    hi = np.flatnonzero(y.astype(bool) & ~np.r_[y[1:].astype(bool), False])
    hits = 0
    lat = []
    for left, right in zip(lo, hi, strict=True):
        q = on.searchsorted(left)
        if q < len(on) and on[q] <= right:
            hits += 1
            lat.append(int(on[q] - left))
    return {
        "point": counts(y, p),
        "point_ap": float(average_precision_score(y, s)) if y.any() else None,
        "ranges": len(lo),
        "ranges_with_new_page": hits,
        "false_pages": int(np.sum(y[on] == 0)),
        "false_pages_per_10000_observations": 10000 * int(np.sum(y[on] == 0)) / len(y),
        "detected_latency_samples": lat,
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("nab", type=Path)
    p.add_argument("smd", type=Path)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    verify_smd_root(a.smd)
    revision = source_revision(a.nab)

    def report(name):
        return json.loads(
            (ROOT / f"docs/engineering/TITAN_OMEGA_XIII_{name}.json").read_text()
        )

    trained = report("NAB_TRANSFER")
    heads = report("NAB_SEPARATE_HEADS")
    policy = report("NAB_INCIDENT_POLICY")
    base = report("NAB_RECOVERY")
    head = next(
        q
        for q in heads["point_validation_candidates"]
        if q["method"] == heads["selected_point_head"]
    )
    validation_labels = json.loads((a.nab / "labels/combined_windows.json").read_text())
    model = fit_occupancy_model(
        [read_series(a.nab, k, validation_labels[k]) for k in trained["train_assets"]]
    )
    alert = policy["profiles"]["preserve_90pct"]
    frozen = base["baseline"]["threshold"]
    pending = {}
    sources = {}
    for machine in MACHINES:
        path = a.smd / "test" / (machine + ".txt")
        sources["test/" + machine] = identity(path)
        x = np.loadtxt(path, delimiter=",")
        if (
            x.ndim != 2
            or x.shape[1] != 38
            or not 100 <= len(x) <= 50000
            or not np.isfinite(x).all()
        ):
            raise ValueError("expected publisher [time,38] telemetry")
        point = []
        pagestate = []
        old = []
        floats = []
        cscores = []
        for i in range(x.shape[1]):
            v = x[:, i]
            ref = legacy(v)
            occ = ewma(
                model.predict_proba(multiscale_features(v))[:, 1], trained["smoothing"]
            )
            s = point_scores(occ)[:, head["index"]]
            floats.append(s)
            cscores.append(ref)
            point.append(s >= head["threshold"])
            old.append(ref >= frozen)
            pagestate.append(
                joint_alert_state(
                    occ,
                    policy["basic_threshold"],
                    policy["strong_threshold"],
                    alert["confirmations"],
                    alert["grace"],
                )
            )
        # Fixed representation bridge, chosen *before* reading SMD labels:
        # require ceil(sqrt(38))=7 simultaneous per-channel states. Apply
        # the exact same rule to both systems. No selection by fault dimension.
        n = int(np.ceil(np.sqrt(x.shape[1])))
        point = vote(np.column_stack(point), n)
        page = vote(np.column_stack(pagestate), n)
        legacy_state = vote(np.column_stack(old), n)

        pending[machine] = (
            point,
            page,
            legacy_state,
            cutoff_score(floats, n),
            cutoff_score(cscores, n),
        )
    # Generate/hash every decision on all machines before opening *any* SMD
    # labels. Publisher machine-level ground truth, not labels per feature.
    mask_hashes = {
        k: hashlib.sha256(np.column_stack(z[:3]).astype(np.uint8).tobytes()).hexdigest()
        for k, z in pending.items()
    }
    out = {
        "source": "https://github.com/NetManAIOps/OmniAnomaly/tree/7fb0e0acf89ea49908896bcc9f9e80fcfff6baf4/ServerMachineDataset",
        "nab_revision": revision,
        "selection": "First machine by numeric identifier from each of the three SMD groups. All 38 physical metrics, no chosen fault dimensions. Each machine scored from cold start on its supplied test segment. No SMD model fit, threshold search, interpretation-label read, warm-start, or exclusions.",
        "bridge": "Fixed 7-of-38 simultaneous channels for incumbent and candidate separately on each output. The seventh-largest score is the continuous machine score. This is a new multivariate task, not a directly comparable NAB number; alternative bridges were not searched.",
        "decision_hashes_before_smd_labels": mask_hashes,
        "units": "One machine observation; time anonymized. No invented per-day or seconds. Alerts are starts in independently published machine-level contiguous positive runs. Cold-start points remain in all denominators.",
        "population": "Newly evaluated public SMD subset, not known-private, production-blind or universal transfer. Previously published data and potential incidental pretraining exposure.",
        "machines": {},
        "promotion_eligible": False,
    }
    merged = []
    for m, z in pending.items():
        path = a.smd / "test_label" / (m + ".txt")
        sources["test_label/" + m] = identity(path)
        target = np.loadtxt(path)
        if target.shape != z[0].shape or not np.isin(target, [0, 1]).all():
            raise ValueError("label mismatch")
        y = target.astype(int)
        cand = evaluate(y, z[0], z[1], z[3])
        inc = evaluate(y, z[2], z[2], z[4])
        out["machines"][m] = {"n": len(y), "incumbent": inc, "candidate": cand}
        merged.append((y, z))
    out["sha256"] = sources
    y = np.concatenate([q[0] for q in merged])

    def pool(which):
        point = np.concatenate([q[1][0 if which == "candidate" else 2] for q in merged])
        scores = np.concatenate(
            [q[1][3 if which == "candidate" else 4] for q in merged]
        )
        groups = [m[which] for m in out["machines"].values()]
        return {
            "point": counts(y, point),
            "pooled_ap": float(average_precision_score(y, scores)),
            "ranges": sum(x["ranges"] for x in groups),
            "ranges_with_new_page": sum(x["ranges_with_new_page"] for x in groups),
            "false_pages": sum(x["false_pages"] for x in groups),
        }

    out["pooled"] = {k: pool(k) for k in ("incumbent", "candidate")}
    a.out.write_text(json.dumps(out, indent=2, allow_nan=False) + "\n")
    print(out["pooled"], flush=True)


if __name__ == "__main__":
    main()
