"""Repeatable numerical and graph properties plus three local mutation controls."""

import inspect
import json
import random
from time import perf_counter

import numpy as np

from backend.evaluation.causal_rca_engine import _bounded_distances
from backend.evaluation.direct_forecast_guard import _ridge_path
from backend.timeseries_intelligence import sustained_stream_scores


def exercise(distance, ridge, stream, count: int) -> int:
    rng = random.Random(1729)
    generator = np.random.default_rng(1729)
    for _ in range(count):
        edges = {a: {b for b in range(10) if rng.random() < .19} for a in range(10)}
        start, depth = rng.randrange(10), rng.randrange(1, 5)
        reached = {start: 0}
        for level in range(1, depth + 1):
            for node in tuple(reached):
                for nxt in edges[node]:
                    reached.setdefault(nxt, level)
        reached.pop(start)
        if distance(start, edges, depth) != reached:
            raise AssertionError("distance")
        sample = generator.normal(size=100)
        prefix = rng.randrange(60, 90)
        if not np.array_equal(stream(sample)[:prefix], stream(sample[:prefix])):
            raise AssertionError("stream")
        axis = np.arange(90)
        x = generator.normal(size=(90, 16))
        y = generator.normal(size=90)
        y[::9] = np.nan
        h = rng.randrange(1, 7)
        future = y.copy()
        future[prefix - h:] = 50
        if ridge(x, axis, h, y)[:prefix] != ridge(x, axis, h, future)[:prefix]:
            raise AssertionError("ridge")
    return count * 3


def mutant(function, before, after):
    source = inspect.getsource(function)
    if source.count(before) != 1:
        raise ValueError("source no longer matches mutation site")
    namespace = function.__globals__.copy()
    exec(compile(source.replace(before, after), "<local numerical control>", "exec"), namespace)
    return namespace[function.__name__]


if __name__ == "__main__":
    functions = [_bounded_distances, _ridge_path, sustained_stream_scores]
    changes = [
        ("distance", ">= max_depth", "> max_depth"),
        ("ridge", "origins[observed] + horizon", "origins[observed]"),
        ("stream", 'mode="full"', 'mode="same"'),
    ]
    begin = perf_counter()
    samples = exercise(*functions, 100)
    detected = []
    for i, (name, before, after) in enumerate(changes):
        changed = functions.copy()
        changed[i] = mutant(functions[i], before, after)
        try:
            exercise(*changed, 10)
        except AssertionError as exc:
            if str(exc) != name:
                raise
            detected.append(name)
    if len(detected) != len(changes):
        raise AssertionError("surviving numerical control")
    print(json.dumps({"seed": 1729, "properties": samples, "detected": detected,
                      "seconds": perf_counter() - begin}))
