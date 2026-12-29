"""Independent synthetic stress study. Run python -m scripts.genesis3_sparse_grade SHA256."""

import argparse
import hashlib
import json
import platform
import time
from pathlib import Path

import numpy as np

from scripts import genesis3_multi_grade as old

PROTOCOL = old.DOCS / "sparse_protocol.json"
PROTOCOL_PIN = "1a78eec3299dcef8af1086b73757a2edcfae78ae115b9393075b2e7ae457bde4"
PLAN = json.loads(PROTOCOL.read_text(encoding="utf-8"))
METHODS = ("candidate", "original", "likelihood", "conditional", "marginal")
EDGES = ((0, 1), (0, 2), (1, 3), (2, 3), (2, 4), (3, 5), (4, 5), (4, 6), (5, 7), (6, 7))


def cases(family, rng):
    weights = rng.choice([-1, 1], len(EDGES)) * rng.uniform(0.35, 0.95, len(EDGES))
    shape = (512 + 40 * 24, 8)
    if family == "heavy_tail":
        noise = rng.standard_t(5, shape) * np.sqrt(3 / 5)
    else:
        noise = rng.normal(size=shape)
    if family == "serial":
        for block in (noise[:512], *noise[512:].reshape(40, 24, 8)):
            for t in range(1, len(block)):
                block[t] = 0.7 * block[t - 1] + np.sqrt(0.51) * block[t]
    elif family == "hidden_driver":
        noise[:, :2] += rng.normal(scale=1.3, size=(len(noise), 1))
    elif family == "orientation":
        weights[0] = 1
        noise[:, 1] *= 0.08

    ids = rng.permutation(8).tolist()
    options = [EDGES]
    if family == "orientation":
        options.append(((1, 0), *EDGES[1:]))
        rng.shuffle(options)
    graphs = tuple(
        tuple((ids[edges[k][0]], ids[edges[k][1]]) for k in rng.permutation(len(edges)))
        for edges in options
    )

    def propagate(errors, gains):
        values = errors.copy()
        for k, (parent, child) in enumerate(EDGES):
            transmitted = values[:, parent]
            if family == "nonlinear" and k:
                transmitted = 1.5 * np.tanh(transmitted / 1.5)
            values[:, child] += gains[k] * transmitted
        aligned = np.empty_like(values)
        aligned[:, ids] = values
        aligned.setflags(write=False)
        return aligned

    history = propagate(noise[:-24], weights)
    fit, cal = history[:512], history[512:].reshape(39, 24, 8)
    bias = rng.choice([-1.4, -0.8, 0.8, 1.4])
    for arm in PLAN["arms"]:
        changed = set()
        errors, gains = noise[-24:].copy(), weights.copy()
        if arm in ("bias", "cancellation"):
            errors[:, 0] += bias
            changed.add(0)
            if arm == "cancellation":
                errors[:, 1] -= weights[0] * bias
                changed.add(1)
        elif arm in ("gain", "two_gains"):
            for child in rng.choice(np.arange(1, 8), 1 if arm == "gain" else 2, replace=False):
                k = rng.choice([k for k, (_, j) in enumerate(EDGES) if j == child])
                gains[k] += rng.choice([-1.0, -0.5, 0.5, 1.0])
                changed.add(child)
        elif arm == "late_burst":
            i, j = rng.choice(8, 2, replace=False)
            errors[12:, i] += rng.choice([-2.0, -1.2, 1.2, 2.0])
            errors[12:, j] *= rng.choice([2, 3])
            changed.update((i, j))
        elif arm != "null":
            raise ValueError("unknown intervention")
        yield arm, (fit, cal, propagate(errors, gains), graphs, {ids[j] for j in changed})


def intervals(rows, pools):
    """Resample the same graph indices for every arm, method, pool and metric."""
    _, families, reps, _, _ = rows.shape
    rng = np.random.default_rng(PLAN["bootstrap_seed"])
    weights = rng.multinomial(reps, np.full(reps, 1 / reps), size=(4000, families))
    weights = weights.reshape(4000, -1).astype(float)

    def bounds(draws):
        return np.quantile(draws, [0.025, 0.975]).tolist()

    n = families * reps
    null_errors = rows[:, :, :, PLAN["arms"].index("null"), 4].reshape(len(METHODS), n)
    rates = null_errors @ weights.T / n
    null = {name: {"absolute": bounds(rate)} for name, rate in zip(METHODS, rates, strict=True)}
    for i, name in enumerate(METHODS[1:], 1):
        null[name]["candidate_minus_control"] = bounds(rates[0] - rates[i])

    paired = {}
    for key, block in pools.items():
        sums = block[..., :4].sum(axis=3).reshape(len(METHODS), n, 4)
        exact, tp, fp, fn = (weights @ sums).transpose(2, 0, 1)
        f1 = 2 * tp / (2 * tp + fp + fn)
        paired[key] = {
            name: {
                "exact": bounds((exact[0] - exact[i]) / (n * block.shape[3])),
                "micro_f1": bounds(f1[0] - f1[i]),
            }
            for i, name in enumerate(METHODS[1:], 1)
        }
    return paired, null


