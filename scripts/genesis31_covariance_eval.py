"""Authored exact synthetic worlds within declared covariance intervals."""

import json
from fractions import Fraction as F
from itertools import permutations, product
from pathlib import Path
from time import process_time

from scripts.genesis29_residual_cumulants import _dag

from scripts.genesis31_covariance_family import contract_only, identify, marginal


def problem(i, kind):
    n = 2 if kind == "scaled" else 3
    if kind == "sparse":
        truth = ((0, 1), (0, 2)) if i % 2 == 0 else ((0, 1), (1, 2))
        skeleton = tuple(sorted(tuple(sorted(e)) for e in truth))
        graphs = []
        for directions in product((0, 1), repeat=len(skeleton)):
            g = tuple(
                sorted(
                    (b, a) if d else (a, b)
                    for (a, b), d in zip(skeleton, directions, strict=True)
                )
            )
            try:
                _dag(g, n)
            except ValueError:
                continue
            graphs.append(g)
    else:
        truth = tuple((k, j) for k in range(n) for j in range(k + 1, n))
        graphs = [
            tuple(sorted((a, b) for j, a in enumerate(p) for b in p[j + 1 :]))
            for p in permutations(range(n))
        ]
    B = [[F() for _ in range(n)] for _ in range(n)]
    for j, k in truth:
        B[k][j] = F((-1) ** (i + j + k) * (1 + (i + j * k) % 3), 4)
    A = [[F(j == k) for k in range(n)] for j in range(n)]
    for j in range(n):
        for k in range(j):
            A[j][k] = sum(B[j][h] * A[h][k] for h in range(j))
    v = [F(1 + (i + j) % 2) for j in range(n)]

    def cov(var):
        return [
            [sum(A[j][k] * A[l][k] * var[k] for k in range(n)) for l in range(n)]
            for j in range(n)
        ]

    worlds = [cov(v)]
    if kind == "scaled":
        worlds.append(cov([2 * x for x in v]))
    elif kind != "sparse":
        worlds.extend(
            cov([x * F(2 + (j * r) % 3) for j, x in enumerate(v)]) for r in [1, 2]
        )
    centers, errors = [], []
    err = F(1 + i % 3, 25)
    for r, S in enumerate(worlds):
        # Known exact world is inside every entry bound. Independent errors
        # need not be assumed: both symmetric estimates agree.
        centers.append(
            [
                [S[j][k] + err * F((j + k + r + i) % 3 - 1, 2) for k in range(n)]
                for j in range(n)
            ]
        )
        errors.append([[err for _ in range(n)] for _ in range(n)])
    local = [F(1 if j == i % n else 0) for j in range(n)]
    d = [sum(A[j][k] * local[k] for k in range(n)) for j in range(n)]
    expected = tuple("positive" if x else "within_margin" for x in local)
    return (centers, errors, d, graphs), truth, expected, worlds


def main():
    methods = {"marginal": marginal, "contract": contract_only, "joint": identify}
    results = {}
    for kind in ("sparse", "stable", "scaled"):
        cells = {
            name: {
                "panels": 0,
                "coordinates": 0,
                "correct": 0,
                "wrong": 0,
                "complete": 0,
                "graph": 0,
                "exclusions": 0,
                "boxes_examined": 0,
                "cpu": 0.0,
            }
            for name in methods
        }
        for i in range(8):
            p, true, expected, _ = problem(i, kind)
            for name, fn in methods.items():
                start = process_time()
                res = fn(
                    *p,
                    complete=True,
                    causal_sufficiency=True,
                    stable_mechanism=True,
                    margin=F(1, 10),
                    max_leaves=16,
                )
                cell = cells[name]
                cell["cpu"] += process_time() - start
                cell["panels"] += 1
                cell["coordinates"] += len(expected)
                cell["correct"] += sum(
                    a == b for a, b in zip(res.statuses, expected, strict=True)
                )
                cell["wrong"] += sum(
                    a != b and a != "undetermined"
                    for a, b in zip(res.statuses, expected, strict=True)
                )
                cell["complete"] += int(res.statuses == expected)
                cell["graph"] += int(res.feasible_graphs == (true,))
                cell["exclusions"] += int(true not in res.feasible_graphs)
                cell["boxes_examined"] += res.boxes_examined
        results[kind] = cells
    Path(
        "docs/engineering/genesis_xxxi/bounded_covariance_development.json"
    ).write_text(json.dumps(results, indent=2) + "\n")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
