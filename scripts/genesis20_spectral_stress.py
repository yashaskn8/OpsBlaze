"""Post-freeze, author-run transfer controls. Uses no external services or data."""

import hashlib
import json
from pathlib import Path

import numpy as np

from scripts.genesis18_innovation import innovations
from scripts.genesis20_spectral_graph import infer


def stress(seed=170491, n_cases=24):
    rng = np.random.default_rng(seed)
    records = []
    for _ in range(n_cases):
        n = int(rng.integers(450, 760))
        # One unobserved persistent disturbance reaches both channels. Measured
        # upstream innovations also feed the source, never pure instruments.
        a, b = sorted(rng.choice(np.arange(1, 7), 2, replace=False))
        k = int(b - a)
        inn = rng.standard_t(7, (n, 6))
        rho = rng.uniform(-0.68, 0.68, 6)
        for t in range(1, n):
            inn[t] += rho * inn[t - 1]
        x = inn.copy()
        h, i, j = 0, 1, 2
        g = rng.uniform(0.65, 1.25)
        q = rng.uniform(0.65, 1.25) * rng.choice([-1, 1])
        w = rng.uniform(0.45, 0.85)
        x[2:, i] += w * x[:-2, 3]
        x[a:, i] += g * x[:-a, h]
        x[b:, j] += q * x[:-b, h]
        x[3:, j] += 0.7 * x[:-3, 4]
        # Near cancellation of population-lag covariance, not of the true
        # structural edge. Scoring the unobserved phase as a predictor is forbidden.
        hvar = 7 / (7 - 2) / (1 - rho[h] ** 2)
        uvar = (
            7 / (7 - 2) / (1 - rho[i] ** 2)
            + g * g * hvar
            + w * w * 7 / (7 - 2) / (1 - rho[3] ** 2)
        )
        cancel = -g * q * hvar / uvar
        perm = rng.permutation(np.arange(1, 6))
        pos = {raw: idx for idx, raw in enumerate(perm)}
        true = {
            (pos[3], pos[i], 2),
            (pos[4], pos[j], 3),
            (pos[i], pos[j], k),
            (pos[j], pos[5], 1),
        }
        for group, c in [
            ("cancel", cancel * rng.uniform(0.9, 1.1)),
            ("aligned", -cancel),
        ]:
            y = x.copy()
            y[k:, j] += c * y[:-k, i]
            y[1:, 5] += 0.7 * y[:-1, j]
            observed = y[:, perm]
            row = {
                "group": group,
                "input": hashlib.sha256(observed.tobytes()).hexdigest(),
            }
            for name, fn in [("xviii", innovations), ("spectral", infer)]:
                phat = fn(observed)
                row[name] = {
                    "exact": phat == true,
                    "extra": len(phat - true),
                    "missed": len(true - phat),
                    "pair": (pos[i], pos[j], k) in phat,
                }
            records.append(row)
    return {
        "seed": seed,
        "pairs": n_cases,
        "rows": records,
        "totals": {
            g: {
                tag: {
                    m: sum(r[tag][m] for r in records if r["group"] == g)
                    for m in ("exact", "extra", "missed", "pair")
                }
                for tag in ("xviii", "spectral")
            }
            for g in ("cancel", "aligned")
        },
    }


if __name__ == "__main__":
    p = Path("docs/engineering/genesis_xx/spectral_stress.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(stress(), indent=2) + "\n")
