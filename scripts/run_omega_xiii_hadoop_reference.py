"""Compare multiple-instance container references on the identical 18 physical evaluation jobs."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.evaluation.container_reference import ContainerReference
from scripts.run_omega_xiii_nab import counts
from scripts.run_omega_xiii_sessions import operating_point, read_rows


def main():
    p = argparse.ArgumentParser()
    p.add_argument("hadoop", type=Path)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    previous = json.loads(
        (
            ROOT / "docs/engineering/TITAN_OMEGA_XIII_OPENSTACK_HADOOP_RECOVERY.json"
        ).read_text()
    )["hadoop"]
    jobs = defaultdict(list)
    labels = {}
    seen = set()
    for name, want in previous["data_hashes"].items():
        f = a.hadoop / name
        with f.open("rb") as reader:
            if hashlib.file_digest(reader, "sha256").hexdigest() != want:
                raise ValueError("source hash mismatch")
        for container, seq in read_rows(f):
            job = container.split("/")[0]
            y = int(name == "hadoop_test_abnormal")
            if container in seen or labels.setdefault(job, y) != y:
                raise ValueError("ambiguous container labels")
            seen.add(container)
            jobs[job].append(seq)
    train, val, test = (previous["ids"][k] for k in ["dev", "validation", "evaluation"])
    if set(train) | set(val) | set(test) != jobs.keys() or len(jobs) != sum(
        map(len, [train, val, test])
    ):
        raise ValueError("split identity mismatch")
    model = ContainerReference()
    model.fit({k: jobs[k] for k in train}, {k: labels[k] for k in train})
    x = np.stack([model.features(jobs[k], exclude=k) for k in train])
    vy = np.array([labels[k] for k in val])
    v = np.stack([model.features(jobs[k]) for k in val])
    classifier = make_pipeline(
        StandardScaler(),
        LogisticRegression(
            C=0.2, class_weight="balanced", max_iter=300, random_state=42
        ),
    )
    classifier.fit(x, [labels[k] for k in train])

    def scores(z):
        return np.column_stack((z[:, 1], z[:, 2], classifier.predict_proba(z)[:, 1]))

    sv = scores(v)
    trials = []
    names = [
        "worst_3_containers",
        "90th_percentile_container",
        "multiple_instance_logistic",
    ]
    for i, name in enumerate(names):
        threshold, f1 = operating_point(vy, sv[:, i])
        trials.append(
            {
                "method": name,
                "threshold": threshold,
                "f1": f1,
                "validation": counts(vy, sv[:, i] >= threshold),
                "ap": float(average_precision_score(vy, sv[:, i])),
            }
        )
    i = max(range(len(trials)), key=lambda j: (trials[j]["f1"], trials[j]["ap"]))
    sc = scores(np.stack([model.features(jobs[k]) for k in test]))[:, i]
    y = np.array([labels[k] for k in test])
    pred = sc >= trials[i]["threshold"]
    result = {
        "population": "Identical 55 labeled jobs and identical 18 evaluation IDs. Only 4 evaluation normals. Not original missing XII 16 jobs or an unseen qualification.",
        "data_hashes": previous["data_hashes"],
        "ids": previous["ids"],
        "method": "Fit development-only, IDF-weighted 1/2/3-gram container signatures and nearest normal containers. Exclude each training job's own reference containers. Aggregate one outcome per physical job. Validation selects classifier/operating point under 5% validation FPR.",
        "trials": trials,
        "chosen": names[i],
        "incumbent": previous["incumbent"],
        "prior_sparse_candidate": previous["candidate"]["evaluation"],
        "candidate": counts(y, pred),
        "ap": float(average_precision_score(y, sc)),
        "evaluation_predictions": [
            {"id": k, "predicted": int(p), "actual": int(t), "score": float(s)}
            for k, p, t, s in zip(test, pred, y, sc, strict=True)
        ],
        "promotion_eligible": False,
    }
    a.out.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    print(result["candidate"], result["ap"])


if __name__ == "__main__":
    main()
