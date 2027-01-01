"""Separate loss of marginal screening from error-corrected moments."""

import json
from collections import defaultdict
from pathlib import Path

import numpy as np

from scripts.genesis20_multiview_eval import cases
from scripts.genesis20_multiview_graph import _estimate, rank


def ordinary_unfiltered(x, a, b, order=6):
    # Same all-lag search, coefficients, nuisance-estimation loop, threshold and
    # two measurements as corrected model; only replace cross-view equations
    # with conventional equations on the average measured proxy.
    d = x.shape[1]
    x = (x - x.mean(axis=0)) / x.std(axis=0)
    z = (a + b) / 2
    z = (z - z.mean(axis=0)) / np.sqrt((a.var(axis=0) + b.var(axis=0)) / 2)
    t = np.arange(order, len(x))
    design = np.column_stack([x[t - l] for l in range(1, order + 1)])
    prox = np.column_stack([z[t - l] for l in range(1, order + 1)])
    edges = set()
    for j in range(d):
        cols = np.flatnonzero(np.arange(d * order) % d != j)
        fit = np.column_stack([design[:, cols], prox])
        out = _estimate(fit, fit, x[t, j])
        if out is not None:
            coef, se = out
            edges.update(
                (int(idx % d), j, int(idx // d + 1))
                for idx in cols[np.abs(coef[: len(cols)]) >= 4 * se[: len(cols)]]
            )
    return edges


def evaluate():
    rows = defaultdict(list)
    for name, x, a, b, truth, pair, _ in cases():
        base = ordinary_unfiltered(x, a, b)
        pred = rank(x, a, b)

        def score(edges, truth=truth, pair=pair):
            return {
                "exact": edges == truth,
                "tp": len(edges & truth),
                "fp": len(edges - truth),
                "fn": len(truth - edges),
                "pair": pair in edges,
            }

        rows[name].append(
            {
                "ordinary_unfiltered": score(base),
                "corrected_unfiltered": score(pred.ranked_edges),
            }
        )
    return {
        "panels": {
            key: {
                tag: {
                    m: sum(r[tag][m] for r in rr)
                    for m in ("exact", "tp", "fp", "fn", "pair")
                }
                for tag in ("ordinary_unfiltered", "corrected_unfiltered")
            }
            for key, rr in rows.items()
        },
        "rows": rows,
    }


if __name__ == "__main__":
    Path("docs/engineering/genesis_xx/multiview_ablation.json").write_text(
        json.dumps(evaluate(), indent=2) + "\n"
    )
