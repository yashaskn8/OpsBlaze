"""Replay constructive exact affine ambiguity on the disclosed finite panels."""

import hashlib
import json
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path

from scripts.genesis26_affine_ambiguity import find_witnesses
from scripts.genesis26_affine_moment_bounds import identify
from scripts.genesis26_affine_moment_eval import fixtures


def evaluate():
    rows = defaultdict(list)
    examples = {}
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
            assert (
                digest == prior["rows"][key][len(rows[key])]["input_and_oracle_sha256"]
            )
            out = identify(*args, margin=0.1)
            proof = find_witnesses(*args, margin=0.1)
            unknown = {
                j for j, label in enumerate(out.statuses) if label == "undetermined"
            }
            ambiguous = {w.coordinate for w in proof.ambiguous}
            rows[key].append(
                {
                    "input_and_oracle_sha256": digest,
                    "unresolved": sorted(unknown),
                    "ambiguous": sorted(ambiguous),
                    "contradicts_decisive": len(ambiguous - unknown),
                    "checked_worlds": proof.checked_worlds,
                    "witness_sha256": hashlib.sha256(
                        json.dumps(
                            asdict(proof), sort_keys=True, separators=(",", ":")
                        ).encode()
                    ).hexdigest(),
                }
            )
            if proof.ambiguous and key not in examples:
                examples[key] = {
                    "submitted_calibration_model": {
                        k: v for k, v in inputs.items() if k not in ("truth", "t")
                    },
                    "example": asdict(proof.ambiguous[0]),
                }
    totals = {
        key: {
            "n": len(rr),
            "unresolved": sum(len(r["unresolved"]) for r in rr),
            "ambiguity_proved": sum(len(r["ambiguous"]) for r in rr),
            "contradicts_decisive": sum(r["contradicts_decisive"] for r in rr),
        }
        for key, rr in rows.items()
    }
    return {"totals": totals, "examples": examples, "rows": rows}


if __name__ == "__main__":
    Path("docs/engineering/genesis_xxvi/affine_ambiguity_dev.json").write_text(
        json.dumps(evaluate(), indent=2) + "\n"
    )
