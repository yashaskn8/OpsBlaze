"""Independently calibrate and grade locked new paired operational windows."""

import argparse
import hashlib
import json
import math
from pathlib import Path

from scripts.score_genesis_collective import grade, read_pinned


def truth(cache, split, cases):
    roster = json.loads((cache / "ops2_roster.json").read_text())
    selected = [r for r in roster if r["split"] == split]
    if len(selected) != cases:
        raise ValueError("unexpected preregistered case count")
    out = []
    for r in selected:
        rec = json.loads(
            (cache / "ops2_projection_receipts" / (r["id"] + ".json")).read_text()
        )
        if len(rec) != 2 or {x["phase"] for x in rec} != {"normal", "abnormal"}:
            raise ValueError("missing paired observation")
        for x in rec:
            out.append(
                {
                    "case_id": r["id"],
                    "window_id": x["window"]["window_id"],
                    "split": split,
                    "group": r["system"],
                    "incident": x["phase"] == "abnormal",
                }
            )
    return out


def validate(submission, keys, split):
    rows = submission["predictions"]
    by_id = {r["window_id"]: r for r in rows}
    if (
        set(by_id) != set(keys)
        or len(rows) != len(by_id)
        or any(r["split"] != split for r in rows)
    ):
        raise ValueError("incomplete or duplicate frozen submission")
    methods = set(rows[0]["scores"])
    if not methods or any(set(x["scores"]) != methods for x in rows):
        raise ValueError("method roster differs")
    if any(
        v is not None and (type(v) not in (float, int, bool) or not math.isfinite(v))
        for r in rows
        for v in r["scores"].values()
    ):
        raise ValueError("invalid score")
    return by_id, sorted(methods)


def calibrate(ground, submission):
    keys = {r["window_id"]: r["incident"] for r in ground}
    rows, arms = validate(submission, keys, "cal")
    cuts = {}
    results = {}
    for arm in arms:
        scores = {i: rows[i]["scores"][arm] for i in keys}
        options = (
            [0.5]
            if arm.startswith(("native:", "role:"))
            else [None, *sorted({v for v in scores.values() if v is not None})]
        )

        def metrics(c, scores=scores):
            f = {
                i: v is not None and c is not None and v >= c for i, v in scores.items()
            }
            tp = sum(f[i] and y for i, y in keys.items())
            fp = sum(f[i] and not y for i, y in keys.items())
            fn = sum(not f[i] and y for i, y in keys.items())
            tn = sum(not f[i] and not y for i, y in keys.items())
            # Both classes balanced by the preregistered pairing. Represent no-alert as null, ranked above every finite cut.
            return tp, fp, fn, tn

        def objective(c, metrics=metrics):
            tp, fp, fn, tn = metrics(c)
            return (
                (tp / (tp + fn) + tn / (tn + fp)) / 2,
                -fp,
                math.inf if c is None else c,
            )

        cut = max(options, key=objective)
        cuts[arm] = cut
        tp, fp, fn, tn = metrics(cut)
        results[arm] = {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "tn": tn,
            "numeric_outputs": sum(v is not None for v in scores.values()),
        }
    return {
        "thresholds": cuts,
        "calibration_metrics": results,
        "windows": len(keys),
        "cutoff_rule": "maximize balanced accuracy, tie fewer FP, tie highest cutoff. Null means fixed no-referral. Native/role arms fixed >=.5. Never HELD fitting.",
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("cache", type=Path)
    p.add_argument("split", choices=["cal", "held"])
    p.add_argument("prediction", type=Path)
    p.add_argument("pin")
    p.add_argument("--cutoffs", type=Path)
    p.add_argument("--cutoff-pin")
    p.add_argument("--ablation", type=Path)
    p.add_argument("--ablation-pin")
    a = p.parse_args()
    sub = read_pinned(a.prediction, a.pin)
    g = truth(a.cache, a.split, 9 if a.split == "cal" else 12)
    validate(sub, {r["window_id"] for r in g}, a.split)
    if a.split == "cal":
        report = calibrate(g, sub)
    else:
        cut = read_pinned(a.cutoffs, a.cutoff_pin)
        inputs = [sub]
        if a.ablation:
            inputs.append(read_pinned(a.ablation, a.ablation_pin))
        report = grade(
            g,
            inputs,
            cut["thresholds"],
            expected_cases=12,
            comparison_refs=(
                "card:regularized",
                "card:dependence",
                "native:extended19",
                "card:simple_max",
                "card:strongest_dev",
            ),
        )
        report["calibration_pin"] = a.cutoff_pin
    report["prediction_sha256"] = a.pin
    report["ablation_sha256"] = a.ablation_pin
    report["custodian_truth_digest"] = hashlib.sha256(
        json.dumps(g, separators=(",", ":"), sort_keys=True).encode()
    ).hexdigest()
    print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
