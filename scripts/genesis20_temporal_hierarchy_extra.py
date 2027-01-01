"""Strong same-information replay on the disclosed hierarchy stress panel."""

from pathlib import Path
from collections import defaultdict
import argparse
import json
from scripts.genesis20_temporal_hierarchy_eval import systems
from scripts.genesis20_temporal_hierarchy import prepare_paired
from scripts.genesis20_temporal_joint import joint_hypotheses
from scripts.genesis20_temporal_local import _dense
from scripts.genesis20_temporal import _lag_views


def evaluate(path):
    rows = defaultdict(lambda: [0, 0, 0, 0])
    n = 0
    for x, raw, t, _, poles, y in systems():
        s = prepare_paired(
            x,
            raw,
            (1, 2),
            timestamps=t,
            raw_timestamps=t,
            evidence_verified=True,
            declared_poles=poles,
            recurrence_verified=True,
        )
        d = joint_hypotheses(s.values, timestamps=s.ticks).edge_lags
        h = _lag_views(s.values, s.ticks, 1.0, 8)
        g = set()
        for j in range(s.values.shape[1]):
            fit = _dense(h, 6, j)
            if fit is not None:
                g.update(fit[0])
        for name, pred in [("D_same_info", d), ("dense_same_info", g)]:
            vals = [int(y == pred), len(y & pred), len(pred - y), len(y - pred)]
            rows[name] = [a + b for a, b in zip(rows[name], vals, strict=True)]
        n += 1
        path.write_text(
            json.dumps(
                {
                    "scope": "same disclosed 16 synthetic stress plants",
                    "n": n,
                    "columns": ["exact", "tp", "fp", "fn"],
                    "totals": dict(rows),
                },
                indent=2,
            )
            + "\n"
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("path", type=Path)
    evaluate(p.parse_args().path)
