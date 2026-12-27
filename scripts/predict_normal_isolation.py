"""Read only the named 12 SHA-verified local source objects; produce outcome-free ranks/flags."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
from pathlib import Path
from time import process_time

import numpy as np

from backend.evaluation.normal_subspace import NormalSubspace
from backend.evaluation.past_window_isolation import fit_isolation, isolation_scores

PROTOCOL = Path(__file__).resolve().parents[1] / "docs/engineering/omega_xv_intelligence/isolation_protocol.json"


def load(root: Path, key: str, oid: str):
    path = root / key
    size = path.stat().st_size
    if root.resolve() not in path.resolve().parents or path.is_symlink() or not 0 < size <= 22_000_000:
        raise ValueError("unexpected source file or size")
    with path.open("rb") as stream:
        payload = stream.read(22_000_001)
    if len(payload) != size:
        raise ValueError("source changed while taking a bounded snapshot")
    git = hashlib.sha1(b"blob " + str(size).encode("ascii") + b"\0", usedforsecurity=False)
    git.update(payload)
    if git.hexdigest() != oid:
        raise ValueError("source differs from pinned publisher tree")
    strong = hashlib.sha256(payload)
    values = np.loadtxt(io.BytesIO(payload), delimiter=",")
    if values.ndim != 2 or values.shape[1] != 38 or not 384 <= len(values) <= 50_000:
        raise ValueError("unexpected published machine schema")
    return values, strong.hexdigest()


def _paired(values, control, forest):
    return np.column_stack((control.scores(values)[:, 0], isolation_scores(values, control, forest)))


def run(root: Path, dest: Path) -> None:
    import sklearn

    frozen = PROTOCOL.read_bytes()
    spec = json.loads(frozen)
    machines = {}
    for roster in spec["splits"].values():
        for name in roster:
            sources = {}
            data = {}
            for part in ("train", "test"):
                key = f"ServerMachineDataset/{part}/{name}.txt"
                data[part], sources[part] = load(root, key, spec["source_blob_oids"][key])
            train, test = data["train"], data["test"]
            cut = 2 * len(train) // 3
            start = process_time()
            control = NormalSubspace.fit(train[:cut])
            forest = fit_isolation(train[:cut], control)
            calibration = _paired(train[cut:], control, forest)
            threshold = np.quantile(calibration, .99, axis=0, method="higher")
            result = _paired(test, control, forest)
            if not np.isfinite(result).all():
                raise ValueError("nonfinite candidate output")
            output = dest / (name + ".npy")
            with output.open("xb") as stream:
                np.save(stream, np.column_stack((result, result > threshold)), allow_pickle=False)
            with output.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            machines[name] = dict(source_sha256=sources, threshold=threshold.tolist(), fit_rows=cut,
                                  cal_rows=len(calibration), test_rows=len(test), prediction_sha256=digest,
                                  model_score_cpu_s=process_time()-start)
            print(name, len(test), digest, flush=True)
    receipt = {"spec_sha256": hashlib.sha256(frozen).hexdigest(), "revision": spec["revision"],
               "splits": spec["splits"], "machines": machines, "sklearn": sklearn.__version__,
               "python": sys.version.split()[0], "numpy": np.__version__, "promotion_eligible": False}
    with (dest / "predictions.json").open("x") as stream:
        json.dump(receipt, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", type=Path)
    ap.add_argument("destination", type=Path)
    args = ap.parse_args()
    run(args.source, args.destination)
