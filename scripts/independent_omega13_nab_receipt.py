"""Independently verify original scalar NAB scores against raw time-stamped inputs.

No model fitting, output promotion, network access, or external effects. Requires
a local copy of the pinned NAB checkout and the generated complete PR frontier.
"""

import argparse
import csv
import gzip
import hashlib
import json
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from statistics import median


def verify(W, N, frontier_path):
    sys.path.insert(0, str(W))
    from backend.evaluation.causal_streaming import CausalResidualDetector

    from backend.timeseries_intelligence import _streaming_series_scores

    d = json.loads(
        (W / "docs/engineering/TITAN_OMEGA_XIII_NAB_RECOVERY.json").read_text()
    )
    data_sha = subprocess.check_output(
        ["git", "-C", str(N), "rev-parse", "HEAD"], text=True
    ).strip()
    if not data_sha == d["data_revision"]:
        raise ValueError(
            "independent qualification mismatch: data_sha == d['data_revision']"
        )

    def digest(p):
        return hashlib.sha256(p.read_bytes()).hexdigest()

    lp = N / "labels/combined_windows.json"
    if not d["labels_sha256"] == digest(lp):
        raise ValueError(
            "independent qualification mismatch: d['labels_sha256'] == digest(lp)"
        )
    for r in d["stream_files"]:
        part = Path(r["series"])
        if part.is_absolute() or ".." in part.parts:
            raise ValueError("invalid pinned source path")
        if not r["sha256"] == digest(N / "data" / part):
            raise ValueError(
                "independent qualification mismatch: r['sha256'] == digest(N / 'data' / part)"
            )
    windows = json.loads(lp.read_text())
    tests = {r["id"] for r in d["candidate"]["per_stream"]}
    old = json.loads(
        (W / "docs/engineering/TITAN_OMEGA_XII_NAB_RECALL_RECOVERY.json").read_text()
    )
    if not tests == {
        r["series_id"] for r in old["streaming_tsbad_24_series"]["streams"]
    }:
        raise ValueError(
            "independent qualification mismatch: tests == {r['series_id'] for r in old['streaming_tsbad_24_series']['streams']}"
        )
    counts = {a: Counter() for a in ["baseline", "candidate"]}
    lags = {a: [] for a in counts}
    duration = 0
    for name in sorted(tests):
        det = CausalResidualDetector(season_steps=288)
        with (N / "data" / name).open() as f:
            rows = sorted(
                [
                    (datetime.fromisoformat(r["timestamp"]), float(r["value"]))
                    for r in csv.DictReader(f)
                ],
                key=lambda r: r[0],
            )
        ranges = [
            (datetime.fromisoformat(a), datetime.fromisoformat(b))
            for a, b in windows[name]
        ]
        times = [r[0] for r in rows]
        series = [r[1] for r in rows]
        truth = [
            next((j for j, (a, b) in enumerate(ranges) if a <= t <= b), None)
            for t in times
        ]
        ordered = {i: times[truth.index(i)] for i in set(truth) if i is not None}
        duration += (times[-1] - times[0]).total_seconds() / 86400
        for k, scores in [
            ("baseline", _streaming_series_scores(series)),
            ("candidate", [det.observe(v)[1] for v in series]),
        ]:
            starts = set()
            prev = False
            cnt = counts[k]
            for i, q in enumerate(scores):
                pred = q >= d[k]["threshold"]
                lab = truth[i]
                cnt[
                    "tp"
                    if pred and lab is not None
                    else "fp"
                    if pred
                    else "fn"
                    if lab is not None
                    else "tn"
                ] += 1
                if pred and (not prev):
                    if lab is None:
                        cnt["false_alert_starts"] += 1
                    elif lab not in starts:
                        starts.add(lab)
                        lags[k].append((times[i] - ordered[lab]).total_seconds())
                prev = pred
            cnt["event_windows"] += len(ordered)
            cnt["event_windows_with_alert_start"] += len(starts)
    for k, c in counts.items():
        for key in c:
            if not c[key] == d[k][key]:
                raise ValueError((key, c[key], d[k][key]))
        if not median(lags[k]) == d[k]["median_detection_latency_seconds"]:
            raise ValueError(
                "independent qualification mismatch: median(lags[k]) == d[k]['median_detection_latency_seconds']"
            )
        if not abs(duration - d[k]["observed_asset_days"]) < 1e-08:
            raise ValueError(
                "independent qualification mismatch: abs(duration - d[k]['observed_asset_days']) < 1e-08"
            )
    p = frontier_path
    with gzip.open(p, "rt") as f:
        old_th = float("inf")
        prev_tp = prev_fp = -1
        nrow = 0
        at_operating_point = False
        for row in csv.DictReader(f):
            th = float(row["threshold"])
            tp, fp, tn, fn = (int(row[x]) for x in ["tp", "fp", "tn", "fn"])
            if not (th < old_th and tp >= prev_tp and (fp >= prev_fp)):
                raise ValueError(
                    "independent qualification mismatch: th < old_th and tp >= prev_tp and (fp >= prev_fp)"
                )
            if not (
                tp + fn == counts["candidate"]["tp"] + counts["candidate"]["fn"]
                and fp + tn == counts["candidate"]["fp"] + counts["candidate"]["tn"]
            ):
                raise ValueError(
                    "independent qualification mismatch: tp + fn == counts['candidate']['tp'] + counts['candidate']['fn'] and fp + tn == counts['candidate']['fp'] + co"
                )
            if (tp, fp) == (counts["candidate"]["tp"], counts["candidate"]["fp"]):
                at_operating_point = True
            old_th = th
            prev_tp = tp
            prev_fp = fp
            nrow += 1
        if not (nrow == d["frontier_row_count"] and at_operating_point):
            raise ValueError(
                "independent qualification mismatch: nrow == d['frontier_row_count'] and at_operating_point"
            )
    out = {
        "status": "PASS_EXPOSED_REPLAY_TRADEOFF_NOT_PROMOTED",
        "dataset_commit": data_sha,
        "series_files_sha_verified": len(d["stream_files"]),
        "replayed_assets": len(tests),
        "labels_sha256": digest(lp),
        "research_output_sha256": digest(
            W / "docs/engineering/TITAN_OMEGA_XIII_NAB_RECOVERY.json"
        ),
        "frontier_rows_independently_checked": nrow,
        "frontier_archive_sha256": digest(p),
        "comparison": {
            k: {
                **c,
                "median_latency_seconds": median(lags[k]),
                "false_alert_starts_per_asset_day": c["false_alert_starts"] / duration,
            }
            for k, c in counts.items()
        },
        "source": "Unmodified baseline method _streaming_series_scores and candidate observe. Independent datetime labels, event start logic, denominators and operating point recheck. No fitting, no external systems.",
        "limitations": "Same exposed assets, event-time sorting; latency since first sampled window point. Detects fewer windows and higher point FPR despite fewer false alert starts.",
    }
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--checkout", type=Path, default=Path(__file__).resolve().parents[1])
    p.add_argument("--nab", type=Path, required=True)
    p.add_argument("--frontier", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    result = verify(args.checkout.resolve(), args.nab.resolve(), args.frontier)
    args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
