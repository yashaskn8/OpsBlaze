"""Build full-denominator paired summaries from matched scientific receipts."""

import json
from pathlib import Path

import numpy as np
from scipy.stats import binomtest

DOC = Path("docs/engineering/genesis_xx")


def summarize():
    rows = json.loads((DOC / "spectral_dev.json").read_text())["rows"]
    old = json.loads(Path("docs/engineering/genesis_xviii/redteam.json").read_text())[
        "cases"
    ]
    if set(rows) != {
        "historical_hidden",
        "direct",
        "both",
        "common",
        "matched",
        "downstream_memory",
    }:
        raise ValueError("missing complete development panels")
    reports = {}
    for family, cases in rows.items():
        historic = old["historical" if family == "historical_hidden" else family]
        if len(historic) != len(cases):
            raise ValueError("incomplete paired panel")
        view = {}
        for name in ("xviii", "spectral"):
            tp = sum(len(r[name]["pred"]) - r[name]["extra"] for r in cases)
            fp = sum(r[name]["extra"] for r in cases)
            fn = sum(r[name]["missed"] for r in cases)
            view[name] = {
                "tp": tp,
                "fp": fp,
                "fn": fn,
                "precision": tp / (tp + fp),
                "recall": tp / (tp + fn),
                "f1": 2 * tp / (2 * tp + fp + fn),
                "exact": sum(r[name]["exact"] for r in cases),
                "median_wall_seconds": float(np.median([r[name]["s"] for r in cases])),
            }
        base = np.array([r["xviii"]["exact"] for r in cases], int)
        rank = np.array([r["spectral"]["exact"] for r in cases], int)
        np.testing.assert_array_equal(base, [r[0] for r in historic])
        for name, b in (
            ("vs_xviii", base),
            ("vs_rejected_deletion", np.array([r[1] for r in historic])),
        ):
            delta = rank - b
            win, loss = int(np.sum(delta == 1)), int(np.sum(delta == -1))
            draw = np.random.default_rng(80721).integers(
                len(cases), size=(10000, len(cases))
            )
            view[name] = {
                "comparator_exact": int(b.sum()),
                "wins": win,
                "losses": loss,
                "paired_exact_change": float(delta.mean()),
                "bootstrap_ci95": np.quantile(
                    delta[draw].mean(axis=1), [0.025, 0.975]
                ).tolist(),
                "two_sided_exact_mcnemar_p": binomtest(win, win + loss).pvalue
                if win + loss
                else 1.0,
            }
        for r in cases:
            original = set(map(tuple, r["xviii"]["pred"]))
            focal = set(map(tuple, r["spectral"]["pred"]))
            if not focal.issubset(original):
                raise ValueError("screened estimator produced an unproposed edge")
        view["envelope"] = {
            "truth_between_preferred_and_original": sum(
                r["spectral"]["extra"] == 0 and r["xviii"]["missed"] == 0 for r in cases
            ),
            "disputed_true": view["spectral"]["fn"] - view["xviii"]["fn"],
            "disputed_false": view["xviii"]["fp"] - view["spectral"]["fp"],
        }
        reports[family] = {"n": len(cases), **view}
    return reports


if __name__ == "__main__":
    (DOC / "spectral_summary.json").write_text(json.dumps(summarize(), indent=2) + "\n")
