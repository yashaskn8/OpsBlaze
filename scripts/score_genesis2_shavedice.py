"""Independent frozen normalized workload and phase-interval transfer scoring."""

import argparse
import hashlib
import json
from pathlib import Path

from scripts.score_genesis2_wikimedia import ARMS, support_grade
from scripts.score_genesis_forecast import grade

PHASE_ARMS = ARMS | {
    "phase_normalized",
    "phase_raw",
    "phase_signed",
    "interval_selector",
}


def score(input_path, prediction_path, provenance_path, pin, source):
    def digest(p):
        return hashlib.sha256(p.read_bytes()).hexdigest()

    if digest(prediction_path) != pin:
        raise ValueError("prediction lock mismatch")
    d = json.loads(input_path.read_text())
    p = json.loads(prediction_path.read_text())
    v = json.loads(provenance_path.read_text())
    if digest(input_path) != v["prepared_sha256"]:
        raise ValueError("prepared source mismatch")
    if p["standalone_parity_slots"] != len(d["series"]):
        raise ValueError("incomplete frozen replay parity receipt")
    held = support_grade(
        d["series"], p["rows"], d["calibration_end"], len(d["series"]), arms=PHASE_ARMS
    )
    cold = support_grade(d["series"], p["cold_rows"], 6, 168, arms=PHASE_ARMS)
    clean = {
        **p,
        "rows": [
            {**r, "estimate": None, "lower": None, "upper": None}
            if r["lower"] is None
            else r
            for r in p["rows"]
        ],
    }
    g = grade(d, clean)
    g.update(
        predictions_sha256=pin,
        provenance=v,
        frozen_source=source,
        standalone_parity_slots=p["standalone_parity_slots"],
        phase_original_parity_rows=p["phase_original_parity_rows"],
        protocol=p["protocol"],
        held_point_and_partial_support=held,
        cold=cold,
        preselection="online_raw preselected from DEV only; new phase arms exploratory, no post-held switching.",
        limits="One region's published normalized, rounded reported VM counts. Scale is derived by publisher over entire archive; no absolute VM totals, field calibration or fully prospective raw scaling claim. Weekly blocks within one region only; sampled baseline calls and full streaming candidate costs as recorded.",
    )
    return g


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for n in ("input", "predictions", "provenance"):
        p.add_argument(n, type=Path)
    p.add_argument("pin")
    p.add_argument("source")
    a = p.parse_args()
    print(
        json.dumps(
            score(a.input, a.predictions, a.provenance, a.pin, a.source),
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
    )
