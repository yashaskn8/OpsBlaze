"""Separate signed support from practical-null classification on disclosed models."""

import hashlib
import json
from collections import defaultdict
from pathlib import Path

from scripts.genesis26_affine_moment_bounds import baseline, identify, joint_baseline
from scripts.genesis26_affine_moment_eval import fixtures


def evaluate():
    rows = defaultdict(list)
    prior = json.loads(
        Path("docs/engineering/genesis_xxvi/affine_moment_dev.json").read_text()
    )
    for family, S, r, D, V, bounds, A, L, U, truth, t in fixtures():
        for mode, x, lo, hi in [
            ("passive", None, None, None),
            ("two_scalar_reads", A, L, U),
        ]:
            key = family + "_" + mode
            args = (S, r, D, V, bounds, x, lo, hi)
            inputs = {
                "S": S.tolist(),
                "r": r.tolist(),
                "D": D.tolist(),
                "V": V.tolist(),
                "bounds": bounds.tolist(),
                "A": None if x is None else x.tolist(),
                "lower": None if lo is None else lo.tolist(),
                "upper": None if hi is None else hi.tolist(),
                "truth": truth.tolist(),
                "t": t.tolist(),
            }
            digest = hashlib.sha256(
                json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            matched = prior["rows"][key][len(rows[key])]
            assert digest == matched["input_and_oracle_sha256"]
            row = {
                "input_and_oracle_sha256": digest,
                "true_signed": sum(int(abs(v) > 0.1) for v in truth),
                "true_practical_null": sum(int(abs(v) <= 0.1) for v in truth),
            }
            for name, fn in [
                ("projected_orthant", baseline),
                ("joint_affine_lp", joint_baseline),
                ("subdivision", identify),
            ]:
                out = fn(*args, margin=0.1)
                assert (
                    hashlib.sha256(
                        json.dumps(out.intervals, separators=(",", ":")).encode()
                    ).hexdigest()
                    == matched[name]["bounds_sha256"]
                )
                signed = wrong = practical = 0
                for label, v in zip(out.statuses, truth, strict=True):
                    actual = (
                        "positive"
                        if v > 0.1
                        else "negative"
                        if v < -0.1
                        else "within_margin"
                    )
                    if label in ("positive", "negative"):
                        signed += int(label == actual)
                        wrong += int(label != actual)
                    elif label == "within_margin":
                        practical += int(label == actual)
                        wrong += int(label != actual)
                row[name] = {
                    "signed_correct": signed,
                    "practical_null_correct": practical,
                    "wrong": wrong,
                }
            rows[key].append(row)
    result = {}
    for mode in ("passive", "two_scalar_reads"):
        all_rows = [r for key, rr in rows.items() if key.endswith(mode) for r in rr]
        result[mode] = {
            "true_signed": sum(r["true_signed"] for r in all_rows),
            "true_practical_null": sum(r["true_practical_null"] for r in all_rows),
            "methods": {
                name: {
                    m: sum(r[name][m] for r in all_rows)
                    for m in ("signed_correct", "practical_null_correct", "wrong")
                }
                for name in ("projected_orthant", "joint_affine_lp", "subdivision")
            },
        }
    return {"summary": result, "rows": rows}


if __name__ == "__main__":
    Path("docs/engineering/genesis_xxvi/affine_signed_effect_dev.json").write_text(
        json.dumps(evaluate(), indent=2) + "\n"
    )
