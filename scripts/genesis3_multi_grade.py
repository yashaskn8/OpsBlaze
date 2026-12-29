"""Offline synthetic falsification only. Run python -m scripts.genesis3_multi_grade."""

import hashlib
import json
import platform
import time
from pathlib import Path

import numpy as np

from scripts import genesis3_mechanism

DOCS = Path("docs/engineering/titan_genesis_iii")
PROTOCOL = DOCS / "multi_protocol.json"
PIN = "d39d6f01a29631b646b4a21d83f9fcc06d35d3f3a16b49a5ad38a4ad4a82df0f"
PLAN = json.loads(PROTOCOL.read_text(encoding="utf-8"))
METHODS = ("candidate", "marginal", "conditional", "likelihood")


def digest(path):
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def cases(family, rng):
    """Pair arms on one random graph. Node IDs are shuffled before inference."""
    edges = [(j - 1, j) for j in range(1, 8)]
    if family == "fork":
        edges = [(0, j) for j in range(1, 8)]
    elif family == "colliders":
        edges = [(i, j) for j in range(2, 8) for i in (j - 2, j - 1)]
    elif family == "sparse":
        edges = [
            (int(i), j)
            for j in range(1, 8)
            for i in rng.choice(j, min(j, rng.integers(1, 3)), replace=False)
        ]
    weights = np.zeros((8, 8))
    for i, j in edges:
        weights[i, j] = rng.choice([-1, 1]) * rng.uniform(0.35, 0.95)
    noise = rng.normal(size=(512 + 40 * 24, 8))
    ids = rng.permutation(8).tolist()
    graph = tuple((ids[i], ids[j]) for i, j in edges)
    graphs = (graph,)
    if family == "confounded":
        noise[:, :2] += 1.5 * rng.normal(size=(len(noise), 1))
    elif family == "near_reverse":
        weights[0, 1] = 1
        noise[:, 1] *= 0.06
        graphs += (((ids[1], ids[0]), *graph[1:]),)

    def propagate(errors, coefficients):
        x = errors.copy()
        for source, child in edges:
            x[:, child] += coefficients[source, child] * x[:, source]
        aligned = np.empty_like(x)
        aligned[:, ids] = x
        return aligned

    history = propagate(noise[:-24], weights)
    fit, calibration = history[:512], history[512:].reshape(39, 24, 8)
    for arm in PLAN["arms"]:
        errors, coefficients = noise[-24:].copy(), weights.copy()
        changed = set()
        if arm in ("slope", "double_slope", "mixed"):
            eligible = sorted({j for _, j in edges})
            for j in rng.choice(
                eligible, 2 if arm == "double_slope" else 1, replace=False
            ):
                i = rng.choice([i for i, k in edges if k == j])
                coefficients[i, j] += rng.choice([-0.45, 0.45, -1.0, 1.0])
                changed.add(int(j))
        if arm in ("shift", "double_shift", "mixed"):
            for k in range(2 if arm == "double_shift" else 1):
                force = (
                    family in ("near_reverse", "confounded")
                    and arm != "mixed"
                    and k == 0
                )
                j = 0 if force else int(rng.choice(sorted(set(range(8)) - changed)))
                errors[:, j] += rng.choice([-0.65, 0.65, -1.5, 1.5])
                changed.add(j)
        yield (
            fit,
            calibration,
            propagate(errors, coefficients),
            graphs,
            {ids[j] for j in changed},
        )


def decide(panel):
    """Rank comparison against the second largest maximum for 39 normal blocks."""
    maxima = panel[:, :-1].max(axis=(0, 2))
    hits = panel[:, -1] > np.partition(maxima, -2)[-2]
    common = hits.all(axis=0)
    return set(np.where(common)[0].tolist()), set(
        np.where(hits.any(axis=0) & ~common)[0].tolist()
    )


def baseline(fit, cal, obs, graphs, method):
    blocks = np.concatenate((cal, obs[None]))
    width = len(obs)
    if method == "marginal":
        graphs = ((),)
    cache = {}
    panel = np.empty((len(graphs), len(blocks), fit.shape[1]))
    for g, graph in enumerate(graphs):
        for j in range(fit.shape[1]):
            parents = tuple(sorted(i for i, k in graph if k == j))
            key = j, parents
            if key not in cache:
                x = np.column_stack((np.ones(len(fit)), fit[:, parents]))
                z = np.concatenate(
                    (np.ones((*blocks.shape[:2], 1)), blocks[:, :, parents]), axis=2
                )
                beta = np.linalg.lstsq(x, fit[:, j], rcond=None)[0]
                sigma = np.std(fit[:, j] - x @ beta, ddof=len(beta))
                residual = (blocks[:, :, j] - z @ beta) / sigma
                if method == "likelihood":
                    # Block-wise MLE projection, with free block variance.
                    q, _ = np.linalg.qr(z)
                    fitted = (q @ (q.swapaxes(1, 2) @ residual[..., None]))[..., 0]
                    var = np.mean((residual - fitted) ** 2, axis=1)
                    score = np.sum(residual**2, axis=1) - width * (1 + np.log(var))
                else:
                    leverage = np.sum((z @ np.linalg.inv(x.T @ x)) * z, axis=2)
                    residual /= np.sqrt(1 + leverage)
                    mean = np.abs(residual.sum(axis=1)) / np.sqrt(width)
                    energy = (np.sum(residual**2, axis=1) - width) / np.sqrt(2 * width)
                    score = np.maximum(mean, energy)
                if not np.isfinite(score).all():
                    raise ValueError("invalid comparator score")
                cache[key] = score
            panel[g, :, j] = cache[key]
    return decide(panel)


