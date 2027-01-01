"""Same-information correlated calibration development, passive vs actual extra readings."""

import hashlib
import json
import time
from collections import defaultdict
from pathlib import Path

import numpy as np

from scripts.genesis22_orthant_eval import score, width
from scripts.genesis26_affine_moment_bounds import (
    baseline,
    identify,
    joint_baseline,
)


def fixtures(seed=642781, count=8):
    rng = np.random.default_rng(seed)
    for family in ("coherent_error", "overlap", "near_dependent", "broad"):
        for i in range(count):
            n = 3
            m = 1 + i % 2
            if family == "near_dependent":
                S = np.eye(n) * 0.22 + np.ones((n, n)) * 0.65
            elif family == "broad":
                S = np.eye(n) * 0.65 + np.ones((n, n)) * 0.12
            else:
                S = np.eye(n) * 1.1 + np.ones((n, n)) * 0.12
            B = rng.uniform(-1, 1, (m, n, n))
            D = (B + B.transpose(0, 2, 1)) / 2
            scale = (
                np.linalg.eigvalsh(S)[0]
                * (0.84 if family == "broad" else 0.72)
                / sum(np.linalg.norm(d, ord=2) for d in D)
            )
            D *= scale
            nominal = rng.uniform(0.23, 0.8, n) * rng.choice([-1, 1], n)
            if i % 3 == 0:
                nominal[0] = rng.uniform(-0.03, 0.03)
            elif i % 3 == 1:
                nominal[0] = -S[0, 1:] @ nominal[1:] / S[0, 0]
            r = S @ nominal
            if family == "coherent_error":
                # Shared calibration coherently moves Gram and RHS. The
                # actual calibrated map is supplied to all algorithms.
                V = np.einsum("kij,j->ki", D, nominal) + rng.uniform(
                    -0.025, 0.025, (m, n)
                )
            elif family == "near_dependent":
                V = np.einsum("kij,j->ki", D, nominal) + rng.uniform(
                    -0.04, 0.04, (m, n)
                )
            else:
                V = rng.uniform(-0.33, 0.33, (m, n))
            bounds = np.tile([-1.0, 1.0], (m, 1))
            t = rng.uniform(-0.8, 0.8, m)
            G = S + np.einsum("k,kij->ij", t, D)
            q = r + t @ V
            truth = np.linalg.solve(G, q)
            assert np.linalg.eigvalsh(G).min() > 0
            # Two actual calibrated scalar readings of known low-dimensional
            # nuisance projections; each has the same declared physical unit
            # of cost in this simulator. No outcomes enter map fitting.
            A = rng.uniform(-1, 1, (2, m))
            A /= np.sum(np.abs(A), axis=1)[:, None]
            radius = rng.uniform(0.09, 0.22, 2)
            observed = A @ t + rng.uniform(-0.8, 0.8, 2) * radius
            yield (
                family,
                S,
                r,
                D,
                V,
                bounds,
                A,
                observed - radius,
                observed + radius,
                truth,
                t,
            )


def evaluate():
    rows = defaultdict(list)
    path = Path("docs/engineering/genesis_xxvi/affine_moment_dev.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    for family, S, r, D, V, bounds, A, L, U, truth, t in fixtures():
        for mode, x, obs_lo, obs_hi in [
            ("passive", None, None, None),
            ("two_scalar_reads", A, L, U),
        ]:
            args = (S, r, D, V, bounds, x, obs_lo, obs_hi)
            public = {
                "S": S.tolist(),
                "r": r.tolist(),
                "D": D.tolist(),
                "V": V.tolist(),
                "bounds": bounds.tolist(),
                "A": None if x is None else x.tolist(),
                "lower": None if obs_lo is None else obs_lo.tolist(),
                "upper": None if obs_hi is None else obs_hi.tolist(),
                "truth": truth.tolist(),
                "t": t.tolist(),
            }
            row = {
                "input_and_oracle_sha256": hashlib.sha256(
                    json.dumps(public, sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest()
            }
            for name, fn in [
                ("projected_orthant", baseline),
                ("joint_affine_lp", joint_baseline),
                ("subdivision", identify),
            ]:
                start = time.process_time()
                result = fn(*args, margin=0.1)
                row[name] = {
                    "score": score(result.intervals, truth),
                    "width": width(result.intervals),
                    "bounds_sha256": hashlib.sha256(
                        json.dumps(result.intervals, separators=(",", ":")).encode()
                    ).hexdigest(),
                    "cpu_s": time.process_time() - start,
                }
            rows[family + "_" + mode].append(row)
            methods = ("projected_orthant", "joint_affine_lp", "subdivision")
            totals = {
                k: {
                    tag: {
                        m: sum(r[tag]["score"][m] for r in rr)
                        for m in (
                            "correct",
                            "wrong",
                            "undetermined",
                            "bounded",
                            "excluded",
                        )
                    }
                    for tag in methods
                }
                for k, rr in rows.items()
            }
            head = {"counts": {k: len(rr) for k, rr in rows.items()}, "totals": totals}
            blocks = [
                f"    {json.dumps(k)}: [\n"
                + ",\n".join(
                    "      " + json.dumps(r, separators=(",", ":")) for r in rr
                )
                + "\n    ]"
                for k, rr in rows.items()
            ]
            path.write_text(
                json.dumps(head, indent=2)[:-2]
                + ',\n  "rows": {\n'
                + ",\n".join(blocks)
                + "\n  }\n}\n"
            )
            if len(rows[family + "_" + mode]) % 4 == 0:
                print(
                    family,
                    mode,
                    len(rows[family + "_" + mode]),
                    totals[family + "_" + mode],
                    flush=True,
                )


if __name__ == "__main__":
    evaluate()
