"""Second-wave matched calibration and disjoint paired transfer; no earlier held fitting."""

import argparse
import json
from pathlib import Path

from scripts.score_genesis2_collective import calibrate, truth, validate
from scripts.score_genesis_collective import grade, read_pinned


def lock(
    previous_cache,
    previous_pred,
    previous_pin,
    previous_cut,
    previous_cut_pin,
    revised_pred,
    revised_pin,
):
    original = read_pinned(previous_pred, previous_pin)
    old = read_pinned(previous_cut, previous_cut_pin)
    revised = read_pinned(revised_pred, revised_pin)
    gt = truth(previous_cache, "cal", 9)
    ids = {r["window_id"] for r in gt}
    a, old_arms = validate(original, ids, "cal")
    b, new_arms = validate(revised, ids, "cal")
    if set(old["thresholds"]) != set(old_arms) or {
        x[9:] for x in new_arms if x.startswith("previous:")
    } != set(old_arms):
        raise ValueError("previous comparison arms missing")
    for row in ids:
        if {
            x[9:]: s for x, s in b[row]["scores"].items() if x.startswith("previous:")
        } != a[row]["scores"]:
            raise ValueError("previous comparison scores changed")
    if any(not x.startswith(("previous:", "semantic:")) for x in new_arms):
        raise ValueError("unexpected candidate arm")
    # New semantic scores only; earlier 36 thresholds/metrics copied unchanged.
    fresh = {
        "predictions": [
            {
                "window_id": r["window_id"],
                "split": "cal",
                "scores": {
                    x: s for x, s in r["scores"].items() if x.startswith("semantic:")
                },
            }
            for r in revised["predictions"]
        ]
    }
    cut = calibrate(gt, fresh)
    cut["thresholds"].update({"previous:" + x: s for x, s in old["thresholds"].items()})
    cut["calibration_metrics"].update(
        {"previous:" + x: s for x, s in old["calibration_metrics"].items()}
    )
    cut.update(
        previous_prediction_pin=previous_pin,
        previous_cutoff_pin=previous_cut_pin,
        revised_prediction_pin=revised_pin,
        verified_earlier_score_arms=len(old_arms),
        verified_earlier_windows=len(ids),
        scope="Earlier CAL labels explicitly reused; new candidate thresholds chosen from CAL only. Exact earlier scores and thresholds held unchanged. No new held features or phase outcomes supplied when selecting cutoffs.",
    )
    return cut


def adjudicate(
    next_cache, prediction, pin, cutoff, cutoff_pin, ablation=None, ablation_pin=None
):
    sub = read_pinned(prediction, pin)
    cuts = read_pinned(cutoff, cutoff_pin)
    gt = truth(next_cache, "held", 12)
    _, names = validate(sub, {x["window_id"] for x in gt}, "held")
    if set(names) != set(cuts["thresholds"]):
        raise ValueError("held method and calibration roster differ")
    submissions = [sub]
    if ablation is not None:
        ab = read_pinned(ablation, ablation_pin)
        validate(ab, {x["window_id"] for x in gt}, "held")
        submissions.append(ab)
    out = grade(
        gt,
        submissions,
        cuts["thresholds"],
        expected_cases=12,
        comparison_refs=(
            "semantic:conditional",
            "semantic:dependence",
            "semantic:regularized",
            "semantic:simple_max",
            "previous:card:dependence",
            "previous:native:extended19",
        ),
    )
    out.update(
        prediction_sha256=pin,
        ablation_sha256=ablation_pin,
        cutoff_sha256=cutoff_pin,
        scope="Twelve new disjoint cases from same three testbeds and source, not independent domain. All previous and new scores identical observation windows, original DEV/CAL reused as exposed. No new held fitting or production promotion.",
    )
    return out


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="mode", required=True)
    a = sub.add_parser("cal")
    for name in ("previous_cache", "previous_pred"):
        a.add_argument(name, type=Path)
    a.add_argument("previous_pin")
    a.add_argument("previous_cut", type=Path)
    a.add_argument("previous_cut_pin")
    a.add_argument("revised_pred", type=Path)
    a.add_argument("revised_pin")
    b = sub.add_parser("held")
    b.add_argument("next_cache", type=Path)
    b.add_argument("prediction", type=Path)
    b.add_argument("pin")
    b.add_argument("cutoff", type=Path)
    b.add_argument("cutoff_pin")
    b.add_argument("--ablation", type=Path)
    b.add_argument("--ablation-pin")
    x = p.parse_args()
    out = (
        lock(
            x.previous_cache,
            x.previous_pred,
            x.previous_pin,
            x.previous_cut,
            x.previous_cut_pin,
            x.revised_pred,
            x.revised_pin,
        )
        if x.mode == "cal"
        else adjudicate(
            x.next_cache,
            x.prediction,
            x.pin,
            x.cutoff,
            x.cutoff_pin,
            x.ablation,
            x.ablation_pin,
        )
    )
    print(json.dumps(out, sort_keys=True, indent=2, allow_nan=False))
