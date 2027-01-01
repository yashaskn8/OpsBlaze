import json
import random
from pathlib import Path


def outages():
    rng = random.Random(
        json.loads((Path(__file__).resolve().parent / "seed_outage.json").read_text())
    )
    for r in range(100):
        d = rng.randrange(3, 7)
        n = rng.randrange(d + 1, d + 5)
        xy = [(rng.randrange(4), rng.randrange(3), rng.randrange(2)) for i in range(n)]
        # Decision is defined by quotient of states, observables are coordinate relations on membership sets,
        # not iid per-world per-probe supports; also creates nondiscriminating structural twins.
        labels = ["group" + str((x + y) % 3) for x, y, z in xy]
        probes = []
        for j in range(d):
            a, b, c, w = [rng.randrange(1, 4) for _ in range(4)]
            su = []
            for x, y, z in xy:
                val = (a * x + b * y + c * z + w) % 3
                ss = {str(val)}
                if r % 3 == 2 and z and j % 2 == 0:
                    ss.add(str((val + 1) % 3))
                su.append(sorted(ss))
            probes.append([f"s{j}", 1 + (j + r) % 2, su])
        yield [
            labels,
            probes,
            rng.randrange(2, 7),
            rng.randrange(2, min(d, 5) + 1),
            1 + r % 2,
        ]
