"""Bind source blobs, scores, decisions and frozen cohort before accessing SMD outcomes."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from scripts.score_smd_temporal_transfer import SPLITS, run

REV = "7fb0e0acf89ea49908896bcc9f9e80fcfff6baf4"
COLUMNS = ["baseline_score", "candidate_score", "baseline_flag", "candidate_flag"]


def blob_digest(b):
    h = hashlib.sha1(usedforsecurity=False)
    h.update(f"blob {len(b)}\0".encode())
    h.update(b)
    return h.hexdigest()


def grade(repository, predictions, reference, pin):
    raw = reference.read_bytes()
    if hashlib.sha256(raw).hexdigest() != pin:
        raise ValueError("unverified reference manifest")
    m = json.loads(raw)
    all_ids = SPLITS["dev"] + SPLITS["held"]
    if (
        m["source_revision"] != REV
        or m["columns"] != COLUMNS
        or set(m["machines"]) != set(all_ids)
        or any(m[k + "_ids"] != list(SPLITS[k]) for k in SPLITS)
    ):
        raise ValueError("unexpected real machine cohort, revision or column order")
    frozen_arrays = {}
    for machine in all_ids:
        v = m["machines"][machine]
        for group, field in (("train", "train_sha256"), ("test", "input_sha256")):
            key = f"ServerMachineDataset/{group}/{machine}.txt"
            path = repository / key
            with path.open("rb") as f:
                b = f.read(22_000_001)
            if len(b) > 22_000_000:
                raise ValueError("oversized source machine file")
            expected = subprocess.check_output(
                ["git", "-C", str(repository), "rev-parse", f"{REV}:{key}"],
                text=True,
                timeout=60,
            ).strip()
            if (
                blob_digest(b) != expected
                or expected != m["git_input_blob_hashes"][key]
                or hashlib.sha256(b).hexdigest() != v[field]
            ):
                raise ValueError("machine source differs from frozen publisher")
        q = predictions / (machine + ".npy")
        with q.open("rb") as f:
            raw_prediction = f.read(4_000_001)
        if len(raw_prediction) > 4_000_000:
            raise ValueError("oversized prediction file")
        if hashlib.sha256(raw_prediction).hexdigest() != v["prediction_sha256"]:
            raise ValueError("sealed predictions changed: " + machine)
        frozen_arrays[machine] = raw_prediction
        a = np.load(io.BytesIO(raw_prediction), allow_pickle=False)
        if a.shape != (v["test_rows"], 4) or a.dtype != np.float64:
            raise ValueError("unmatched score rows")
        for j, mod in enumerate(v["models"]):
            if not np.array_equal(a[:, j] > mod["threshold"], a[:, j + 2]):
                raise ValueError("threshold and scored decision disagree")
    out = {
        "scope": "Every preregistered development and held observation. Results are independent public machine transfer, not field performance or deployment. No model/threshold selected on label outcomes.",
        "manifest_sha256": pin,
        "published_source_revision": REV,
    }
    with TemporaryDirectory(prefix="smd-outcomes-") as temp:
        d = Path(temp)
        # Score only the exact private immutable snapshots whose digests were checked.
        for name, raw_bytes in frozen_arrays.items():
            (d / (name + ".npy")).write_bytes(raw_bytes)
        for machine in all_ids:
            key = f"ServerMachineDataset/test_label/{machine}.txt"
            b = subprocess.check_output(
                ["git", "-C", str(repository), "show", f"{REV}:{key}"], timeout=180
            )
            if len(b) > 1_000_000:
                raise ValueError("oversized binary outcome file")
            (d / (machine + ".txt")).write_bytes(b)
        for split, ids in SPLITS.items():
            out[split] = run(
                d,
                d,
                {n: m["machines"][n]["prediction_sha256"] for n in ids},
                split,
            )
    return out


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for k in ("repository", "predictions", "reference_manifest"):
        p.add_argument(k, type=Path)
    p.add_argument("reference_sha256")
    a = p.parse_args()
    print(
        json.dumps(
            grade(
                a.repository, a.predictions, a.reference_manifest, a.reference_sha256
            ),
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
    )
