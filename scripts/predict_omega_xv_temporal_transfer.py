"""Sealed offline predictions; never open any test-label file."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import subprocess
import tempfile
import time
from os import link
from pathlib import Path

import numpy as np

from backend.evaluation.normal_subspace import NormalSubspace
from backend.evaluation.temporal_residual_tail import TemporalResidualTail

REV = "7fb0e0acf89ea49908896bcc9f9e80fcfff6baf4"
DEV = tuple(f"machine-{g}-3" for g in (1, 2, 3))
HELD = tuple(f"machine-{g}-{i}" for g in (1, 2, 3) for i in (4, 5))
MACHINES = DEV + HELD


def read(root: Path, group: str, machine: str) -> tuple[np.ndarray, str]:
    if group not in ("train", "test") or machine not in MACHINES:
        raise ValueError("unexpected source requested")
    rel = f"ServerMachineDataset/{group}/{machine}.txt"
    p = root / rel
    if p.is_symlink() or not p.is_file() or p.stat().st_size > 22_000_000:
        raise ValueError("missing or oversized source")
    # Verify and parse one immutable, bounded snapshot. A path preflight
    # alone cannot guarantee which bytes a concurrent checkout handed us.
    expected = subprocess.check_output(
        ["git", "-C", str(root), "rev-parse", f"{REV}:{rel}"], timeout=30
    ).strip()
    with p.open("rb") as f:
        payload = f.read(22_000_001)
    if not 1 <= len(payload) <= 22_000_000:
        raise ValueError("materialized source exceeds bound")
    # Git publisher object IDs use SHA1 by format; SHA1 is not used as
    # an authentication primitive. SHA256 identifies the exact parsed bytes.
    blob = hashlib.sha1(usedforsecurity=False)
    blob.update(f"blob {len(payload)}\0".encode())
    blob.update(payload)
    if blob.hexdigest().encode() != expected:
        raise ValueError(f"input differs from frozen publisher blob: {rel}")
    digest = hashlib.sha256(payload).hexdigest()
    x = np.loadtxt(io.BytesIO(payload), delimiter=",")
    if (
        x.ndim != 2
        or x.shape[1] != 38
        or not 128 <= len(x) <= 50_000
        or not np.isfinite(x).all()
    ):
        raise ValueError("invalid bounded publisher time/channel axes")
    return x, digest


def infer(train: np.ndarray, test: np.ndarray):
    stop = 2 * len(train) // 3
    fit, cal = train[:stop], train[stop:]
    summaries = []
    score = []
    bits = []
    for cls in (NormalSubspace, TemporalResidualTail):
        cpu = time.process_time()
        wall = time.perf_counter()
        model = cls.fit(fit)
        trained = time.process_time() - cpu
        calibrated = model.scores(cal)
        if cls is NormalSubspace:
            calibrated = calibrated[:, 0]
        cut = float(np.quantile(calibrated, 0.99, method="higher"))
        now = time.process_time()
        result = model.scores(test)
        inference = time.process_time() - now
        if cls is NormalSubspace:
            result = result[:, 0]
        if calibrated.shape != (len(cal),) or result.shape != (len(test),):
            raise ValueError("invalid paired score shape")
        if not np.isfinite(calibrated).all() or not np.isfinite(result).all():
            raise ValueError("invalid paired scores")
        states = (
            int(sum(a.nbytes for a in vars(model).values()))
            if cls is NormalSubspace
            else model.state_bytes
        )
        summaries.append(
            {
                "model": cls.__name__,
                "threshold": cut,
                "fit_rows": stop,
                "calibration_rows": len(cal),
                "calibration_positive": int((calibrated > cut).sum()),
                "training_cpu_seconds": trained,
                "inference_cpu_seconds": inference,
                "total_cpu_seconds": time.process_time() - cpu,
                "total_wall_seconds": time.perf_counter() - wall,
                "fitted_array_bytes": states,
            }
        )
        score.append(result)
        bits.append(result > cut)
    return np.column_stack((*score, *bits)), summaries


def run(root: Path, out: Path) -> None:
    if out.exists():
        raise FileExistsError(out)
    # Verify all public sensor blobs before allocating model state or emitting
    # any result. No held label paths are referenced in this process.
    hashes = {}
    for machine in MACHINES:
        for group in ("train", "test"):
            rel = f"ServerMachineDataset/{group}/{machine}.txt"
            file = root / rel
            if (
                not file.is_file()
                or file.is_symlink()
                or file.stat().st_size > 22_000_000
            ):
                raise ValueError("incomplete or oversized source")
            hashes[rel] = subprocess.check_output(
                ["git", "-C", str(root), "hash-object", "--no-filters", rel],
                timeout=30,
                text=True,
            ).strip()
            expect = subprocess.check_output(
                ["git", "-C", str(root), "rev-parse", f"{REV}:{rel}"],
                timeout=30,
                text=True,
            ).strip()
            if hashes[rel] != expect:
                raise ValueError(f"incomplete source: {rel}")
    # Manifest is the only completion signal. Existing output paths never
    # overwritten; interrupted link operations leave no completed manifest.
    with tempfile.TemporaryDirectory(prefix=".sealed-temporal-", dir=out.parent) as tmp:
        stage = Path(tmp)
        rows = {}
        for machine in MACHINES:
            train, train_hash = read(root, "train", machine)
            test, test_hash = read(root, "test", machine)
            arr, timing = infer(train, test)
            dest = stage / f"{machine}.npy"
            with dest.open("xb") as f:
                np.save(f, arr, allow_pickle=False)
            rows[machine] = {
                "split": "dev" if machine in DEV else "held",
                "train_sha256": train_hash,
                "input_sha256": test_hash,
                "prediction_sha256": hashlib.sha256(dest.read_bytes()).hexdigest(),
                "models": timing,
                "test_rows": len(test),
            }
            print(machine, len(test), "predictions sealed in staging", flush=True)
        import resource

        manifest = {
            "source_revision": REV,
            "dev_ids": DEV,
            "held_ids": HELD,
            "git_input_blob_hashes": hashes,
            "machines": rows,
            "columns": [
                "baseline_score",
                "candidate_score",
                "baseline_flag",
                "candidate_flag",
            ],
            "max_process_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            "promotion_eligible": False,
            "real_world_effect_authorized": False,
        }
        dest = stage / "manifest.json"
        dest.write_text(
            json.dumps(manifest, sort_keys=True, indent=2, allow_nan=False) + "\n"
        )
        out.mkdir(exist_ok=False)
        for machine in MACHINES:
            link(stage / f"{machine}.npy", out / f"{machine}.npy")
        link(dest, out / "manifest.json")
        print(
            "prediction manifest SHA256", hashlib.sha256(dest.read_bytes()).hexdigest()
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("new_output", type=Path)
    args = p.parse_args()
    run(args.source, args.new_output)
