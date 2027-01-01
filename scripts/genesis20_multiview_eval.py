"""Freeze-matched synthetic replicated-sensor experiment; not operational data."""

import hashlib
import json
from collections import defaultdict
from pathlib import Path

import numpy as np

from scripts.genesis18_innovation import innovations
from scripts.genesis20_multiview_graph import rank


def cases(seed=7850491, count=24):
    rng = np.random.default_rng(seed)
    for _ in range(count):
        n = int(rng.integers(850, 1200))
        raw = rng.standard_t(8, size=(n, 8))
        rho = rng.uniform(-0.58, 0.58, 8)
        for t in range(1, n):
            raw[t] += rho * raw[t - 1]
        a, b = (int(i) for i in sorted(rng.choice(np.arange(1, 7), 2, replace=False)))
        k = b - a
        x = raw[:, 2:].copy()
        hidden = raw[:, :2]
        g = rng.uniform(0.65, 1.1)
        q = rng.uniform(0.65, 1.1) * rng.choice([-1, 1])
        w = rng.uniform(0.45, 0.8)
        n1 = rng.uniform(0.25, 0.5)
        n2 = rng.uniform(0.25, 0.5)
        e = rng.normal(size=hidden.shape)
        f = rng.normal(size=hidden.shape)
        view_a = hidden + n1 * e * hidden.std(axis=0)
        view_b = hidden + n2 * f * hidden.std(axis=0)
        x[a:, 0] += g * hidden[:-a, 0]
        x[b:, 1] += q * hidden[:-b, 0]
        x[3:, 0] += w * x[:-3, 4]
        x[2:, 1] += w * x[:-2, 5]
        x[3:, 2] += 0.65 * x[:-3, 1]
        x[2:, 3] += 0.7 * x[:-2, 0]
        perm = rng.permutation(x.shape[1])
        inv = {i: j for j, i in enumerate(perm)}
        true = {
            (inv[4], inv[0], 3),
            (inv[5], inv[1], 2),
            (inv[1], inv[2], 3),
            (inv[0], inv[3], 2),
        }
        # Analytic cancellation in aligned coordinates, adjusted for marginal
        # variance from target-independent disturbances (not supplied to fit).
        hvar = 1 / (1 - rho[0] ** 2)
        uvar = 1 / (1 - rho[2] ** 2) + g * g * hvar + w * w / (1 - rho[6] ** 2)
        opposite = -g * q * hvar / uvar
        for name, coef in [
            ("common", 0),
            ("cancel", opposite),
            ("reinforce", -opposite),
            ("overlapping", opposite),
            ("correlated_sensor", opposite),
            ("feedback", opposite),
            ("gaps", opposite),
        ]:
            y = x.copy()
            y[k:, 1] += coef * y[:-k, 0]
            # Reconstruct downstream child after changed parent.
            y[3:, 2] = raw[3:, 4] + 0.65 * y[:-3, 1]
            va, vb = view_a, view_b
            truth = set(true)
            if coef:
                truth.add((inv[0], inv[1], k))
            offset = 0  # solely used for exact paired data receipt
            if name == "overlapping":
                # Second shared parent, different aligned delay and sign.
                y[4:, 0] += 0.7 * hidden[:-4, 1]
                y[1:, 1] -= 0.7 * hidden[:-1, 1]
                y[k:, 1] += coef * 0.7 * np.r_[np.zeros(4), hidden[:-4, 1]][:-k]
                y[2:, 3] = raw[2:, 5] + 0.7 * y[:-2, 0]
                y[3:, 2] = raw[3:, 4] + 0.65 * y[:-3, 1]
            elif name == "correlated_sensor":
                vb = hidden + n2 * (0.9 * e + np.sqrt(0.19) * f) * hidden.std(axis=0)
            elif name == "feedback":
                # Recursive bidirectional influence invalidates feed-forward
                # independence of target innovation and observed past predictors.
                for t in range(2, n):
                    y[t, 0] += 0.45 * y[t - 1, 1]
                    if t >= k:
                        y[t, 1] += coef * (y[t - k, 0] - x[t - k, 0])
                y[2:, 3] = raw[2:, 5] + 0.7 * y[:-2, 0]
                y[3:, 2] = raw[3:, 4] + 0.65 * y[:-3, 1]
                truth.add((inv[1], inv[0], 1))
            elif name == "gaps":
                # Finite silent row deletions are intentional unsupported
                # stress, not regular-grid qualification.
                keep = np.ones(n, bool)
                keep[200:205] = False
                keep[400:412] = False
                va, vb, y = va[keep], vb[keep], y[keep]
            yield name, y[:, perm], va, vb, truth, (inv[0], inv[1], k), offset


def evaluate(seed=7850491, count=24):
    panels = defaultdict(list)
    for name, x, a, b, truth, pair, _ in cases(seed, count):
        d = x.shape[1]
        base = innovations(x)
        equal = innovations(np.column_stack([x, a, b]))
        mean = innovations(np.column_stack([x, (a + b) / 2]))
        equal = {e for e in equal if max(e[:2]) < d}
        mean = {e for e in mean if max(e[:2]) < d}
        predicted = rank(x, a, b)
        row = {
            "sha256": hashlib.sha256(
                x.tobytes() + a.tobytes() + b.tobytes()
            ).hexdigest()
        }
        for key, edges in [
            ("raw", base),
            ("both_views", equal),
            ("mean_view", mean),
            ("corrected", predicted.ranked_edges),
        ]:
            row[key] = {
                "exact": edges == truth,
                "tp": len(edges & truth),
                "fp": len(edges - truth),
                "fn": len(truth - edges),
                "pair": pair in edges,
            }
        row["unresolved_targets"] = list(predicted.unresolved_targets)
        panels[name].append(row)
    return {
        "seed": seed,
        "cases_per_stratum": count,
        "rows": panels,
        "summary": {
            k: {
                tag: {
                    m: sum(r[tag][m] for r in rows)
                    for m in ("exact", "tp", "fp", "fn", "pair")
                }
                for tag in ("raw", "both_views", "mean_view", "corrected")
            }
            for k, rows in panels.items()
        },
    }


if __name__ == "__main__":
    p = Path("docs/engineering/genesis_xx/multiview_development.json")
    p.write_text(json.dumps(evaluate(), indent=2) + "\n")