def counts(truth, selected, ambiguous):
    if selected & ambiguous or not (selected | ambiguous) <= set(range(8)):
        raise ValueError("invalid node sets")
    return (
        selected == truth,
        len(truth & selected),
        len(selected - truth),
        len(truth - selected),
        bool(selected - truth),
        bool(ambiguous),
        len(ambiguous),
        len(truth & ambiguous),
    )


def summarize(rows):
    rows = rows.reshape(-1, 8)
    exact, tp, fp, fn, errors, disputed, nodes, relevant = rows.sum(axis=0).tolist()
    n = len(rows)
    return {
        "n": n,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "exact": exact / n,
        "family_error": errors / n,
        "family_errors": errors,
        "ambiguous_trials": disputed,
        "ambiguous_nodes": nodes,
        "ambiguous_true_nodes": relevant,
        "micro_f1": 2 * tp / (2 * tp + fp + fn) if tp + fp + fn else None,
    }


def compare(rows):
    """Paired weights for 4,000 stratified bootstrap draws including all arms per graph."""
    methods, families, reps, arms, _ = rows.shape
    rng = np.random.default_rng(PLAN["bootstrap_seed"])
    weights = rng.multinomial(reps, np.full(reps, 1 / reps), size=(4000, families))
    sums = rows[..., :4].sum(axis=3).reshape(methods, families * reps, 4)
    draws = weights.reshape(4000, -1).astype(float) @ sums
    exact, tp, fp, fn = draws.transpose(2, 0, 1)
    metrics = {
        "exact": exact / (families * reps * arms),
        "micro_f1": 2 * tp / (2 * tp + fp + fn),
    }
    return {
        name: {
            metric: np.quantile(values[0] - values[i], [0.025, 0.975]).tolist()
            for metric, values in metrics.items()
        }
        for i, name in enumerate(METHODS)
        if i
    }


def run():
    if (
        digest(PROTOCOL) != PIN
        or digest(genesis3_mechanism.__file__) != PLAN["candidate_sha256"]
    ):
        raise ValueError("study pin mismatch")
    families, reps, arms = PLAN["families"], PLAN["replicates"], PLAN["arms"]
    rows = np.zeros((len(METHODS), len(families), reps, len(arms), 8), dtype=int)
    wall, cpu = {name: [] for name in METHODS}, dict.fromkeys(METHODS, 0.0)
    predictions = hashlib.sha256()
    trial = 0
    for f, family in enumerate(families):
        for r in range(reps):
            rng = np.random.default_rng([PLAN["seed"], f, r])
            for a, (_, case) in enumerate(zip(arms, cases(family, rng), strict=True)):
                *inputs, truth = case
                for offset in range(len(METHODS)):
                    i = (trial + offset) % len(METHODS)
                    name = METHODS[i]
                    start, process = time.perf_counter(), time.process_time()
                    if name == "candidate":
                        result = genesis3_mechanism.localize(*inputs)
                        selected, ambiguous = (
                            set(result.selected),
                            set(result.ambiguous),
                        )
                    else:
                        selected, ambiguous = baseline(*inputs, name)
                    cpu[name] += time.process_time() - process
                    wall[name].append(time.perf_counter() - start)
                    predictions.update(
                        json.dumps(
                            [trial, name, sorted(selected), sorted(ambiguous)]
                        ).encode()
                    )
                    rows[i, f, r, a] = counts(truth, selected, ambiguous)
                trial += 1
    costs = {
        name: {
            "calls": len(times),
            "wall_seconds": sum(times),
            "cpu_seconds": cpu[name],
            "wall_ms_p50_p95": np.quantile(
                np.array(times) * 1000, [0.5, 0.95]
            ).tolist(),
        }
        for name, times in wall.items()
    }
    pools = {"all": rows, "two": rows[:, :, :, [2, 4, 5]]}
    breakdown = {
        **pools,
        **dict(zip(families, rows.swapaxes(0, 1), strict=True)),
        **dict(zip(arms, np.moveaxis(rows, 3, 0), strict=True)),
    }
    scores = {
        group: {
            name: summarize(block) for name, block in zip(METHODS, data, strict=True)
        }
        for group, data in breakdown.items()
    }
    return {
        "protocol_sha256": PIN,
        "grader_sha256": digest(__file__),
        "candidate_sha256": PLAN["candidate_sha256"],
        "predictions_sha256": predictions.hexdigest(),
        "numpy": np.__version__,
        "python": platform.python_version(),
        "scores": scores,
        "paired_95": {k: compare(data) for k, data in pools.items()},
        "costs": costs,
        "numeric_input_bytes": (512 + 40 * 24) * 8 * 8,
    }


if __name__ == "__main__":
    print(json.dumps(run(), indent=2, allow_nan=False))
