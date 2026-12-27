"""Frozen development and validation-selected line/context ensemble, exposed research only."""

import argparse
import csv
import hashlib
import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from sklearn.feature_extraction.text import CountVectorizer, TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.evaluation.exemplar_log_detector import (
    ContrastiveExemplars,
    LogObservation,
)
from scripts.run_omega_xiii_bgl_exemplars import counts


def evaluate(path: Path):
    groups = defaultdict(list)
    with path.open() as f:
        for row in csv.DictReader(f):
            groups[int(row["Timestamp"]) // 300].append(
                (
                    LogObservation(row["Level"], row["Component"], row["Content"]),
                    int(row["Label"] != "-"),
                )
            )
    keys = sorted(groups)
    n = len(keys)
    train, val, test = keys[: n // 2], keys[n // 2 : int(n * 0.7)], keys[int(n * 0.7) :]

    def rows(g):
        return [o for k in g for o, _ in groups[k]]

    def targets(g):
        return np.array([any(y for _, y in groups[k]) for k in g], dtype=int)

    # Full window bag over normalized *distinct* messages: repeated benign lines cannot dilute rare text.
    def window_docs(g):
        return [" ".join(sorted({o.text() for o, _ in groups[k]})) for k in g]

    obs = rows(train)
    labels = np.array([y for k in train for _, y in groups[k]])
    # Supervised log-count-ratio reweighting followed by regularized logistic margin.
    line = CountVectorizer(binary=True, ngram_range=(1, 2), max_features=8192)
    x = line.fit_transform([o.text() for o in obs])
    positive = np.asarray(x[labels == 1].sum(axis=0)).ravel() + 1
    negative = np.asarray(x[labels == 0].sum(axis=0)).ravel() + 1
    ratio = np.log((positive / positive.sum()) / (negative / negative.sum()))
    clf = LogisticRegression(
        C=1, class_weight="balanced", random_state=19, max_iter=400
    ).fit(x.multiply(ratio), labels)
    window = TfidfVectorizer(ngram_range=(1, 2), max_features=4096, sublinear_tf=True)
    wclf = LogisticRegression(
        C=1, class_weight="balanced", random_state=19, max_iter=400
    ).fit(window.fit_transform(window_docs(train)), targets(train))
    exemplar = ContrastiveExemplars("char_wb")
    exemplar.fit(obs, labels.tolist())

    def channels(g):
        data = rows(g)
        s = clf.predict_proba(line.transform([o.text() for o in data]).multiply(ratio))[
            :, 1
        ]
        idx = np.r_[0, np.cumsum([len(groups[k]) for k in g])[:-1]].astype(int)
        return np.column_stack(
            (
                np.maximum.reduceat(s, idx),
                wclf.predict_proba(window.transform(window_docs(g)))[:, 1],
                (np.maximum.reduceat(exemplar.scores(data), idx) + 1) / 2,
            )
        )

    # Fixed balloted weight schemes: line, window, exemplar, equal pairs and equal triple.
    vs = channels(val)
    vy = targets(val)
    candidates = []
    for w in (
        (1, 0, 0),
        (0, 1, 0),
        (0, 0, 1),
        (1, 1, 0),
        (1, 0, 1),
        (0, 1, 1),
        (1, 1, 1),
    ):
        s = vs @ w / sum(w)
        v = np.unique(s)
        cuts = np.r_[
            np.nextafter(v[0], -np.inf),
            (v[:-1] + v[1:]) / 2,
            np.nextafter(v[-1], np.inf),
        ]
        feasible = [(counts(vy, s >= cut), float(cut)) for cut in cuts]
        m, cut = max(
            (r for r in feasible if r[0]["fpr"] <= 0.002),
            key=lambda z: (z[0]["f1"], z[1]),
        )
        candidates.append(
            {
                "weights": w,
                "validation": m,
                "threshold": cut,
                "validation_ap": float(average_precision_score(vy, s)),
            }
        )
    best = max(
        candidates,
        key=lambda z: (z["validation"]["f1"], z["validation_ap"], -sum(z["weights"])),
    )
    # The last 30% is never used for choosing weights, cutoff or training.
    ts = channels(test) @ best["weights"] / sum(best["weights"])
    ty = targets(test)
    pred = ts >= best["threshold"]
    return {
        "schema": "opsblaze/bgl-exposed-fusion-v1",
        "source_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "cohorts": [
            {
                "windows": len(g),
                "id_sha256": hashlib.sha256(json.dumps(g).encode()).hexdigest(),
            }
            for g in (train, val, test)
        ],
        "models": [
            "development-supervised NB log-ratio n-grams with regularized logistic, strongest line",
            "whole-window distinct-message TFIDF logistic context",
            "paired abnormal-minus-normal nearest exemplar",
        ],
        "fit_data": "415 earlier windows, development line annotations for two channels, development window annotations for one",
        "validation": "166 later windows. Frozen 7 nonnegative equal-weight combinations; maximize F1 under FPR <=0.2%, tie-break average precision then simplicity.",
        "validation_candidates": candidates,
        "selected": best,
        "evaluation": counts(ty, pred),
        "evaluation_ap": float(average_precision_score(ty, ts)),
        "error_cases": [
            {"bucket": k, "outcome": "FP" if p else "FN"}
            for k, y, p in zip(test, ty, pred)
            if y != p
        ],
        "research": "Wang and Manning (2012) log-count ratios; adapted to historical logs, not an SVM reproduction: https://aclanthology.org/P12-2018/",
        "limits": "Previously exposed cohort; not an independent validation, 23 positive windows; additional supervised development line annotations. No replacement for the missing frozen XII corpus or unseen environment.",
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("structured_csv", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    a = parser.parse_args()
    r = evaluate(a.structured_csv)
    a.output.write_text(json.dumps(r, indent=2, allow_nan=False) + "\n")
    print(r["selected"], r["evaluation"], r["evaluation_ap"])
