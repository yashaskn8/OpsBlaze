"""Hindsight menu ceiling and exact surviving-ambiguity proofs, not planner input."""

import hashlib
import json
from dataclasses import asdict
from pathlib import Path

import numpy as np

from scripts.genesis21_moment_bounds import _matrix, _q
from scripts.genesis22_orthant_bounds import identify as orthants
from scripts.genesis24_ambiguity_witness import find_witnesses
from scripts.genesis25_contrast_acquisition import (
    ContrastProbe,
    _world_value,
    assess_contrast,
)
from scripts.genesis25_witness_acquisition import _world_moment, assess_measurement
from scripts.genesis25_witness_acquisition_eval import classify, fixtures


def coordinate_bank():
    for S, r, E, e, beta, G, q, menu, values, targets in fixtures():
        yield S, r, E, e, beta, G, q, menu, values, targets


def contrast_bank():
    rng = np.random.default_rng(662197)
    for S, r, E, e, beta, G, q, _, _, targets in fixtures(seed=953027, count=12):
        menu = []
        n = len(S)
        for j in range(n):
            a = tuple(float(i == j) for i in range(n))
            menu.append(
                ContrastProbe(
                    f"rhs{j}",
                    "rhs_contrast",
                    a,
                    0.025,
                    1,
                    "synthetic one-scalar cross-moment",
                )
            )
            menu.append(
                ContrastProbe(
                    f"variance{j}",
                    "gram_variance",
                    a,
                    0.025,
                    1,
                    "synthetic one-scalar variance",
                )
            )
        menu.extend(
            [
                ContrastProbe(
                    "rhs_difference",
                    "rhs_contrast",
                    (0.75, -0.25) + (0.0,) * (n - 2),
                    0.025,
                    1,
                    "synthetic one-scalar projected cross-moment",
                ),
                ContrastProbe(
                    "mixed_variance",
                    "gram_variance",
                    (0.5, 0.5) + (0.0,) * (n - 2),
                    0.025,
                    1,
                    "synthetic one-scalar projected variance",
                ),
            ]
        )
        values = {}
        for probe in menu:
            a = np.asarray(probe.weights)
            true = float(a @ q if probe.kind == "rhs_contrast" else a @ G @ a)
            values[probe.identity] = float(
                true + rng.uniform(-0.88, 0.88) * probe.radius
            )
        yield S, r, E, e, beta, G, q, menu, values, targets


def _digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def examine(bank, receipt, contrast=False):
    rows = []
    for item, recorded in zip(bank, receipt["rows"], strict=True):
        S, r, E, e, beta, G, q, menu, values, targets = item
        public = {
            "S": S.tolist(),
            "r": r.tolist(),
            "E": E.tolist(),
            "e": e.tolist(),
            "menu": [asdict(x) for x in menu],
            "targets": targets,
        }
        sealed = {
            "G": G.tolist(),
            "q": q.tolist(),
            "truth": beta.tolist(),
            "values": values,
        }
        assert _digest(public) == recorded["inputs_sha256"]
        assert _digest(sealed) == recorded["sealed_observations_and_oracle_sha256"]
        base = orthants(S, r, E, e, margin=0.1)
        proofs = find_witnesses(S, r, E, e, margin=0.1)
        unknown = {j for j in targets if base.statuses[j] == "undetermined"}
        surviving = []
        sm, rm = _matrix(S), list(map(_q, r))
        for witness in proofs.ambiguous:
            if witness.coordinate not in unknown:
                continue
            # One fixed explicit pair survives *every* admissible actual read
            # when each entire projection/error constraint contains both.
            if all(
                abs(
                    (
                        _world_value(sm, rm, p, w)
                        if contrast
                        else _world_moment(S, r, p, w)
                    )
                    - _q(values[p.identity])
                )
                <= _q(p.radius)
                for p in menu
                for w in (witness.lower_world, witness.higher_world)
            ):
                surviving.append(witness.coordinate)
        score, _ = classify(base, beta, targets)
        best = score["correct"]
        individually = {j for j in targets if base.statuses[j] != "undetermined"}
        actual = []
        for p in menu:
            out = (assess_contrast if contrast else assess_measurement)(
                S, r, E, e, p, values[p.identity], margin=0.1
            )
            result, _ = classify(out, beta, targets)
            actual.append(result)
            assert result["wrong"] == result["excluded"] == 0
            best = max(best, result["correct"])
            individually.update(j for j in targets if out.statuses[j] != "undetermined")
        rows.append(
            {
                "inputs_sha256": recorded["inputs_sha256"],
                "passive_unresolved": len(unknown),
                "one_read_hindsight_best_correct": best,
                "individually_potentially_decisive": len(individually),
                "exact_pair_survives_every_actual_option": surviving,
                "tested_options": len(actual),
            }
        )
    return {
        "panels": len(rows),
        "one_read_hindsight_ceiling": sum(
            r["one_read_hindsight_best_correct"] for r in rows
        ),
        "individual_option_union": sum(
            r["individually_potentially_decisive"] for r in rows
        ),
        "passive_unresolved": sum(r["passive_unresolved"] for r in rows),
        "exact_intrinsic_ambiguity_under_all_offered_actual_reads": sum(
            len(r["exact_pair_survives_every_actual_option"]) for r in rows
        ),
        "rows": rows,
    }


if __name__ == "__main__":
    doc = Path("docs/engineering/genesis_xxv")
    coordinate = json.loads((doc / "witness_acquisition_dev.json").read_text())
    contrast = json.loads((doc / "contrast_acquisition_dev.json").read_text())
    results = {
        "coordinate": examine(coordinate_bank(), coordinate),
        "contrast": examine(contrast_bank(), contrast, True),
    }
    (doc / "menu_limits.json").write_text(json.dumps(results, indent=2) + "\n")
    print({k: {m: v for m, v in d.items() if m != "rows"} for k, d in results.items()})
