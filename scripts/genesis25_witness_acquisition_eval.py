"""Frozen prospective physical-measurement bank, actual withheld observation replay."""

import hashlib
import json
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path

import numpy as np

from scripts.genesis21_moment_scope import CalibratedMomentDeclaration
from scripts.genesis22_orthant_bounds import identify as orthants
from scripts.genesis25_witness_acquisition import (
    Measurement,
    apply_measurement,
    assess_measurement,
    choose,
    choose_grid,
)


def fixtures(seed=712579, count=24):
    rng = np.random.default_rng(seed)
    for i in range(count):
        n = 2 + i % 2
        H = rng.normal(size=(n, n))
        G = H @ H.T + np.eye(n) * rng.uniform(0.7, 1.4)
        # A valid moment model with varying sign, genuine practical null and
        # cancellation. No true coefficients or observations enter planning.
        beta = rng.uniform(0.25, 0.85, n) * rng.choice([-1, 1], n)
        if i % 3 == 1:
            beta[0] = rng.uniform(-0.03, 0.03)
        elif i % 3 == 2:
            beta[0] = -G[0, 1:] @ beta[1:] / G[0, 0]
        q = G @ beta
        E = rng.uniform(0.04, 0.35, (n, n))
        E = (E + E.T) / 2
        e = rng.uniform(0.08, 0.65, n)
        err = rng.uniform(-0.83, 0.83, (n, n))
        err = (err + err.T) / 2
        S = G - err * E
        r = q - rng.uniform(-0.83, 0.83, n) * e
        options = []
        values = {}
        for j in range(n):
            # all candidate measurements are physically one unit each, with
            # independently declared deterministic calibration radii.
            radius = float(e[j] * rng.uniform(0.06, 0.4))
            k = f"rhs{j}"
            options.append(
                Measurement(
                    k, "rhs", j, None, radius, 1, "controlled extra RHS reading"
                )
            )
            values[k] = float(q[j] + rng.uniform(-0.88, 0.88) * radius)
        for j in range(n):
            for k in range(j, n):
                if len(options) == 8:
                    break
                radius = float(E[j, k] * rng.uniform(0.06, 0.4))
                tag = f"gram{j}{k}"
                options.append(
                    Measurement(
                        tag,
                        "gram",
                        j,
                        k,
                        radius,
                        1,
                        "controlled extra covariance reading",
                    )
                )
                values[tag] = float(G[j, k] + rng.uniform(-0.88, 0.88) * radius)
        targets = (0,) if i % 2 == 0 else tuple(range(n))
        yield S, r, E, e, beta, G, q, tuple(options), values, targets


def classify(bounds, beta, targets, margin=0.1):
    counts = Counter(correct=0, wrong=0, undetermined=0, excluded=0)
    widths = []
    for j in targets:
        lo, hi = bounds.intervals[j]
        label = (
            "positive"
            if beta[j] > margin
            else "negative"
            if beta[j] < -margin
            else "within_margin"
        )
        if lo is not None and beta[j] < lo or hi is not None and beta[j] > hi:
            counts["excluded"] += 1
        if bounds.statuses[j] == "undetermined":
            counts["undetermined"] += 1
        elif bounds.statuses[j] == label:
            counts["correct"] += 1
        else:
            counts["wrong"] += 1
        widths.append(hi - lo if lo is not None and hi is not None else None)
    return dict(counts), None if any(w is None for w in widths) else sum(widths)


def center_choice(S, r, E, e, menu, targets):
    scores = []
    for p in menu:
        v = r[p.i] if p.kind == "rhs" else S[p.i, p.j]
        b = assess_measurement(S, r, E, e, p, float(v), margin=0.1)
        unknown = sum(b.statuses[j] == "undetermined" for j in targets)
        widths = [
            hi - lo if lo is not None and hi is not None else float("inf")
            for j in targets
            for lo, hi in (b.intervals[j],)
        ]
        scores.append((unknown, max(widths), p.identity))
    return min(scores)[-1]


