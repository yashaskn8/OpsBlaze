"""Matched scalar-projection menu with sealed actual observation bank."""

import hashlib
import json
import time
from dataclasses import asdict
from pathlib import Path

import numpy as np

from scripts.genesis21_moment_scope import CalibratedMomentDeclaration
from scripts.genesis22_orthant_bounds import identify as orthants
from scripts.genesis25_contrast_acquisition import (
    ContrastProbe,
    assess_contrast,
    choose_contrast,
    choose_contrast_grid,
)
from scripts.genesis25_witness_acquisition_eval import classify, fixtures


def evaluate(count=12):
    p = Path("docs/engineering/genesis_xxv/contrast_acquisition_dev.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(662197)
    rows = []
    for S, r, E, e, beta, G, q, _, _, targets in fixtures(seed=953027, count=count):
        n = len(S)
        # An explicitly supported synchronized projection menu. Each option
        # provides one measured scalar moment and the same declared absolute
        # error radius/cost, not individually measured components.
        menu = []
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
        declared = CalibratedMomentDeclaration(
            tuple(f"coef{j}" for j in range(n)),
            "fixed synthetic scalar calibration",
            "fixed synthetic moment fixture",
            True,
            True,
            True,
            True,
        )
        values = {}
        for probe in menu:
            a = np.asarray(probe.weights)
            true = float(a @ q if probe.kind == "rhs_contrast" else a @ G @ a)
            values[probe.identity] = float(
                true + rng.uniform(-0.88, 0.88) * probe.radius
            )
        public = {
            "S": S.tolist(),
            "r": r.tolist(),
            "E": E.tolist(),
            "e": e.tolist(),
            "menu": [asdict(v) for v in menu],
            "targets": targets,
        }
        row = {
            "inputs_sha256": hashlib.sha256(
                json.dumps(public, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
            "sealed_observations_and_oracle_sha256": hashlib.sha256(
                json.dumps(
                    {
                        "G": G.tolist(),
                        "q": q.tolist(),
                        "truth": beta.tolist(),
                        "values": values,
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest(),
        }
        base = orthants(S, r, E, e, margin=0.1)
        row["passive"] = {"score": classify(base, beta, targets)[0]}
        coord = tuple(
            probe for probe in menu if sum(x != 0 for x in probe.weights) == 1
        )
        methods = {
            "coordinate_only_grid": (choose_contrast_grid, coord),
            "full_menu_grid": (choose_contrast_grid, menu),
            "full_menu_witness": (choose_contrast, menu),
        }
        for name, (selector, options) in methods.items():
            t = time.process_time()
            decision = selector(
                S,
                r,
                E,
                e,
                options,
                declaration=declared,
                targets=targets,
                budget=1,
                margin=0.1,
            )
            runtime = time.process_time() - t
            chosen = next((x for x in options if x.identity == decision.selected), None)
            if chosen is None:
                out = base
            else:
                actual = values[chosen.identity]
                a = np.asarray(chosen.weights)
                true = float(a @ q if chosen.kind == "rhs_contrast" else a @ G @ a)
                assert abs(actual - true) <= chosen.radius
                out = assess_contrast(S, r, E, e, chosen, actual, margin=0.1)
            score, width = classify(out, beta, targets)
            row[name] = {
                "score": score,
                "width": width,
                "selection": chosen.identity if chosen else None,
                "cost": chosen.cost if chosen else 0,
                "cpu_s": runtime,
            }
        rows.append(row)
        totals = {
            name: {
                k: sum(v[name]["score"][k] for v in rows)
                for k in ("correct", "wrong", "undetermined", "excluded")
            }
            for name in ("passive", *methods)
        }
        head = {
            "planned_panels": count,
            "completed_panels": len(rows),
            "targets": sum(
                sum(
                    v["passive"]["score"][k]
                    for k in ("correct", "wrong", "undetermined")
                )
                for v in rows
            ),
            "summary": totals,
        }
        p.write_text(
            json.dumps(head, indent=2)[:-2]
            + ',\n  "rows": [\n'
            + ",\n".join("    " + json.dumps(v, separators=(",", ":")) for v in rows)
            + "\n  ]\n}\n"
        )
        print(len(rows), totals, flush=True)


if __name__ == "__main__":
    evaluate()
