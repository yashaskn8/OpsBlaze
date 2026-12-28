"""Local, research-only SMD comparison. Run with the project root on PYTHONPATH."""

import hashlib
import io
import json
import sys
from pathlib import Path
from time import process_time

import numpy as np
from scipy.signal import lfilter

from backend.evaluation.normal_subspace import NormalSubspace, _top, _values
from scripts.score_smd_subspace_pairs import evaluate

ARCHIVE = Path("docs/engineering")
PINS = json.loads((ARCHIVE / "OMEGA_XV_SMD_TEMPORAL_PREDICTIONS.json").read_bytes())
RESULTS = json.loads((ARCHIVE / "OMEGA_XV_SMD_TEMPORAL_TRANSFER_RESULTS.json").read_bytes())


def load(root: Path, machine: str, role: str, split: str) -> np.ndarray:
    path = root / f"{machine}-{role}.txt"
    with path.open("rb") as stream:
        data = stream.read(22_000_001)
    if not 0 < len(data) <= 22_000_000:
        raise ValueError("invalid source length")
    if role == "test_label":
        expected = RESULTS[split]["label_sha256"][machine]
        actual = hashlib.sha256(data).hexdigest()
    else:
        # Git publisher blob identity, never used for authorization.
        expected = PINS["git_input_blob_hashes"][f"ServerMachineDataset/{role}/{machine}.txt"]
        actual = hashlib.sha1(f"blob {len(data)}".encode() + bytes([0]) + data,
                              usedforsecurity=False).hexdigest()
    if actual != expected:
        raise ValueError("archive mismatch")
    array = np.loadtxt(io.BytesIO(data), delimiter=",")
    if role == "test_label":
        if array.ndim != 1 or not np.isin(array, [0, 1]).all():
            raise ValueError("invalid label axis")
        return array.astype(bool)
    if array.ndim != 2 or array.shape[1] != 38:
        raise ValueError("invalid sensor axis")
    return _values(array)


def persistence(model: NormalSubspace, values: np.ndarray) -> np.ndarray:
    """Combine sustained deviation with departures from the normal channel subspace."""
    x = _values(values)
    if x.shape[1] != len(model.median):
        raise ValueError("different channel roster")
    z = np.clip((x - model.median) / model.scale, -8, 8)
    centered = z - model.center
    residual = centered - (centered @ model.basis) @ model.basis.T
    departures = np.clip(residual / model.residual_scale, -8, 8)
    # Accumulate signed evidence before taking magnitudes. This discounts
    # short reversals without consulting the next observation.
    slow = _top(lfilter([0.04], [1, -0.96], z, axis=0))
    fast = _top(lfilter([0.2], [1, -0.8], departures, axis=0))
    return np.maximum(slow, fast)


def predict(train: np.ndarray, test: np.ndarray):
    stop = 2 * len(train) // 3
    model = NormalSubspace.fit(train[:stop])
    arms = {}
    for name, fn in (("marginal", lambda m, x: m.scores(x)[:, 0]), ("persistence", persistence)):
        calibration = fn(model, train[stop:])
        threshold = float(np.quantile(calibration, 0.99, method="higher"))
        start = process_time()
        score = fn(model, test)
        elapsed = process_time() - start
        np.testing.assert_allclose(score[:128], fn(model, test[:128]), rtol=1e-12, atol=1e-12)
        arms[name] = (score, score > threshold, threshold, elapsed)
    return arms


def run(root: Path, split: str) -> dict:
    arms = {}
    for machine in PINS[split + "_ids"]:
        train, test = (load(root, machine, role, split) for role in ("train", "test"))
        arms[machine] = predict(train, test)
    outcomes = {}
    for machine, predictions in arms.items():
        truth = load(root, machine, "test_label", split)
        outcomes[machine] = {}
        for name, (scores, flags, threshold, elapsed) in predictions.items():
            if truth.shape != flags.shape:
                raise ValueError("unpaired observations")
            stats = evaluate(truth, scores, flags)
            if name == "marginal":
                reference = RESULTS[split]["machines"][machine]["marginal"]
                if any(stats[k] != reference[k] for k in ("tp", "fp", "tn", "fn")):
                    raise ValueError("incumbent mismatch")
            outcomes[machine][name] = dict(stats, threshold=threshold, inference_cpu_s=elapsed,
                                            prediction_sha256=hashlib.sha256(flags.tobytes()).hexdigest())
    return outcomes


if __name__ == "__main__":
    report = {split: run(Path(sys.argv[1]), split) for split in ("dev", "held")}
    print(json.dumps(report, sort_keys=True, allow_nan=False))
