"""Verify root-rank preservation and independently score path-only explanations."""

import argparse
import itertools
import json
from pathlib import Path

import numpy as np

from scripts.score_genesis2_rca import pinned
from scripts.score_genesis_rca import grade

ARMS = ("v4_no_path", "v4_legacy_path", "v4_reference_path")


def score(pred, pin, baseline, baseline_pin, key):
    rows = pinned(pred, pin)
    prior = pinned(baseline, baseline_pin) if baseline is not None else None
    if prior is not None and set(prior) != set(rows):
        raise ValueError("prior root roster differs")
    equality_checks = 0
    for cid, r in rows.items():
        if set(r["methods"]) != set(ARMS):
            raise ValueError("method roster changed")
        fixed = r["methods"]["v4_no_path"]
        incumbent = prior[cid]["methods"]["opsblaze_v4"] if prior is not None else fixed
        if (
            prior is not None
            and prior[cid]["candidate_roster"] != r["candidate_roster"]
        ):
            raise ValueError("candidate roster changed")
        for method in r["methods"].values():
            if any(
                method[k] != incumbent[k]
                for k in ("ranking", "roots", "abstain", "confidence")
            ):
                raise ValueError("root decision changed")
            equality_checks += 1
    out = grade(pred, key, pin)
    out["root_contract_checks"] = equality_checks
    out["root_incumbent_pin"] = baseline_pin
    out["path_answer_support"] = {
        name: {
            "answered": sum(
                not r["methods"][name]["path_abstain"] for r in rows.values()
            ),
            "all_cases": len(rows),
            "emitted_edges": sum(
                len(r["methods"][name]["plausible_edges"]) for r in rows.values()
            ),
            "rejected_disconnected_edges": sum(
                r["methods"][name]["rejected_disconnected_edges"] for r in rows.values()
            ),
            "path_cpu_s": sum(r["methods"][name]["cpu_s"] for r in rows.values()),
        }
        for name in ARMS
    }
    systems = sorted({r["system"] for r in out["case_results"][ARMS[0]]})
    samples = list(itertools.product(systems, repeat=len(systems)))

    def f1(rows, prefix, draw):
        rr = [r for s in draw for r in rows if r["system"] == s and prefix + "_tp" in r]
        if not rr:
            return None
        a, b, c = (sum(r[prefix + "_" + k] for r in rr) for k in ("tp", "fp", "fn"))
        return 2 * a / (2 * a + b + c) if 2 * a + b + c else None

    delta = {}
    for base in ARMS[:2]:
        for metric in ("edge", "node"):
            dif = []
            for draw in samples:
                a = f1(out["case_results"][ARMS[2]], metric, draw)
                b = f1(out["case_results"][base], metric, draw)
                if a is not None and b is not None:
                    dif.append(a - b)
            delta[base + "_" + metric + "_f1"] = {
                "usable_system_draws": len(dif),
                "paired_system_delta_95": np.quantile(dif, [0.025, 0.975]).tolist()
                if dif
                else None,
            }
    out["reference_path_paired_delta"] = delta
    out["limits"] += (
        " Root ranking, abstention, selected roots, and confidence are exactly unchanged across path arms. Path absence is abstention, not correct graph localization. CPU path-only may reuse frozen incumbent ranking; not full speedup. Grouped results descriptive."
    )
    return out


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("predictions", type=Path)
    p.add_argument("pin")
    p.add_argument("key", type=Path)
    p.add_argument("--baseline", type=Path)
    p.add_argument("--baseline-pin")
    a = p.parse_args()
    print(
        json.dumps(
            score(a.predictions, a.pin, a.baseline, a.baseline_pin, a.key),
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
    )
