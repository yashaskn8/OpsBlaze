"""Compare models on the same labeled Hadoop jobs, and audit OpenStack label scope."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from sklearn.ensemble import ExtraTreesClassifier
from sklearn.feature_extraction import DictVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.evaluation.session_features import job_features
from backend.telemetry_intelligence import run_hadoop_generalization
from scripts.run_omega_xiii_nab import counts, frontier

PUBLISHER_HASHES = {
    "hadoop_loghub/hadoop_train": "9f927a080013c27dead4d66f9be5e3510d0a070d79e5228cb96c8adc23090917",
    "hadoop_loghub/hadoop_test_normal": "95c59fd2e76b54330b99262ea9a22909f94637e3dc059e55f403f74f59c2fcc6",
    "hadoop_loghub/hadoop_test_abnormal": "6c772e45128e0f1c75218aec4840d009545d1e06706bf73d6476384f227accd6",
    "openstack_loghub/openstack_train": "536b677fe334eb718eb8651f325631c4ea99681a06706292969b4b38a003cb12",
    "openstack_loghub/openstack_test_normal": "560f62db7cbb3ecaff2d631dc32e8fd8c5a57387866bc6f12894b073a3804b05",
    "openstack_loghub/openstack_test_abnormal": "d112e3592a48d36404688e532bfa8f6b9231cf3edf569071a6bb6d0925a686ef",
    "openstack_parisakalaki/openstack_train": "882fde5f9ee88fc6c04bda5d16cb181b501918698915ace1a657d50036ffd518",
    "openstack_parisakalaki/openstack_test_normal": "9fd7c4dc982879a62dfe96e3eacb88f9ca58f60bf63e840e9db127302447c000",
    "openstack_parisakalaki/openstack_test_abnormal": "031f6dfc48fe54ab596b4cb84f556b5f96b2c3803aabd2d6389e754577d72666",
}


def publisher_digest(path: Path) -> str:
    expected = PUBLISHER_HASHES.get(f"{path.parent.name}/{path.name}")
    if expected is None or path.stat().st_size > 32 * 1024**2:
        raise ValueError("unexpected or oversized publisher sequence input")
    with path.open("rb") as f:
        observed = hashlib.file_digest(f, "sha256").hexdigest()
    if observed != expected:
        raise ValueError("publisher sequence file differs from its pinned source")
    return observed


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


def read_rows(path):
    if path.stat().st_size > 32 * 1024**2:
        raise ValueError("excessive input file")
    for raw in path.read_text().splitlines():
        name, sep, body = raw.partition(",")
        if not sep or not name or not body.strip():
            raise ValueError("malformed sequence")
        yield name, body.split()


def operating_point(y, s):
    th, tp, fp, tn, fn = frontier(y, s)
    feasible = np.flatnonzero(fp <= 0.05 * (fp + tn))
    f1 = 2 * tp / np.maximum(1, 2 * tp + fp + fn)
    i = feasible[np.argmax(f1[feasible])]
    return float(th[i]), float(f1[i])


def hadoop(root):
    jobs = defaultdict(list)
    labels = {}
    seen = set()
    manifest = {}
    for filename, label in [
        ("hadoop_train", 0),
        ("hadoop_test_normal", 0),
        ("hadoop_test_abnormal", 1),
    ]:
        p = root / filename
        manifest[filename] = publisher_digest(p)
        for name, seq in read_rows(p):
            if name in seen:
                raise ValueError("repeated container identity")
            seen.add(name)
            job = name.split("/")[0]
            if not re.fullmatch(r"application_\d+_\d+", job):
                raise ValueError("invalid application ID")
            if labels.setdefault(job, label) != label:
                raise ValueError("one physical job has contradictory labels")
            jobs[job].append(seq)
    # Pool official train/test containers by physical job BEFORE splitting:
    # multiple containers of one job are not independent cases.
    splits = [[], [], []]
    for target in (0, 1):
        names = sorted(
            (k for k in jobs if labels[k] == target),
            key=lambda s: digest("job-v1:" + s),
        )
        a, b = len(names) // 2, int(len(names) * 0.7)
        for dest, src in zip(splits, (names[:a], names[a:b], names[b:])):
            dest.extend(src)
    if len(set().union(*map(set, splits))) != sum(map(len, splits)):
        raise ValueError("job leakage")

    def old(k):
        hist = Counter(tok for seq in jobs[k] for tok in seq)
        return {
            "case_id": k,
            "label_is_anomaly": labels[k],
            "total_lines": hist.total(),
            "container_count": len(jobs[k]),
            "distinct_templates": len(hist),
            "top_templates": {f"event_{s}": v for s, v in hist.most_common(20)},
        }

    incumbent = run_hadoop_generalization(*[[old(k) for k in ids] for ids in splits])
    xs = [[job_features(jobs[k]) for k in ids] for ids in splits]
    train, val, test = [np.array([labels[k] for k in ids]) for ids in splits]
    vec = DictVectorizer()
    xd = vec.fit_transform(xs[0])
    xv = vec.transform(xs[1])
    candidates = {
        "logistic": LogisticRegression(
            C=5, class_weight="balanced", max_iter=500, random_state=42
        ),
        "extra_trees": ExtraTreesClassifier(
            n_estimators=100,
            min_samples_leaf=1,
            class_weight="balanced",
            n_jobs=1,
            random_state=42,
        ),
    }
    fitted = {}
    for name, model in candidates.items():
        model.fit(xd, train)
        v = model.predict_proba(xv)[:, 1]
        th, f = operating_point(val, v)
        fitted[name] = {"val": counts(val, v >= th), "threshold": th, "f1": f}
    winner = max(fitted, key=lambda n: fitted[n]["f1"])
    th = fitted[winner]["threshold"]
    sc = candidates[winner].predict_proba(vec.transform(xs[2]))[:, 1]
    return {
        "actual_jobs": len(jobs),
        "containers": len(seen),
        "data_hashes": manifest,
        "primary_metric_unit": "one physical MapReduce application, not container; newly pinned job split, not original missing frozen JSONL",
        "split_method": "stratify binary target; within each class deterministic hash of job ID using salt job-v1; 50/20/30. No ID is an inference feature.",
        "ids": dict(zip(("dev", "validation", "evaluation"), splits)),
        "incumbent": {
            "method": incumbent["selected_model_by_val_only"],
            "evaluation": incumbent["selected_heldout_metrics"],
            "representation_limit": "Existing XII classifier on numeric event tokens + job size; raw severity and durations absent for both algorithms.",
        },
        "candidates": fitted,
        "candidate": {
            "method": winner,
            "evaluation": counts(test, sc >= th),
            "ap": float(average_precision_score(test, sc)),
            "predictions": [
                {
                    "job": k,
                    "label": int(y),
                    "score": float(s),
                    "predicted": int(s >= th),
                }
                for k, y, s in zip(splits[2], test, sc)
            ],
        },
        "limitations": "Tiny number of normal jobs. Historical exposed replay only, not unseen or independent production evidence.",
    }


def os_audit(root):
    data = {}
    for corpus in ("openstack_loghub", "openstack_parisakalaki"):
        seen = set()
        byfile = {}
        for name in (
            "openstack_train",
            "openstack_test_normal",
            "openstack_test_abnormal",
        ):
            p = root / corpus / name
            rows = list(read_rows(p))
            ids = {k for k, _ in rows}
            if ids & seen or len(ids) != len(rows):
                raise ValueError("duplicate VM identity")
            seen.update(ids)
            byfile[name] = {
                "VMs": len(rows),
                "distinct_complete_token_traces": len({tuple(v) for _, v in rows}),
                "sha256": publisher_digest(p),
            }
        data[corpus] = byfile
    return {
        "source_counts": data,
        "label_adjudication": "AIT openstack_parse.py lines 29-34 and 65-70 assigns Anomaly to ALL VMs in fault-run source logs. 198 LogHub VMs in their positive file are not the original four independently marked VMs. These source labels cannot establish instance-level recall. The second corpus also labels source runs, not independently adjudicated VM outcomes.",
        "result": "UNMEASURED on adequate independently labeled VM population",
        "original_xii": "1 of 3 positive heldback VMs, FP 2 of 620; preserved archived result, not evidence from these replacement labels.",
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("dataset", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument(
        "--timing-report",
        type=Path,
        help="Link the independently replayed, pinned original VM archive result.",
    )
    args = p.parse_args()
    out = {
        "source": "https://github.com/ait-aecid/anomaly-detection-log-datasets/tree/5296693689e855576689ee0b98ea497bf7d8f513",
        "source_publication": "https://doi.org/10.1145/3660768",
        "data_policy": "Offline analysis only; no raw log or event sequence redistributed.",
        "hadoop": hadoop(args.dataset / "hadoop_loghub"),
        "openstack": os_audit(args.dataset),
        "raw_archive_failure": "The three official LogHub Zenodo raw downloads returned HTTP 403 here. No access restriction bypassed.",
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
    }
    if args.timing_report:
        raw = args.timing_report.read_bytes()
        replay = json.loads(raw)
        if (
            replay.get("test_id_sha256")
            != "c14f65aed5c69ea331c7808db799526615cc4495ea3322e97e46fb288d701141"
            or replay["split_n"] != [1032, 414, 623]
        ):
            raise ValueError("timing receipt did not use original VM population")
        out["openstack"]["original_raw_paired_replay"] = {
            "artifact": args.timing_report.name,
            "sha256": hashlib.sha256(raw).hexdigest(),
            **{
                k: replay[k]
                for k in [
                    "incumbent",
                    "candidate",
                    "candidate_ap",
                    "split_n",
                    "temporal_audit",
                    "upper_generalization_limit",
                ]
            },
        }
    out["related_replay_artifacts"] = [
        "TITAN_OMEGA_XIII_OPENSTACK_TIMING_REPLAY.json",
        "TITAN_OMEGA_XIII_OPENSTACK_REFERENCE_REPLAY.json",
        "TITAN_OMEGA_XIII_OPENSTACK_DURATION_REPLAY.json",
        "TITAN_OMEGA_XIII_HADOOP_REFERENCE_REPLAY.json",
        "TITAN_OMEGA_XIII_HADOOP_FAULT_FAMILY_REPLAY.json",
    ]
    args.out.write_text(json.dumps(out, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
