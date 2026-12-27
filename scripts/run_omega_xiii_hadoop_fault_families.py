"""Does published development fault-family supervision improve physical job detection?"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from sklearn.feature_extraction import DictVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score
from sklearn.naive_bayes import ComplementNB
from sklearn.preprocessing import normalize

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import itertools

from backend.evaluation.calibration_boundary import above_normal_max
from backend.evaluation.session_features import job_features
from scripts.run_omega_xiii_nab import counts
from scripts.run_omega_xiii_sessions import operating_point, read_rows


def features(seqs):
    job_features(seqs)  # validates budget and grammar before building any terms
    presence = Counter()
    n = len(seqs)
    for seq in seqs:
        # Intermediate and terminal motifs have different meanings in a job.
        terms = {"end:" + ":".join(seq[-3:]), "start:" + ":".join(seq[:3])}
        terms.update("token:" + i for i in set(seq))
        terms.update("edge:" + a + ":" + b for a, b in itertools.pairwise(seq))
        terms.update(
            "triple:" + a + ":" + b + ":" + c for a, b, c in zip(seq, seq[1:], seq[2:])
        )
        presence.update(terms)
    out = {}
    for term, count in presence.items():
        out["presence:" + term] = 1.0
        out["frequency:" + term] = float(np.sqrt(count / n))
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    prior = json.loads(
        (
            ROOT / "docs/engineering/TITAN_OMEGA_XIII_OPENSTACK_HADOOP_RECOVERY.json"
        ).read_text()
    )["hadoop"]
    tr, va, te = (prior["ids"][k] for k in ["dev", "validation", "evaluation"])
    jobs = defaultdict(list)
    binary = {}
    families = {}
    hashes = {}
    for name, want in prior["data_hashes"].items():
        f = a.root / name
        with f.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != want:
                raise ValueError("changed source")
        for container, seq in read_rows(f):
            k = container.split("/")[0]
            jobs[k].append(seq)
            binary[k] = int(name == "hadoop_test_abnormal")
    # Family names are supervision only on training jobs; inference never
    # consumes the family, dataset filename, job timestamp, or application ID.
    for target in ("disk_full", "machine_down", "network_disconnection"):
        path = a.root / ("hadoop_test_abnormal_" + target)
        with path.open("rb") as reader:
            hashes[target] = hashlib.file_digest(reader, "sha256").hexdigest()
        for name, _ in read_rows(path):
            k = name.split("/")[0]
            if k in tr and families.setdefault(k, target) != target:
                raise ValueError("ambiguous source family")
    train_group = [families.get(k, "normal") for k in tr]
    if any(
        (label != "normal") != bool(binary[k])
        for k, label in zip(tr, train_group, strict=True)
    ):
        raise ValueError("missing fault family")
    v = DictVectorizer()
    x = v.fit_transform([features(jobs[k]) for k in tr])
    val = v.transform([features(jobs[k]) for k in va])
    valid = np.asarray([binary[k] for k in va])
    methods = {}
    for name, model in [
        ("family_nb", ComplementNB(alpha=0.5)),
        (
            "family_lr",
            LogisticRegression(
                C=2, class_weight="balanced", max_iter=200, random_state=42
            ),
        ),
    ]:
        model.fit(x, train_group)
        methods[name] = (model, list(model.classes_).index("normal"))
    normal = np.asarray([t == "normal" for t in train_group])

    def score_all(z):
        result = {k: 1 - clf.predict_proba(z)[:, i] for k, (clf, i) in methods.items()}
        # Nearest category support prevents treating a distant normal example
        # as necessarily faulty if it is also distant from every observed fault.
        sim = (normalize(z) @ normalize(x).T).toarray()
        nn = sim[:, normal].max(axis=1)
        pp = sim[:, ~normal].max(axis=1)
        result["relative_exemplar"] = (pp - nn + 1) / 2
        return result

    trials = {}
    for k, scores in score_all(val).items():
        t, f1 = operating_point(valid, scores)
        trials[k] = {
            "threshold": t,
            "val_f1": f1,
            "val_ap": float(average_precision_score(valid, scores)),
        }
    winner = max(trials, key=lambda k: (trials[k]["val_f1"], trials[k]["val_ap"]))
    z = v.transform([features(jobs[k]) for k in te])
    sc = score_all(z)[winner]
    y = np.asarray([binary[k] for k in te])
    pred = sc >= trials[winner]["threshold"]
    # A priori lower endpoint: all validation normals remain negative. This
    # does not use the smallest positive score or any test threshold tuning.
    selected_val = score_all(val)[winner]
    normal_cutoff = above_normal_max(selected_val[valid == 0])
    output = {
        "normal_only_boundary": {
            "threshold": normal_cutoff,
            "calibration_normals": int((valid == 0).sum()),
            "validation": counts(valid, selected_val >= normal_cutoff),
            "evaluation": counts(y, sc >= normal_cutoff),
            "caveat": "Only two validation normal jobs; no prospective FPR guarantee.",
        },
        "population": "Same 18 exposed physical test jobs; no frozen XII equivalence. No other job data used for fitting.",
        "development_families": dict(Counter(train_group)),
        "family_source_sha256": hashes,
        "method": "Incomplete term frequencies may behave differently from aggregated token counts; use presence and within-job support of motifs across per-container sequences. Two models use publisher fault-family labels only for dev.",
        "val_trials": trials,
        "selected": winner,
        "candidate": counts(y, pred),
        "candidate_ap": float(average_precision_score(y, sc)),
        "evaluation_ids": te,
        "incumbent": prior["incumbent"],
        "production_promotion": False,
    }
    a.out.write_text(json.dumps(output, indent=2, allow_nan=False) + "\n")
    print(output["candidate"], output["candidate_ap"], flush=True)


if __name__ == "__main__":
    main()
