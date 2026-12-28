"""Replay the repaired legacy scorer; not a requalification of other detectors."""
import argparse
import csv
import hashlib
import json
from pathlib import Path

import numpy as np

from backend.timeseries_intelligence import run_nab_streaming_tsbad_evaluation
from scripts.run_omega_xiii_nab import source_revision


def run(nab: Path) -> dict:
    source = source_revision(nab)
    return replay_pinned(nab, source)


def replay_pinned(nab: Path, source: str, *, sustained: bool = False) -> dict:
    """Verify the exact sensor and window bytes even for an archive without Git metadata."""
    from backend.timeseries_intelligence import sustained_stream_scores

    receipts = Path(__file__).resolve().parents[1] / "docs" / "engineering"
    archived = json.loads((receipts / "TITAN_OMEGA_XIII_NAB_RECOVERY.json").read_text())
    manifest = {row["series"]: row for row in archived["stream_files"]}
    test_ids = {row["id"] for row in archived["baseline"]["per_stream"]}
    labels = (nab / "labels/combined_windows.json").read_bytes()
    if hashlib.sha256(labels).hexdigest() != archived["labels_sha256"]:
        raise ValueError("NAB window manifest hash mismatch")
    windows = json.loads(labels)
    if set(windows) != set(manifest) or len(windows) != 58 or len(test_ids) != 24:
        raise ValueError("source roster mismatch")
    val, test = [], []
    for name in sorted(manifest):
        path = nab / "data" / name
        if hashlib.sha256(path.read_bytes()).hexdigest() != manifest[name]["sha256"]:
            raise ValueError("input differs from recorded source population")
        with path.open(newline="") as f:
            rows = list(csv.DictReader(f))
        if len(rows) != manifest[name]["n"]:
            raise ValueError("observation count mismatch")
        t = np.asarray([r["timestamp"] for r in rows], dtype="datetime64[us]").astype("int64") / 1e6
        order = np.argsort(t, kind="stable")
        axis = t[order]
        ranges = []
        for pair in windows[name]:
            lo, hi = np.asarray(pair, dtype="datetime64[us]").astype("int64") / 1e6
            a, b = int(axis.searchsorted(lo)), int(axis.searchsorted(hi, side="right") - 1)
            if a <= b:
                ranges.append((a, b))
        item = dict(series_id=name, domain=name.split("/")[0], timestamps_unix_seconds=axis,
                    values=np.asarray([float(r["value"]) for r in rows])[order],
                    anomaly_windows_idx=ranges)
        (test if name in test_ids else val).append(item)
    r = (run_nab_streaming_tsbad_evaluation(val, test, scorer=sustained_stream_scores)
         if sustained else run_nab_streaming_tsbad_evaluation(val, test))
    # Hardware wall time is not a deterministic semantic evaluation result.
    r.pop("mean_runtime_ms_per_series")
    for stream in r["streams"]:
        stream.pop("runtime_ms")
    pts = r["unadjusted_point_metrics"]
    pts["fpr"] = pts["fp"] / (pts["fp"] + pts["tn"])
    return dict(source=source, scope=("Exposed streams, sustained candidate" if sustained else "Exposed public streams; repaired legacy evaluator only"),
                calibration_series=len(val), unchanged_test_ids=len(test),
                labels_sha256=archived["labels_sha256"], all_58_sensor_hashes_match=True,
                promotion_eligible=False, real_world_effect_authorized=False, result=r)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("nab", type=Path)
    p.add_argument("new_receipt", type=Path)
    args = p.parse_args()
    result = run(args.nab)
    with args.new_receipt.open("x") as fd:
        json.dump(result, fd, sort_keys=True, indent=2, allow_nan=False)
        fd.write("\n")
    print(result["result"]["unadjusted_point_metrics"], result["result"]["event_level_metrics"])
