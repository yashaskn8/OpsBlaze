"""Additional blind controls for frozen temporal candidates. No outcome enters fitting."""

from collections import Counter
from hashlib import sha256
from pathlib import Path
import argparse
import json
import time
import numpy as np

from scripts import genesis29_temporal_joint_sparse as J
from scripts import target_recovery_causal_temporal as T
from scripts.target_recovery_grade import paired, recover

GROUPS = ("null", "memory", "adjacent", "feedback", "recording", "low_signal")


def sample(rng, group):
    n, d = int(rng.integers(420, 701)), 3
    z = rng.normal(size=n + 120)
    x = np.zeros((len(z), d))
    noise = rng.normal(size=x.shape)
    poles = rng.uniform(-0.67, 0.67, d)
    response = rng.uniform(-0.49, 0.49, d)
    driver = rng.uniform(-0.76, 0.76)
    loads = rng.choice([-1, 1], d) * rng.uniform(0.25, 0.85, d)
    lag = rng.integers(1, 5, d)
    if group == "null":
        edges = []
    elif group == "feedback":
        # Uniform absolute row sums below 1 guarantee stability even with delays.
        edges = [(0, 1, 2, 0.38), (1, 2, 1, -0.4), (2, 0, 3, 0.35)]
    else:
        a = int(rng.integers(1, 4))
        weight = 0.21 if group == "low_signal" else 0.65
        edges = [(0, 1, a, weight), (1, 2, 2, -weight)]
        if group == "adjacent":
            edges.append((0, 1, a + 1, rng.choice([-0.56, 0.56])))
    for t in range(4, len(z)):
        z[t] += driver * z[t - 1]
        noise[t] += poles * noise[t - 1]
        x[t] = response * x[t - 1] + noise[t] + loads * z[t - lag]
        for u, v, k, w in edges:
            x[t, v] += w * x[t - k, u]
    x, z = x[120:], z[120:]
    a, b = z + rng.normal(0, 0.65, n), z + rng.normal(0, 0.56, n)
    mask = rng.random(n) >= (0.12 if group == "recording" else 0.02)
    x[rng.random(x.shape) < (0.13 if group == "recording" else 0.025)] = np.nan
    indices = rng.permutation(d)
    obs = dict(
        x=x[mask][:, indices],
        view_a=a[mask],
        view_b=b[mask],
        timestamps=np.flatnonzero(mask),
        order=4,
        replicate_scope_verified=True,
        white_errors_verified=True,
        state_scope_verified=True,
        gaussian_ar_scope_verified=True,
        noninformative_missingness=True,
    )
    ix = np.argsort(indices)
    truth = frozenset((int(ix[u]), int(ix[v]), k) for u, v, k, _ in edges)
    return obs, truth


def main():
    def digest(p):
        return sha256(Path(p).read_bytes().replace(b"\r\n", b"\n")).hexdigest()

    if (
        digest(T.__file__)
        != "4ceec4e059c521dd3ac6bfd1179373fbeb803c41c61fada90b63a5fc5b34446f"
    ):
        raise ValueError("temporal candidate changed")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("seed", type=int, help="New independent generator seed")
    args = parser.parse_args()
    rng = np.random.default_rng(args.seed)
    src = sha256()
    prediction = sha256()
    reports = {}
    rows = []
    for group in GROUPS:
        for i in range(12):
            kw, truth = sample(rng, group)
            for k in ("x", "view_a", "view_b", "timestamps"):
                kw[k].setflags(write=False)
                src.update(kw[k].tobytes())
            preds = []
            for func in (J.joint_sparse_hypotheses, T.joint_sparse_hypotheses):
                start = time.process_time()
                result = func(**kw)
                elapsed = time.process_time() - start
                prediction.update(str(sorted(result.edge_lags)).encode())
                preds.append((result.edge_lags, elapsed, result.status))
            assert preds[0][2] == preds[1][2]
            rows.append((truth, *preds))
        reports[group] = score(rows[-12:])
    reports["all"] = score(rows)
    data = {
        "panels": reports,
        "source": src.hexdigest(),
        "prediction": prediction.hexdigest(),
        "baseline_sha256": digest(J.__file__),
        "candidate_sha256": digest(T.__file__),
    }
    print(json.dumps(data, indent=2, allow_nan=False))


def score(rows):
    truth, baseline, proposed = zip(*rows, strict=True)
    result = {}
    for name, block in [("J", baseline), ("profile", proposed)]:
        graphs, cpu, status = zip(*block, strict=True)
        result[name] = dict(
            **recover(truth, graphs), cpu=sum(cpu), status=Counter(status)
        )
    result["paired"] = paired(
        [x[0] == y for x, y in zip(baseline, truth, strict=True)],
        [x[0] == y for x, y in zip(proposed, truth, strict=True)],
    )
    return result


if __name__ == "__main__":
    main()