def largest_choice(E, e, menu):
    return max(
        menu,
        key=lambda p: (
            (e[p.i] if p.kind == "rhs" else E[p.i, p.j]) - p.radius,
            p.identity,
        ),
    ).identity


def evaluate():
    p = Path("docs/engineering/genesis_xxv/witness_acquisition_dev.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for S, r, E, e, beta, G, q, menu, values, targets in fixtures():
        design = CalibratedMomentDeclaration(
            tuple(f"coef_{j}" for j in range(len(S))),
            "fixed synthetic calibration bank",
            "fixed synthetic moment fixture",
            True,
            True,
            True,
            True,
        )
        base = orthants(S, r, E, e, margin=0.1)
        ready = all(base.statuses[j] != "undetermined" for j in targets)
        public_inputs = {
            "S": S.tolist(),
            "r": r.tolist(),
            "E": E.tolist(),
            "e": e.tolist(),
            "menu": [asdict(x) for x in menu],
            "targets": targets,
        }
        row = {
            "inputs_sha256": hashlib.sha256(
                json.dumps(
                    public_inputs, sort_keys=True, separators=(",", ":")
                ).encode()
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
        funcs = {
            "radius_mass": lambda E=E, e=e, menu=menu: largest_choice(E, e, menu),
            "midpoint": lambda S=S, r=r, E=E, e=e, menu=menu, targets=targets: center_choice(S, r, E, e, menu, targets),
            "full_grid": lambda S=S, r=r, E=E, e=e, menu=menu, design=design, targets=targets: choose_grid(
                S, r, E, e, menu, declaration=design, targets=targets, budget=1
            ).selected,
            "witness": lambda S=S, r=r, E=E, e=e, menu=menu, design=design, targets=targets: choose(
                S, r, E, e, menu, declaration=design, targets=targets, budget=1
            ).selected,
        }
        score, w = classify(base, beta, targets)
        row["passive"] = {"score": score, "width": w}
        # Each measurement is only revealed once that method commits to a
        # choice. Every strategy uses exactly the same actual bank, not
        # regenerated outcomes or a center-only hypothetical posterior.
        for name, method in funcs.items():
            t = time.process_time()
            selected = None if ready else method()
            runtime = time.process_time() - t
            selected_probe = next((p for p in menu if p.identity == selected), None)
            if selected_probe is None:
                out = base
            else:
                actual = values[selected_probe.identity]
                update = apply_measurement(S, r, E, e, selected_probe, actual)
                assert update.gram is not None
                assert np.all(np.abs(G - update.gram) <= update.gram_error + 1e-12)
                assert np.all(np.abs(q - update.rhs) <= update.rhs_error + 1e-12)
                out = assess_measurement(S, r, E, e, selected_probe, actual)
            score, w = classify(out, beta, targets)
            row[name] = {
                "selection": selected,
                "cost": selected_probe.cost if selected_probe is not None else 0,
                "score": score,
                "width": w,
                "cpu_s": runtime,
            }
        rows.append(row)
        summary = {
            name: {
                key: sum(r[name]["score"][key] for r in rows)
                for key in ("correct", "wrong", "undetermined", "excluded")
            }
            for name in ("passive", *funcs)
        }
        head = {
            "planned_panels": 24,
            "completed_panels": len(rows),
            "targets": sum(
                sum(
                    r["passive"]["score"][k]
                    for k in ("correct", "wrong", "undetermined")
                )
                for r in rows
            ),
            "summary": summary,
        }
        p.write_text(
            json.dumps(head, indent=2)[:-2]
            + ',\n  "rows": [\n'
            + ",\n".join("    " + json.dumps(rr, separators=(",", ":")) for rr in rows)
            + "\n  ]\n}\n"
        )
        print(len(rows), summary, flush=True)


if __name__ == "__main__":
    evaluate()
