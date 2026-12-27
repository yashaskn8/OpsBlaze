"""Offline paired OMEGA XIII replay. Supply a local public NAB data checkout.

The 24 exposed streams come from XII's own report. Threshold/model selection
uses ONLY the other 34 streams. Does not conflate timestamp and segment labels.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from sklearn.metrics import average_precision_score

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.evaluation.causal_streaming import CausalResidualDetector
from backend.timeseries_intelligence import compute_vus_pr


def source_revision(root: Path) -> str:
    """The report names this exact publisher revision, so refuse substitutions."""
    revision = subprocess.check_output(
        ["git", "-C", str(root), "rev-parse", "HEAD"], text=True, timeout=10
    ).strip()
    if revision != "ea702d75cc2258d9d7dd35ca8e5e2539d71f3140":
        raise ValueError("unexpected NAB data revision")
    subprocess.run(
        ["git", "-C", str(root), "diff", "--quiet", "HEAD", "--", "data", "labels"],
        check=True,
        timeout=30,
    )
    return revision


def _labels(y):
    y = np.asarray(y)
    if (
        y.ndim != 1
        or not 1 <= y.size <= 2_000_000
        or y.dtype.kind not in "biu"
        or not np.isin(y, [0, 1]).all()
    ):
        raise ValueError("expected a nonempty bounded binary label vector")
    return y


def legacy(x):
    """Exact XII rolling statistic in vectorized blocks; discards no startup points."""
    w = 48
    out = np.zeros(len(x))
    if len(x) < w + 5:
        return out
    ew = np.empty(len(x))
    ew[w - 1] = np.median(x[:w])
    for i in range(w, len(x)):
        ew[i] = 0.2 * x[i] + 0.8 * ew[i - 1]
    hist = np.lib.stride_tricks.sliding_window_view(x[:-1], w)
    for j in range(0, len(hist), 2048):
        a = hist[j : j + 2048]
        med = np.median(a, axis=1)
        mad = np.median(abs(a - med[:, None]), axis=1) * 1.4826
        q1, q3 = np.percentile(a, [25, 75], axis=1)
        sc = np.maximum.reduce(
            [
                mad,
                (q3 - q1) / 1.349,
                0.25 * np.std(a, axis=1),
                0.02 * abs(med),
                np.full(len(a), 1e-6),
            ]
        )
        i = j + w
        k = i + len(a)
        out[i:k] = (
            0.5 * abs(x[i:k] - med)
            + 0.3 * abs(ew[i:k] - med)
            + 0.2 * abs(x[i:k] - x[i - 1 : k - 1])
        ) / sc
    return out


def frontier(y, s):
    """Every attainable threshold, including no-alert sentinel; ties stay together."""
    y = _labels(y)
    s = np.asarray(s, dtype=np.float64)
    if s.shape != y.shape or not np.isfinite(s).all() or np.max(abs(s)) > 1e200:
        raise ValueError("expected one finite bounded score per label")
    order = np.argsort(-s, kind="stable")
    end = np.r_[np.nonzero(np.diff(s[order]) != 0)[0], len(s) - 1]
    tp = np.r_[0, np.cumsum(y[order])[end]]
    fp = np.r_[0, end + 1 - tp[1:]]
    fn, tn = y.sum() - tp, len(y) - y.sum() - fp
    th = np.r_[np.nextafter(s.max(), np.inf), s[order][end]]
    return th, tp, fp, tn, fn


def threshold(y, s):
    th, tp, fp, tn, fn = frontier(y, s)
    feasible = np.flatnonzero(fp <= 0.05 * (fp + tn))
    f1 = 2 * tp / np.maximum(1, 2 * tp + fp + fn)
    best = feasible[np.argmax(f1[feasible])]
    return float(th[best]), float(f1[best])


def counts(y, p):
    y, p = _labels(y), np.asarray(p)
    if p.dtype.kind != "b" or y.shape != p.shape:
        raise ValueError("expected one boolean decision per label")
    tp, fp, tn, fn = [
        int(np.sum(q))
        for q in ((y == 1) & p, (y == 0) & p, (y == 0) & ~p, (y == 1) & ~p)
    ]
    return {
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "p": tp / max(1, tp + fp),
        "r": tp / max(1, tp + fn),
        "f1": 2 * tp / max(1, 2 * tp + fp + fn),
        "fpr": fp / max(1, fp + tn),
    }


def score(rowset, index, th, decision_key=None):
    ys, ss = (
        np.concatenate([r[k] if k == "truth" else r[k][:, index] for r in rowset])
        for k in ["truth", "scores"]
    )
    decisions = (
        np.concatenate([r[decision_key] for r in rowset]) if decision_key else ss >= th
    )
    result = counts(ys, decisions)
    per = []
    lat = []
    false = 0
    hits = 0
    total_windows = 0
    days = 0.0
    for r in rowset:
        y = r["truth"]
        s = r["scores"][:, index]
        times = r["times"]
        pred = r[decision_key] if decision_key else s >= th
        starts = np.flatnonzero(pred & ~np.r_[False, pred[:-1]])
        detected = set()
        per_false = 0
        for i in starts:
            hit = next(
                (j for j, (a, b) in enumerate(r["windows"]) if a <= i <= b), None
            )
            if hit is None:
                per_false += 1
            elif hit not in detected:
                detected.add(hit)
                lat.append(float(times[i] - times[r["windows"][hit][0]]))
        # Repeated starts inside a window don't create extra true positives.
        days += (times[-1] - times[0]) / 86400
        hits += len(detected)
        total_windows += len(r["windows"])
        false += per_false
        ap = float(average_precision_score(y, s)) if y.any() else None
        per.append(
            {
                "id": r["id"],
                "points": len(y),
                "windows": len(r["windows"]),
                "hits": len(detected),
                "false_alert_starts": per_false,
                "ap": ap,
                "local_buffered_pr_proxy": compute_vus_pr(y, s) if y.any() else None,
            }
        )
    ids = [z for z in per if z["ap"] is not None]
    result.update(
        threshold=th,
        per_stream=per,
        mean_ap=float(np.mean([z["ap"] for z in ids])),
        mean_local_buffered_pr_proxy=float(
            np.mean([z["local_buffered_pr_proxy"] for z in ids])
        ),
        pooled_ap=float(average_precision_score(ys, ss)),
        event_windows=total_windows,
        event_windows_with_alert_start=hits,
        false_alert_starts=false,
        observed_asset_days=days,
        false_alert_starts_per_asset_day=false / days,
        median_detection_latency_seconds=float(np.median(lat)) if lat else None,
    )
    return result


def main():
    p = argparse.ArgumentParser()
    p.add_argument("nab", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--frontier", type=Path)
    args = p.parse_args()
    revision = source_revision(args.nab)
    prior = json.loads(
        (ROOT / "docs/engineering/TITAN_OMEGA_XII_NAB_RECALL_RECOVERY.json").read_text()
    )
    test_ids = {r["series_id"] for r in prior["streaming_tsbad_24_series"]["streams"]}
    labels = args.nab / "labels/combined_windows.json"
    windows = json.loads(labels.read_text())
    val = []
    test = []
    manifest = []
    for name, ranges in sorted(windows.items()):
        f = args.nab / "data" / name
        rows = list(csv.DictReader(f.read_text().splitlines()))
        # UTC timestamps without zone suffix; datetime64 conversion is timezone-independent.
        ts = (
            np.asarray([r["timestamp"] for r in rows], dtype="datetime64[us]").astype(
                "int64"
            )
            / 1e6
        )
        # Publisher files can contain backward time jumps. An event-time
        # replay sorts stably, preserving same-timestamp publisher ordering.
        # This is not a claim about unknown receipt times or late data latency.
        backward = int(np.sum(np.diff(ts) < 0))
        tie_count = len(ts) - len(np.unique(ts))
        order = np.argsort(ts, kind="stable")
        ts = ts[order]
        values = np.array([float(r["value"]) for r in rows])[order]
        if not np.isfinite(values).all():
            raise ValueError(f"nonfinite asset: {name}")
        w = []
        y = np.zeros(len(rows), dtype=int)
        for a, b in ranges:
            lo, hi = (np.datetime64(q, "us").astype("int64") / 1e6 for q in (a, b))
            i, j = ts.searchsorted(lo), ts.searchsorted(hi, side="right") - 1
            if i <= j:
                w.append((int(i), int(j)))
                y[i : j + 1] = 1
        d = CausalResidualDetector(season_steps=288)
        sc = np.column_stack((legacy(values), np.array([d.observe(z) for z in values])))
        manifest.append(
            {
                "series": name,
                "sha256": hashlib.sha256(f.read_bytes()).hexdigest(),
                "n": len(rows),
                "input_backward_steps": backward,
                "equal_timestamps": tie_count,
            }
        )
        (test if name in test_ids else val).append(
            {"id": name, "times": ts, "windows": w, "truth": y, "scores": sc}
        )
    if len(test) != 24 or len(val) != 34:
        raise ValueError("NAB corpus differs from frozen stream-ID experiment")
    vy = np.concatenate([r["truth"] for r in val])
    candidates = {}
    for i, name in enumerate(
        ["legacy_recalibrated", "expert_impulse", "expert_persistence"]
    ):
        vs = np.concatenate([r["scores"][:, i] for r in val])
        th, f1 = threshold(vy, vs)
        candidates[name] = {"threshold": th, "validation_f1": f1, "index": i}
    winner = max(candidates, key=lambda n: candidates[n]["validation_f1"])
    selected = candidates[winner]
    out = {
        "schema": "omega-xiii-nab-v1",
        "population": "EXPOSED historical streams; no production qualification",
        "calibration": "All 34 other series; select validation F1 subject to validation point FPR <=0.05, tie rule highest threshold",
        "selected_before_test": winner,
        "candidates": candidates,
        "stream_files": manifest,
        "labels_sha256": hashlib.sha256(labels.read_bytes()).hexdigest(),
        "original_segment_identity": "The 161 off-repository frozen segment records and segment construction code were not supplied. The 71 FP and 5 FN cannot be re-adjudicated by guessing segment boundaries. Do not compare the point FPR with the 73.96% segment FPR.",
        "baseline_segment_reported_not_reproduced": prior["segment_recovery"][
            "models_compared"
        ]["ml_gradient_boosting"]["heldout_metrics"],
        "actual_validation_selected_segment_reported_not_reproduced": prior[
            "segment_recovery"
        ]["selected_heldout_metrics"],
        "legacy_threshold_source": "XII persisted threshold=8, 24 original stream IDs",
        "benchmark_scope": "NAB publisher timestamp windows; no label-informed interval centering or point adjustment. Compare both models on one recomputed population.",
        "metric_limits": "Local buffered PR proxy from XII is not canonical TSB-AD VUS-PR. Event TP requires an alert START inside the window. False alert rate denominator is observed time span per asset, includes gaps.",
        "baseline": score(
            test, 0, prior["streaming_tsbad_24_series"]["val_selected_threshold"]
        ),
        "candidate": score(test, selected["index"], selected["threshold"]),
        "unseen_generalization_measured": False,
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
    }
    out["full_precision_recall_frontier_command"] = (
        "Re-run this entry point with --frontier output.csv.gz; counts and exact threshold for every attainable exposed score (descriptive, not a selection set)."
    )
    if args.frontier:
        y = np.concatenate([r["truth"] for r in test])
        s = np.concatenate([r["scores"][:, selected["index"]] for r in test])
        th, tp, fp, tn, fn = frontier(y, s)
        # Fixed header and CRLF CSV dialect make the compressed receipt reproducible.
        with (
            args.frontier.open("wb") as raw,
            gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as archive,
            io.TextIOWrapper(archive, encoding="ascii", newline="") as stream,
        ):
            wr = csv.writer(stream)
            wr.writerow(["threshold", "tp", "fp", "tn", "fn", "precision", "recall"])
            wr.writerows(
                zip(
                    th,
                    tp,
                    fp,
                    tn,
                    fn,
                    tp / np.maximum(1, tp + fp),
                    tp / np.maximum(1, tp + fn),
                )
            )
        out["frontier_row_count"] = len(th)
        out["frontier_file"] = args.frontier.name
        with args.frontier.open("rb") as saved:
            out["frontier_sha256"] = hashlib.file_digest(saved, "sha256").hexdigest()

    out["related_replay_artifacts"] = [
        "TITAN_OMEGA_XIII_NAB_TRANSFER.json",
        "TITAN_OMEGA_XIII_NAB_RANK_TRANSFER.json",
        "TITAN_OMEGA_XIII_NAB_REGIME_REPLAY.json",
        "TITAN_OMEGA_XIII_NAB_INCIDENT_POLICY.json",
        "TITAN_OMEGA_XIII_NAB_SEPARATE_HEADS.json",
        "TITAN_OMEGA_XIII_NAB_PAIRED_UNCERTAINTY.json",
    ]
    out["data_revision"] = revision
    out["command"] = (
        "python scripts/run_omega_xiii_nab.py <NAB-data-checkout> --out <report> --frontier <frontier.csv.gz>"
    )
    out["published_at_utc"] = datetime.now(UTC).isoformat()
    args.out.write_text(json.dumps(out, indent=2, allow_nan=False) + "\n")
    print(winner, out["baseline"]["f1"], out["candidate"]["f1"])


if __name__ == "__main__":
    main()
