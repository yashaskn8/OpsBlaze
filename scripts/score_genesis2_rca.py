"""Joint matched assessment of locked original and reference-local RCA submissions."""

import argparse
import hashlib
import itertools
import json
import tempfile
from pathlib import Path

import numpy as np

from scripts.score_genesis_rca import grade


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pinned(path, pin):
    if digest(path) != pin:
        raise ValueError("prediction digest mismatch")
    rows = [json.loads(x) for x in path.read_text().splitlines()]
    keyed = {x["case_id"]: x for x in rows}
    if not rows or len(keyed) != len(rows):
        raise ValueError("empty or duplicate case roster")
    return keyed


def evaluate(primary, primary_pin, reference, reference_pin, truth):
    a, b = pinned(primary, primary_pin), pinned(reference, reference_pin)
    if set(a) != set(b):
        raise ValueError("different case rosters")
    joined = []
    for cid, x in sorted(a.items()):
        y = b[cid]
        if x["candidate_roster"] != y["candidate_roster"] or set(x["methods"]) & set(
            y["methods"]
        ):
            raise ValueError("different candidates or duplicate method")
        joined.append(
            {
                "case_id": cid,
                "candidate_roster": x["candidate_roster"],
                "methods": {**x["methods"], **y["methods"]},
            }
        )
    # Only transient local opaque submissions, never source annotations.
    with tempfile.TemporaryDirectory() as directory:
        merged = Path(directory) / "merged.jsonl"
        merged.write_text(
            "".join(
                json.dumps(x, sort_keys=True, allow_nan=False) + "\n" for x in joined
            )
        )
        out = grade(merged, truth, digest(merged))
    rows = out["case_results"]
    if "reference_joint_set" not in rows:
        raise ValueError("missing preregistered reference arm")
    for m, v in rows.items():
        for scope, group in [
            ("all", None),
            *((g, g) for g in out["methods"][m]["systems"]),
        ]:
            subset = [x for x in v if group is None or x["system"] == group]
            selected = [x for x in subset if "root_tp" in x]
            if selected and len(selected) != len(subset):
                raise ValueError("partial root-set prediction shape")
            value = (
                out["methods"][m]["all"]
                if scope == "all"
                else out["methods"][m]["systems"][scope]
            )
            value["selected_any_required_count"] = (
                sum(x["root_tp"] > 0 for x in selected) if selected else None
            )
    groups = sorted({r["system"] for r in rows["reference_joint_set"]})
    draw = list(itertools.product(groups, repeat=len(groups)))

    def metrics(table, sampled):
        subset = [r for g in sampled for r in table if r["system"] == g]
        n = len(subset)
        result = {"top1": sum(r["top1"] for r in subset) / n}

        def f1(prefix):
            eligible = [r for r in subset if prefix + "_tp" in r]
            if not eligible:
                return None
            tp, fp, fn = (
                sum(r[prefix + "_" + k] for r in eligible) for k in ("tp", "fp", "fn")
            )
            return 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None

        complete = [r for r in subset if "root_tp" in r]
        if complete:
            result["exact_set"] = (
                sum(r["root_fp"] == r["root_fn"] == 0 for r in complete) / n
            )
            result["root_f1"] = f1("root")
            result["selected_any"] = sum(r["root_tp"] > 0 for r in complete) / n
        result["edge_f1"] = f1("edge")
        result["node_f1"] = f1("node")
        return result

    paired = {}
    for challenger in (
        "reference_joint_set",
        "reference_independent_set",
        "joint_or_set",
        "local_witness_set",
    ):
        if challenger not in rows:
            continue
        for incumbent in (
            "opsblaze_v4",
            "opsblaze_default_metrics_traces",
            "genesis1_competing",
        ):
            if incumbent not in rows:
                continue
            values = {}
            for g in draw:
                x, y = metrics(rows[challenger], g), metrics(rows[incumbent], g)
                for k in x.keys() & y.keys():
                    if x[k] is not None and y[k] is not None:
                        values.setdefault(k, []).append(x[k] - y[k])
            paired[challenger + " minus " + incumbent] = {
                k: {
                    "usable_resamples": len(v),
                    "delta_95": np.quantile(v, [0.025, 0.975]).tolist(),
                }
                for k, v in values.items()
            }
    out["paired_multiobjective_by_system"] = paired
    out["paired_resampling_scope"] = {
        "systems": groups,
        "possible_cluster_draws": len(draw),
        "limits": "Empirical resampling of few testbed clusters; not population or field guarantee. Propagation comparisons only where both arms have eligible annotations.",
    }
    out["input_pins"] = {
        "original": primary_pin,
        "reference": reference_pin,
        "custody_key_sha256": digest(truth),
    }
    out["limits"] += (
        " Distinct-source multi-root data not admitted; report actual number of multi-required cases, do not infer complete multiple-root recovery from single-root cases."
    )
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("primary", type=Path)
    p.add_argument("primary_pin")
    p.add_argument("reference", type=Path)
    p.add_argument("reference_pin")
    p.add_argument("truth", type=Path)
    a = p.parse_args()
    print(
        json.dumps(
            evaluate(a.primary, a.primary_pin, a.reference, a.reference_pin, a.truth),
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()
