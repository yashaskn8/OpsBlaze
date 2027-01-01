"""Matched raw-only regime comparison. All simulated labels remain in grader."""

import hashlib
import json
from collections import defaultdict
from pathlib import Path

import numpy as np

from scripts.genesis18_hidden_guard import controls
from scripts.genesis18_innovation import DOC, fresh, innovations
from scripts.genesis20_regime_graph import rank


def new_cases(seed=482471, count=32):
    rng = np.random.default_rng(seed)
    for _ in range(count):
        n = int(rng.integers(750, 1000))
        d = 6
        a, b = sorted(rng.choice(np.arange(1, 7), 2, replace=False))
        k = int(b - a)
        direct = rng.uniform(0.45, 0.85) * rng.choice([-1, 1])
        c = rng.uniform(0.65, 0.9) * rng.choice([-1, 1])
        # Known structural graph stays fixed while a shared driver is
        # substantially weaker in one regime than the other.
        raw = []
        for i in range(2):
            y = rng.standard_t(8, size=(n // 2 + (n % 2 if i else 0), d + 1))
            rho = rng.uniform(-0.65, 0.65, d + 1)
            for t in range(1, len(y)):
                y[t] += rho * y[t - 1]
            y[:, 0] *= 0.35 if i else 2.5
            y[a:, 1] += c * y[:-a, 0]
            y[b:, 2] += 0.85 * y[:-b, 0]
            y[1:, 1] += 0.7 * y[:-1, 3]
            y[2:, 2] += 0.7 * y[:-2, 4]
            raw.append(y)
        perm = rng.permutation(np.arange(1, d + 1))
        loc = {v: i for i, v in enumerate(perm)}
        base = {
            (loc[3], loc[1], 1),
            (loc[4], loc[2], 2),
            (loc[2], loc[5], 4),
            (loc[1], loc[6], 2),
        }
        for group in ("regime_common", "regime_mixed", "regime_change"):
            yy = []
            gold = []
            for i, z in enumerate(raw):
                y = z.copy()
                strength = (
                    direct
                    if group == "regime_mixed" or (group == "regime_change" and i == 0)
                    else 0.0
                )
                if strength:
                    y[k:, 2] += strength * y[:-k, 1]
                y[4:, 5] += 0.75 * y[:-4, 2]
                y[2:, 6] += 0.75 * y[:-2, 1]
                yy.append(y[:, perm])
                gold.append(base | ({(loc[1], loc[2], k)} if strength else set()))
            yield group, np.concatenate(yy), gold


def evaluate():
    p = Path("docs/engineering/genesis_xx/regime_dev.json")
    rows = defaultdict(list)

    def grade(g, x, truth):
        pred = rank(x)
        base = innovations(x)
        worlds = (pred.common_graph, pred.pooled_spectral)
        entry = {"input": hashlib.sha256(x.tobytes()).hexdigest()}
        if truth[0] == truth[1]:
            y = truth[0]
            for name, edges in zip(
                ("xviii", "spectral", "joint"),
                (base, worlds[1], worlds[0]),
                strict=True,
            ):
                entry[name] = {
                    "exact": edges == y,
                    "tp": len(edges & y),
                    "fp": len(edges - y),
                    "fn": len(y - edges),
                }
        else:
            for name, edges in zip(
                ("xviii", "spectral", "joint"),
                (base, worlds[1], worlds[0]),
                strict=True,
            ):
                entry[name] = {
                    "both_exact": all(edges == y for y in truth),
                    "segment_exact_count": sum(edges == y for y in truth),
                }
            entry["segment_alternatives_exact_count"] = sum(
                e == y for e, y in zip(pred.segment_graphs, truth, strict=True)
            )
            entry["any_disagreement"] = any(
                edges != worlds[0] for edges in pred.segment_graphs
            )
        rows[g].append(entry)
        if len(rows[g]) % 8 == 0:
            print(g, len(rows[g]), flush=True)
        totals = {
            f: {
                m: {k: sum(r[m][k] for r in rr) for k in rr[0][m]}
                for m in ("xviii", "spectral", "joint")
            }
            for f, rr in rows.items()
        }
        p.write_text(json.dumps({"totals": totals, "rows": rows}, indent=2) + "\n")

    seed = json.loads((DOC / "innovation_protocol.json").read_text())["seed"]
    for g, x, y in fresh(seed):
        if g == "hidden":
            grade("historical_hidden", x, [y, y])
    for g, x, y, _ in controls(
        json.loads((DOC / "hidden_guard_protocol.json").read_text())["seed"]
    ):
        if g == "both":
            grade("historical_mixed", x, [y, y])
    for g, x, y in new_cases():
        grade(g, x, y)


if __name__ == "__main__":
    evaluate()
