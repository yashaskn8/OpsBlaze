"""Evaluate a specifically attested, locally refitted research model and frozen policy.

This avoids repeating development and calibration prediction passes while never
loading executable model bytes. The evaluator supplies the trusted SHA sent at
the freeze. Not a substitute for independently checking calibration methodology.
"""

import argparse
import hashlib
import json
import pickle
from pathlib import Path

import numpy as np
import pyarrow as pa
import sklearn

from scripts import genesis18_backblaze_fit as fit
from scripts import genesis19_backblaze_trial as trial


def replay(cache, receipt_directory, expected_sha, split):
    file = receipt_directory / "freeze.json"
    if fit.sha(file) != expected_sha:
        raise ValueError("freeze receipt digest differs from independent commitment")
    freeze = json.loads(file.read_bytes())
    if freeze["sources_sha256"] != trial.source_id():
        raise ValueError("research source changed")
    if freeze["versions"] != [np.__version__, pa.__version__, sklearn.__version__]:
        raise ValueError("different numerical environment")
    seen, known = set(), set()
    for phase in ("train", "dev", "cal"):
        panel = trial.panel(cache, phase)
        if panel["manifest"] != freeze["sources"][phase]:
            raise ValueError("prior input mismatch")
        seen.update(panel["serials"])
        known.update(panel["models"])
        if phase == "train":
            model = trial.train(panel)
            if (
                hashlib.sha256(pickle.dumps(model, protocol=5)).hexdigest()
                != freeze["model"]
            ):
                raise ValueError("refitted model differs; final panel remains unopened")
        del panel
    if fit.sha(file) != expected_sha:
        raise ValueError("receipt changed between validation and evaluation")
    d = trial.panel(cache, split)
    pop = fit.cohort(d, trial.H)
    scores = trial.forecast(d, model, pop)
    out = trial.ev(d, pop, model, scores, freeze["cuts"], (seen, known))
    out["freeze_sha256"] = expected_sha
    out["population"] = (
        "CHRONOLOGICAL_HOLDOUT" if split == "final" else "EXPOSED_REGRESSION_ONLY"
    )
    trial.write_exact(receipt_directory / (split + ".json"), out)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--daily-cache", required=True, type=Path)
    p.add_argument("--receipts", required=True, type=Path)
    p.add_argument("--expected-freeze-sha256", required=True)
    p.add_argument("--evaluate", required=True, choices=["exposed", "final"])
    args = p.parse_args()
    replay(args.daily_cache, args.receipts, args.expected_freeze_sha256, args.evaluate)


if __name__ == "__main__":
    main()
