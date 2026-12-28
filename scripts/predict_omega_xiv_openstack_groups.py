"""Offline-only evaluation of completed controlled experiments; cannot reach any estate."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import tempfile
import time
from os import link

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

from backend.evaluation.multivariate_residual import operating_point
from scripts.partition_omega_xiv_openstack import REV, WORKLOADS, partition, source_counts


def bounded_json(path: Path, cap: int):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > cap:
        raise ValueError("unexpected or oversized evaluation file")
    return json.loads(path.read_text())


def training_weights(groups: list[str], truth: np.ndarray) -> np.ndarray:
    """Equal total initial weight per signature, then equalize the two class masses."""
    if (truth.ndim != 1 or truth.dtype != np.dtype(bool) or len(groups) != len(truth)
            or not 2 <= len(groups) <= 50_000):
        raise ValueError("need aligned binary development truth")
    _, inverse, counts = np.unique(groups, return_inverse=True, return_counts=True)
    weights = 1.0 / counts[inverse]
    for label in (True, False):
        mask = truth == label
        if not mask.any():
            raise ValueError("insufficient fitting classes; workload unqualified")
        weights[mask] /= weights[mask].sum()
    return weights * (len(truth) / 2)


def assess(root: Path, dev: Path, manifest: dict, workload: str, stage: Path) -> dict:
    x = source_counts(root, workload)
    rows = partition(workload, x)
    if manifest["workloads"][workload] != rows:
        raise ValueError("evaluation population differs from prospectively frozen groups")
    groups = [r["group"] for r in rows]
    subset = np.asarray([r["split"] for r in rows])
    fit, cal, held = (np.flatnonzero(subset == key) for key in ("fit", "cal", "test"))
    if not all(map(len, (fit, cal, held))):
        raise ValueError("workload has an empty preregistered partition")
    labels = bounded_json(dev / f"{workload}.json", 4_000_000)
    dev_ids = {str(int(i)) for i in np.r_[fit, cal]}
    if not isinstance(labels, dict) or set(labels) != dev_ids:
        raise ValueError("missing DEV labels or held label keys in development projection")
    if any(type(y) is not int or y not in (0, 1) for y in labels.values()):
        raise ValueError("invalid projected binary failure class")
    fit_truth, cal_truth = (np.array([bool(labels[str(i)]) for i in ids]) for ids in (fit, cal))
    weight = training_weights([groups[i] for i in fit], fit_truth)
    features = np.log1p(x)
    scale = StandardScaler().fit(features[fit], sample_weight=weight)
    z = scale.transform(features)
    models = (
        LogisticRegression(max_iter=500, random_state=42),
        HistGradientBoostingClassifier(max_iter=80, max_leaf_nodes=15, min_samples_leaf=5,
                                       learning_rate=.07, l2_regularization=1.0,
                                       early_stopping=False, random_state=42),
    )
    scores, flags, cutoffs, seconds = [], [], [], []
    for model in models:
        cpu = time.process_time()
        model.fit(z[fit], fit_truth, sample_weight=weight)
        cutoff = operating_point(model.predict_proba(z[cal])[:, 1], cal_truth)
        score = model.predict_proba(z[held])[:, 1]
        scores.append(score)
        flags.append(score >= cutoff)
        cutoffs.append(cutoff if np.isfinite(cutoff) else None)
        seconds.append(time.process_time() - cpu)
    file = stage / f"{workload}.npy"
    with file.open("xb") as f:
        np.save(f, np.column_stack((held, *scores, *flags)), allow_pickle=False)
    return dict(rows=len(x), channels=x.shape[1], fit=len(fit), calibration=len(cal),
                test=len(held), unique_groups=[len({groups[i] for i in ids}) for ids in (fit, cal, held)],
                cutoff=cutoffs, fit_infer_cpu_seconds=seconds,
                prediction_sha256=hashlib.sha256(file.read_bytes()).hexdigest())


def run(root: Path, dev: Path, group_path: Path, out: Path) -> None:
    # Keep the Linux RSS receipt mandatory for publication, independent of portable scoring.
    import resource

    if out.exists():
        raise FileExistsError(out)
    manifest = bounded_json(group_path, 15_000_000)
    if manifest.get("publisher_revision") != REV or set(manifest["workloads"]) != set(WORKLOADS):
        raise ValueError("incorrect source or workload roster")
    with tempfile.TemporaryDirectory(prefix=".os-replay-", dir=out.parent) as stage_dir:
        stage = Path(stage_dir)
        result = {w: assess(root, dev, manifest, w, stage) for w in WORKLOADS}
        receipt = dict(source_revision=REV, workloads=result, promotion_eligible=False,
                       real_world_effect_authorized=False, max_process_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                       partition_sha256=hashlib.sha256(group_path.read_bytes()).hexdigest(),
                       columns=["source_row", "logistic_score", "hgb_score", "logistic_flag", "hgb_flag"])
        seal = stage / "manifest.json"
        seal.write_text(json.dumps(receipt, sort_keys=True, indent=2, allow_nan=False) + "\n")
        out.mkdir(exist_ok=False)
        for w in WORKLOADS:
            link(stage / f"{w}.npy", out / f"{w}.npy")
        link(seal, out / "manifest.json")
        print("prediction manifest SHA256", hashlib.sha256(seal.read_bytes()).hexdigest())


if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "development_labels", "partition", "new_output"):
        a.add_argument(name, type=Path)
    opts = a.parse_args()
    run(opts.source, opts.development_labels, opts.partition, opts.new_output)
