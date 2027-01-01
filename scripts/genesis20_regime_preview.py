"""Reproduce the partial changing-mechanism developer exploration."""

import json
from collections import defaultdict
from pathlib import Path

from scripts.genesis18_innovation import innovations
from scripts.genesis20_regime_eval import new_cases
from scripts.genesis20_regime_graph import rank


def evaluate():
    rows = defaultdict(list)
    bounds = {"regime_common": 16, "regime_mixed": 16, "regime_change": 15}
    for group, x, ys in new_cases(count=16):
        if len(rows[group]) >= bounds[group]:
            continue
        pred = rank(x)
        base = innovations(x)
        row = {
            "changed": ys[0] != ys[1],
            "baseline_segment_correct": sum(base == y for y in ys),
            "spectral_segment_correct": sum(pred.pooled_spectral == y for y in ys),
            "joint_segment_correct": sum(pred.common_graph == y for y in ys),
            "segment_views_correct": sum(
                e == y for e, y in zip(pred.segment_graphs, ys, strict=True)
            ),
            "views_disagree": len(set(pred.segment_graphs)) > 1,
        }
        rows[group].append(row)
    return {
        "counts": {k: len(v) for k, v in rows.items()},
        "sums": {k: {j: sum(d[j] for d in v) for j in v[0]} for k, v in rows.items()},
        "rows": rows,
    }


if __name__ == "__main__":
    Path("docs/engineering/genesis_xx/regime_changing_dev.json").write_text(
        json.dumps(evaluate(), indent=2) + "\n"
    )
