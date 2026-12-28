"""Fit rankers from publisher training telemetry and emit digest-pinned test predictions."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from tempfile import TemporaryDirectory
from os import link
import time
from pathlib import Path

import numpy as np

from backend.evaluation.normal_subspace import NormalSubspace

REV = "7fb0e0acf89ea49908896bcc9f9e80fcfff6baf4"
MACHINES = ("machine-1-2", "machine-2-2", "machine-3-2")


def read(root: Path, group: str, machine: str):
    if group not in ("train", "test") or machine not in MACHINES:
        raise ValueError("unexpected source requested")
    rel = f"ServerMachineDataset/{group}/{machine}.txt"
    path = root / rel
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 22_000_000:
        raise ValueError("missing or oversized source")
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], timeout=20)
    if git("hash-object", "--no-filters", rel) != git("rev-parse", f"{REV}:{rel}"):
        raise ValueError("input differs from frozen source")
    with path.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
        f.seek(0)
        x = np.loadtxt(f, delimiter=",")
    if x.ndim != 2 or x.shape[1] != 38 or not 128 <= len(x) <= 50_000:
        raise ValueError("invalid publisher time/channel axes")
    return x, digest


def _predict(source: Path, out: Path) -> str:
    rows = {}
    for name in MACHINES:
        train, train_hash = read(source, "train", name)
        cut = 2 * len(train) // 3
        cpu = time.process_time()
        wall = time.perf_counter()
        model = NormalSubspace.fit(train[:cut])
        cal = model.scores(train[cut:])
        threshold = np.quantile(cal, .99, axis=0, method="higher")
        cx = (cal > threshold).sum(axis=0)
        x, test_hash = read(source, "test", name)
        score = model.scores(x)
        flags = score > threshold
        dest = out / f"{name}.npy"
        with dest.open("xb") as f:
            np.save(f, np.column_stack((score, flags)), allow_pickle=False)
        with dest.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        rows[name] = dict(train_sha256=train_hash, input_sha256=test_hash,
                          prediction_sha256=digest, fit_rows=cut, calibration_rows=len(cal),
                          test_rows=len(x), thresholds=threshold.tolist(),
                          calibration_points_above_cut=cx.astype(int).tolist(),
                          retained_components=model.basis.shape[1],
                          fitted_array_bytes=sum(a.nbytes for a in vars(model).values()),
                          compute_and_io_cpu_seconds=time.process_time()-cpu,
                          compute_and_io_wall_seconds=time.perf_counter()-wall)
    import resource

    report = dict(source=REV, machines=rows, column_order=[
        "baseline_score", "candidate_score", "baseline_flag", "candidate_flag"],
        max_process_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        promotion_eligible=False, real_world_effect_authorized=False)
    path = out / "manifest.json"
    path.write_text(json.dumps(report, sort_keys=True, indent=2, allow_nan=False) + "\n")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(source: Path, out: Path) -> None:
    """Do not advertise any population until all three source digests, models and exports succeed."""
    if out.exists():
        raise FileExistsError(out)
    with TemporaryDirectory(prefix=".smd-export-", dir=out.parent) as stage:
        staged = Path(stage)
        digest = _predict(source, staged)
        out.mkdir(exist_ok=False)
        # Link the manifest last, never overwrite any existing file. Its
        # digests are the sole completion signal, not a directory name.
        for name in MACHINES:
            link(staged / f"{name}.npy", out / f"{name}.npy")
        link(staged / "manifest.json", out / "manifest.json")
    print("Predictions pinned:", digest)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("new_output", type=Path)
    args = p.parse_args()
    run(args.source, args.new_output)
