"""Synthetic exact population observed independent-disturbance model only."""

import hashlib
import json
import time
from collections import defaultdict
from itertools import combinations_with_replacement, permutations
from pathlib import Path

import numpy as np

from scripts.genesis29_residual_cumulants import covariance_only, identify, marginal


def fixtures(seed=215991, count=8):
    rng = np.random.default_rng(seed)
    for family in (
        "strong_non_gaussian",
        "mixed_kurtosis",
        "bounded_fourth",
        "gaussian",
        "bounded_shift",
        "latent_unresolved",
        "incomplete_family",
    ):
        for i in range(count):
            n = 3 + i % 2
            order = list(map(int, rng.permutation(n)))
            B = np.zeros((n, n))
            for q, v in enumerate(order):
                for u in order[:q]:
                    B[v, u] = rng.choice([-0.75, -0.5, -0.25, 0.25, 0.5, 0.75])
            # Dyadic weights, variances and fourth cumulants: all supplied
            # population moments have exact binary representations.
            M = np.eye(n)
            for v in order:
                M[v] += B[v] @ M
            variance = rng.choice([1.0, 2.0], size=n)
            if family == "gaussian":
                kappa = np.zeros(n)
            elif family in ("mixed_kurtosis", "bounded_fourth"):
                kappa = rng.choice([-1.0, 0.0, 1.0, 3.0], size=n) * variance**2
            else:
                kappa = rng.choice([2.0, 4.0, 6.0], size=n) * variance**2
            cov = (M * variance) @ M.T
            K = np.einsum("s,is,js,ks,ls->ijkl", kappa, M, M, M, M)
            error = np.zeros_like(K)
            if family == "bounded_fourth":
                for key in combinations_with_replacement(range(n), 4):
                    e = float(rng.choice([0.125, 0.25, 0.5, 1.0, 2.0]))
                    delta = e * float(rng.choice([-0.5, -0.25, 0.0, 0.25, 0.5]))
                    # Preserve exact symmetry; calibration error contains truth.
                    for perm in set(permutations(key)):
                        K[perm] += delta
                        error[perm] = e
            shift = np.zeros(n)
            affected = rng.choice(n, size=1 + i % min(n, 2), replace=False)
            shift[affected] = rng.choice([-0.75, -0.5, 0.5, 0.75], size=len(affected))
            measured = M @ shift
            shift_error = np.full(n, 0.03125 if family == "bounded_shift" else 0.0)
            graphs = [
                tuple(
                    sorted((u, v) for z, v in enumerate(ordering) for u in ordering[:z])
                )
                for ordering in permutations(range(n))
            ]
            true = tuple(
                sorted((int(u), int(v)) for v, u in zip(*np.nonzero(B), strict=True))
            )
            complete = family != "incomplete_family"
            sufficient = family != "latent_unresolved"
            if not complete:
                graphs = graphs[: max(1, len(graphs) // 2)]
            yield (
                family,
                cov,
                K,
                error,
                measured,
                shift_error,
                graphs,
                true,
                shift,
                complete,
                sufficient,
            )


def score(out, true, shift, complete, sufficient):
    truth = tuple(
        "positive" if x > 0.1 else "negative" if x < -0.1 else "within_margin"
        for x in shift
    )
    good = wrong = unknown = signed_good = 0
    for label, actual in zip(out.statuses, truth, strict=True):
        if label == "undetermined":
            unknown += 1
        elif label == actual:
            good += 1
            signed_good += int(label in {"positive", "negative"})
        else:
            wrong += 1
    return {
        "coords": len(shift),
        "correct": good,
        "wrong": wrong,
        "undetermined": unknown,
        "signed_correct": signed_good,
        "full_correct": int(out.complete_support and out.statuses == truth),
        "full_wrong": int(out.complete_support and out.statuses != truth),
        "graph_exact": int(complete and sufficient and out.feasible_graphs == (true,)),
        "graph_excluded": int(
            complete and sufficient and true not in out.feasible_graphs
        ),
        "wrong_certificate": int(out.certified),
        "covariance_feasible": out.covariance_feasible,
        "joint_rejected": out.rejected_joint_fourth,
    }


def evaluate():
    rows = defaultdict(list)
    p = Path("docs/engineering/genesis_xxix/cumulant_dev.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    for (
        family,
        cov,
        K,
        E,
        d,
        de,
        graphs,
        true,
        shift,
        complete,
        sufficient,
    ) in fixtures():
        record = {
            "cov": cov.tolist(),
            "K": K.tolist(),
            "E": E.tolist(),
            "d": d.tolist(),
            "de": de.tolist(),
            "graphs": graphs,
            "truth": true,
            "shift": shift.tolist(),
            "complete": complete,
            "causal_sufficiency": sufficient,
        }
        row = {
            "input_and_oracle_sha256": hashlib.sha256(
                json.dumps(record, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
        }
        for name, fn in [
            ("covariance", covariance_only),
            ("marginal", marginal),
            ("joint", identify),
        ]:
            t = time.process_time()
            out = fn(
                cov,
                K,
                E,
                d,
                graphs,
                complete=complete,
                causal_sufficiency=sufficient,
                shift_error=de,
            )
            row[name] = {
                "score": score(out, true, shift, complete, sufficient),
                "statuses": out.statuses,
                "feasible_count": len(out.feasible_graphs),
                "cpu_s": time.process_time() - t,
            }
        rows[family].append(row)
        head = {
            "counts": {k: len(rr) for k, rr in rows.items()},
            "totals": {
                k: {
                    name: {
                        m: sum(r[name]["score"][m] for r in rr)
                        for m in rr[0][name]["score"]
                    }
                    for name in ("covariance", "marginal", "joint")
                }
                for k, rr in rows.items()
            },
        }
        p.write_text(json.dumps({**head, "rows": rows}, indent=2) + "\n")
        if len(rows[family]) % 4 == 0:
            print(family, len(rows[family]), head["totals"][family], flush=True)


if __name__ == "__main__":
    evaluate()
