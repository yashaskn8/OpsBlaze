"""Authored development controls; independent qualification held separately."""

import json
from fractions import Fraction as F
from itertools import permutations, product
from math import prod
from pathlib import Path
from time import process_time

import numpy as np
from scripts.genesis29_residual_cumulants import identify as fourth_only

from scripts.genesis30_multiregime_cumulants import (
    identify,
    independent_regimes,
    marginal_sixth,
)


def problem(n=2, i=0, family="sixth"):
    # A lower-triangular mixing matrix A from recursive structural rows.
    beta = [[F() for _ in range(n)] for _ in range(n)]
    for j in range(1, n):
        for k in range(j):
            beta[j][k] = F((-1) ** (i + j + k) * (1 + (i + j * k) % 3), 4)
    A = [[F(j == k) for k in range(n)] for j in range(n)]
    for j in range(n):
        for k in range(j):
            A[j][k] = sum(beta[j][h] * A[h][k] for h in range(j))
    v = [F(1 + (i + j) % 2) for j in range(n)]
    # P(noise=0)=1-1/h, P(noise=+/-sqrt(h*v))=1/(2h).
    # Even moments v,h v²,h² v³. Gaussian is a separate true law.
    h = [3 if family != "mixed" else 2 + (i + j) % 4 for j in range(n)]
    gaussian = family in {"scaled_gaussian", "regulated_gaussian"}
    k4 = [F(0) if gaussian else (z - 3) * vv**2 for z, vv in zip(h, v, strict=True)]
    k6 = [
        F(0) if gaussian else (z * z - 15 * z + 30) * vv**3
        for z, vv in zip(h, v, strict=True)
    ]

    def cov(var):
        return [
            [sum(A[j][k] * A[l][k] * var[k] for k in range(n)) for l in range(n)]
            for j in range(n)
        ]

    def tensor(order, kappa):
        t = np.empty((n,) * order, dtype=object)
        for c in product(range(n), repeat=order):
            t[c] = sum(kappa[k] * prod(A[j][k] for j in c) for k in range(n))
        return t

    fourth, sixth = tensor(4, k4), tensor(6, k6)
    e4 = np.zeros_like(fourth)
    e6 = np.zeros_like(sixth)
    if family == "noisy_sixth":
        error = F(2 + i % 4, 2)
        for c in product(range(n), repeat=6):
            sixth[c] += error * F((sum(c) * 3 + i) % 3 - 1, 2)
            e6[c] = error
    regimes = []
    if family == "scaled_gaussian":
        regimes = [cov([2 * x for x in v])]
    elif family == "regulated_gaussian":
        regimes = [cov([x * F(2 + j + i % 2) for j, x in enumerate(v)])]
    shift_local = [F(1 if j == i % n else 0) for j in range(n)]
    shift = [sum(A[j][k] * shift_local[k] for k in range(n)) for j in range(n)]
    true = tuple((k, j) for k in range(n) for j in range(k + 1, n))
    graphs = [
        tuple(sorted((a, b) for j, a in enumerate(p) for b in p[j + 1 :]))
        for p in permutations(range(n))
    ]
    expected = tuple("positive" if x else "within_margin" for x in shift_local)
    return (
        (cov(v), fourth, e4, shift, graphs),
        {
            "complete": True,
            "causal_sufficiency": True,
            "stable_mechanism": True,
            "regime_covariances": regimes,
            "sixth": sixth,
            "sixth_error": e6,
            "margin": F(1, 10),
        },
        true,
        expected,
    )


def main():
    result = {}
    for name in (
        "sixth",
        "noisy_sixth",
        "mixed",
        "scaled_gaussian",
        "regulated_gaussian",
    ):
        methods = {
            "fourth": fourth_only,
            "independent": independent_regimes,
            "marginal": marginal_sixth,
            "joint": identify,
        }
        cells = {
            m: {
                "panels": 0,
                "coordinates": 0,
                "decisive": 0,
                "correct": 0,
                "wrong": 0,
                "support": 0,
                "graph": 0,
                "exclusions": 0,
                "cpu_seconds": 0.0,
            }
            for m in methods
        }
        for i in range(8):
            p, kw, truth, expected = problem(2 + i % 2, i, name)
            for label, fn in methods.items():
                start = process_time()
                if label == "fourth":
                    out = fn(
                        *p, complete=True, causal_sufficiency=True, margin=kw["margin"]
                    )
                else:
                    out = fn(*p, **kw)
                cell = cells[label]
                cell["cpu_seconds"] += process_time() - start
                cell["panels"] += 1
                cell["coordinates"] += len(expected)
                cell["decisive"] += sum(v != "undetermined" for v in out.statuses)
                cell["correct"] += sum(
                    a == b for a, b in zip(out.statuses, expected, strict=True)
                )
                cell["wrong"] += sum(
                    a != b and a != "undetermined"
                    for a, b in zip(out.statuses, expected, strict=True)
                )
                cell["support"] += int(tuple(out.statuses) == expected)
                cell["graph"] += int(out.feasible_graphs == (truth,))
                cell["exclusions"] += int(truth not in out.feasible_graphs)
        result[name] = cells
    path = Path("docs/engineering/genesis_xxx/residual_multiregime_development.json")
    path.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
