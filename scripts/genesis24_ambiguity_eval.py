"""Constructive unresolved-coordinate witnesses on disclosed calibration models."""

import hashlib
import json
import time
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path

from scripts.genesis21_moment_eval import controls
from scripts.genesis22_orthant_bounds import identify as orthants
from scripts.genesis24_ambiguity_witness import find_witnesses


def evaluate(count=12):
    rows = defaultdict(list)
    examples = {}
    for name, S, r, E, e, truth in controls(count=count):
        prior = orthants(S, r, E, e, margin=0.1)
        start = time.process_time()
        proof = find_witnesses(S, r, E, e, margin=0.1)
        elapsed = time.process_time() - start
        ambiguous = {w.coordinate for w in proof.ambiguous}
        unresolved = {
            j for j, label in enumerate(prior.statuses) if label == "undetermined"
        }
        input_record = {
            "S": S.tolist(),
            "r": r.tolist(),
            "E": E.tolist(),
            "e": e.tolist(),
            "truth": truth.tolist(),
        }
        row = {
            "input_and_oracle_sha256": hashlib.sha256(
                json.dumps(input_record, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
            "unresolved": sorted(unresolved),
            "proved_ambiguous": sorted(ambiguous),
            "proof_sha256": hashlib.sha256(
                json.dumps(
                    asdict(proof), sort_keys=True, separators=(",", ":")
                ).encode()
            ).hexdigest(),
            "admissible_spd_matrices": proof.admissible_spd_matrices,
            "cpu_s": elapsed,
        }
        rows[name].append(row)
        if proof.ambiguous and name not in examples:
            examples[name] = {
                "submitted_moments": {
                    k: v for k, v in input_record.items() if k != "truth"
                },
                "witness": asdict(proof.ambiguous[0]),
            }
    counts = {
        k: {
            "n": len(rr),
            "unresolved": sum(len(r["unresolved"]) for r in rr),
            "ambiguity_proved": sum(len(r["proved_ambiguous"]) for r in rr),
            "contradicts_prior": sum(
                len(set(r["proved_ambiguous"]) - set(r["unresolved"])) for r in rr
            ),
        }
        for k, rr in rows.items()
    }
    return {"counts": counts, "examples": examples, "rows": rows}


if __name__ == "__main__":
    Path("docs/engineering/genesis_xxiv/ambiguity_dev.json").write_text(
        json.dumps(evaluate(), indent=2) + "\n"
    )
