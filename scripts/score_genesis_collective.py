"""Independently grade all preregistered paired-window arms; abstention is not benign evidence."""

import argparse
import hashlib
import json
import math
from pathlib import Path

import numpy as np


def read_pinned(path, pin):
    if hashlib.sha256(path.read_bytes()).hexdigest() != pin:
        raise ValueError("input digest mismatch")
    return json.loads(path.read_text())


def grade(
    truth,
    submissions,
    thresholds,
    *,
    expected_cases=18,
    comparison_refs=("fusion:reliable", "native:extended19", "control:row_counts_only"),
):
    held_truth = [r for r in truth if r["split"] == "held"]
    gt = {r["window_id"]: r for r in held_truth}
    if len(gt) != len(held_truth):
        raise ValueError("duplicate held truth windows")
    if not submissions or any(type(r["incident"]) is not bool for r in held_truth):
        raise ValueError("missing submissions or non-boolean incident truth")
    ids = sorted(gt)
    cases = sorted({r["case_id"] for r in gt.values()})
    if (
        len(cases) != expected_cases
        or len(ids) != 2 * expected_cases
        or not all(
            sorted(r["incident"] for r in gt.values() if r["case_id"] == case)
            == [False, True]
            for case in cases
        )
    ):
        raise ValueError("unexpected disjoint balanced case pair population")
    merged = {x: {} for x in ids}
    for submission in submissions:
        ss = submission["predictions"]
        if (
            len(ss) != 2 * expected_cases
            or set(ids) != {r["window_id"] for r in ss}
            or any(r["split"] != "held" for r in ss)
        ):
            raise ValueError("unequal held evaluation populations")
        names = set(ss[0]["scores"])
        if not names:
            raise ValueError("empty method roster")
        for r in ss:
            v = merged[r["window_id"]]
            if names != set(r["scores"]) or v.keys() & names:
                raise ValueError("missing or duplicate method")
            v.update(r["scores"])
    methods = sorted(merged[ids[0]])
    if set(thresholds) - set(methods):
        raise ValueError("orphaned frozen threshold")
    y = np.array([gt[i]["incident"] for i in ids], bool)
    grp = np.array([gt[i]["case_id"] for i in ids])
    sys = np.array([gt[i]["group"] for i in ids])
    cc = np.array(cases)
    rng = np.random.default_rng(20261228)
    ij = rng.integers(0, len(cc), (4000, len(cc)))
    raw = {}
    bs = {}
    flags = {}

    def fsum(a, b, c):
        return (2 * a / (2 * a + b + c)) if 2 * a + b + c else None

    def one(a, ok, vec):
        yy = y[vec]
        pp = a[vec]
        tp = int((yy & pp).sum())
        fp = int((~yy & pp).sum())
        fn = int((yy & ~pp).sum())
        tn = int((~yy & ~pp).sum())
        return {
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "tn": tn,
            "positive_alerts": tp + fp,
            # Null and zero are distinct: score support != analyst adjudication of benign.
            "numeric_output_count": int(ok[vec].sum()),
            "f1": fsum(tp, fp, fn),
            "balanced_accuracy": float(((tp / (tp + fn)) + (tn / (tn + fp))) / 2),
        }

    for method in methods:
        vals = [merged[i][method] for i in ids]
        if any(
            v is not None
            and (type(v) not in (int, float, bool) or not math.isfinite(v))
            for v in vals
        ):
            raise ValueError("bad score")
        if method not in thresholds and not method.startswith(
            ("only:", "minus:", "group:", "modality:")
        ):
            raise ValueError("new method without frozen threshold")
        cut = thresholds.get(method, 0.5)
        a = np.array(
            [v is not None and cut is not None and v >= cut for v in vals], bool
        )
        flags[method] = a
        ok = np.array([v is not None for v in vals], bool)
        summary = one(a, ok, np.ones(len(ids), bool))
        raw[method] = {
            "all": summary,
            "by_system": {g: one(a, ok, sys == g) for g in sorted(set(sys))},
        }
        if method == "native:graph" and summary["positive_alerts"] == 0:
            raw[method]["investigated_coverage"] = (
                None  # binary submission cannot distinguish abstentions
            )
            raw[method]["selective_accuracy"] = None
        counts = np.array(
            [
                [
                    int((a & (grp == u) & y).sum()),
                    int((a & (grp == u) & ~y).sum()),
                    int((~a & (grp == u) & y).sum()),
                ]
                for u in cc
            ]
        )
        t, f, h = counts[ij].sum(axis=1).T
        bs[method] = 2 * t / (2 * t + f + h)
    ci = {}
    for ref in comparison_refs:
        if ref not in bs:
            continue
        ci[ref] = {
            k: {
                "f1_delta": raw[ref]["all"]["f1"] - r["all"]["f1"],
                "paired_case_percentile_95": np.quantile(
                    bs[ref] - bs[k], [0.025, 0.975]
                ).tolist(),
                "changed_alert_decisions": int(np.sum(flags[ref] != flags[k])),
                "both_correct": int(np.sum((flags[ref] == y) & (flags[k] == y))),
                "reference_only_correct": int(
                    np.sum((flags[ref] == y) & (flags[k] != y))
                ),
                "comparator_only_correct": int(
                    np.sum((flags[ref] != y) & (flags[k] == y))
                ),
                "both_wrong": int(np.sum((flags[ref] != y) & (flags[k] != y))),
            }
            for k, r in raw.items()
            if k != ref
        }
    return {
        "cases": len(cc),
        "windows": len(ids),
        "methods": raw,
        "paired_differences": ci,
        "locked_thresholds": thresholds,
        "limits": f"These are window-level binary alert/referral metrics for recorded injected operational faults. Missing/unknown is nonreferral, NOT a negative diagnosis. Numerical output support is not investigated coverage. {expected_cases} case pairs in three testbeds, overlapping arms, no security compromise or field qualification. Acquisition-only controls evaluated on identical pairs.",
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("custody_roster", type=Path)
    ap.add_argument("inputs", type=Path)
    a = ap.parse_args()
    inp = json.loads(a.inputs.read_text())
    subs = [read_pinned(Path(x["path"]), x["sha256"]) for x in inp["submissions"]]
    cuts = {}
    for x in inp["cutoffs"]:
        new = read_pinned(Path(x["path"]), x["sha256"])["thresholds"]
        if set(new) & set(cuts):
            raise ValueError("duplicate frozen cutoff")
        cuts.update(new)
    out = grade(json.loads(a.custody_roster.read_text()), subs, cuts)
    out["source_pins"] = {
        Path(x["path"]).name: x["sha256"] for x in inp["submissions"] + inp["cutoffs"]
    }
    print(json.dumps(out, sort_keys=True, indent=2, allow_nan=False))