def evaluate(candidate, *, seed, reps):
    families, arms = PLAN["families"], PLAN["arms"]
    methods = {"candidate": candidate, "original": old.genesis3_mechanism.localize}
    rows = np.zeros((len(METHODS), len(families), reps, len(arms), 8), dtype=int)
    wall = {name: [] for name in METHODS}
    cpu = dict.fromkeys(METHODS, 0.0)
    predictions = hashlib.sha256()
    trial = 0
    for f, family in enumerate(families):
        for r in range(reps):
            rng = np.random.default_rng([seed, f, r])
            for a, (arm, case) in enumerate(cases(family, rng)):
                *inputs, truth = case
                if arm != arms[a] or (len(truth) == 2) != (arm in PLAN["two_faults"]):
                    raise ValueError("intervention mismatch")
                for offset in range(len(METHODS)):
                    i = (trial + offset) % len(METHODS)
                    name = METHODS[i]
                    start, process = time.perf_counter(), time.process_time()
                    if name in methods:
                        result = methods[name](*inputs)
                        selected, ambiguous = set(result.selected), set(result.ambiguous)
                    else:
                        selected, ambiguous = old.baseline(*inputs, name)
                    cpu[name] += time.process_time() - process
                    wall[name].append(time.perf_counter() - start)
                    rows[i, f, r, a] = old.counts(truth, selected, ambiguous)
                    predictions.update(json.dumps([trial, name, sorted(selected), sorted(ambiguous)]).encode())
                trial += 1
    if trial != len(families) * reps * len(arms):
        raise ValueError("missing decisions")
    pools = {"all": rows, "two": rows[:, :, :, [arms.index(arm) for arm in PLAN["two_faults"]]]}
    paired, null = intervals(rows, pools)

    def summarize(block):
        return {name: old.summarize(data) for name, data in zip(METHODS, block, strict=True)}

    groups = {
        **pools,
        **{family: rows[:, f] for f, family in enumerate(families)},
        **{arm: rows[:, :, :, a] for a, arm in enumerate(arms)},
    }
    scores = {key: summarize(block) for key, block in groups.items()}
    return {
        "seed": seed,
        "replicates_per_family": reps,
        "predictions_sha256": predictions.hexdigest(),
        "numeric_input_bytes": (512 + 40 * 24) * 8 * 8,
        "costs": {
            name: {
                "calls": len(times), "cpu_seconds": cpu[name], "wall_seconds": sum(times),
                "wall_ms_p50_p95": np.quantile(np.array(times) * 1000, [0.5, 0.95]).tolist(),
            }
            for name, times in wall.items()
        },
        "consistent_superiority": all(
            bounds[0] > 0 for group in paired.values() for metrics in group.values() for bounds in metrics.values()
        ),
        "observed_null_at_most_5pct": scores["null"]["candidate"]["family_error"] <= 0.05,
        "paired_95": paired,
        "null_95": null,
        "scores": scores,
        "cells": {
            family: {arm: summarize(rows[:, f, :, a]) for a, arm in enumerate(arms)}
            for f, family in enumerate(families)
        },
    }


def run(candidate_sha256):
    if old.digest(PROTOCOL) != PROTOCOL_PIN or json.loads(PROTOCOL.read_text(encoding="utf-8")) != PLAN:
        raise ValueError("protocol mismatch")
    controls = {
        "grader": old.digest(old.__file__),
        "method": old.digest(old.genesis3_mechanism.__file__),
        "protocol": old.digest(old.PROTOCOL),
    }
    if controls != PLAN["controls_sha256"]:
        raise ValueError("control mismatch")
    if old.digest(Path(__file__).with_name("genesis3_sparse.py")) != candidate_sha256:
        raise ValueError("candidate mismatch")
    from scripts import genesis3_sparse

    return {
        "protocol_sha256": PROTOCOL_PIN,
        "grader_sha256": old.digest(__file__),
        "candidate_sha256": candidate_sha256,
        "controls_sha256": controls,
        "python": platform.python_version(),
        "numpy": np.__version__,
        **evaluate(genesis3_sparse.localize, seed=PLAN["seed"], reps=PLAN["replicates"]),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate_sha256")
    print(json.dumps(run(parser.parse_args().candidate_sha256), indent=2, allow_nan=False))
