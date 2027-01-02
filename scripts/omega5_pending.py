"""Counterexamples for handling context as an extra diagnostic signal, in memory only."""

import argparse
import json
import random
import sys
from contextlib import contextmanager

from backend import telemetry
from backend.evaluation.failure_origin import collect_requests, rank_changed_origins
from scripts.omega4_score import credit, digest
from scripts.omega5_score import LAB, baselines, sources
from scripts.omega5_workload import _rows, capture

GROUPS = ("unwinding", "handler", "propagated", "recovered", "stable")
REPEATS = 48


@contextmanager
def _scope(name, pair, *, outer=False):
    # Capture only a bit at entry. No exception or traceback is recorded.
    pending = sys.exception() is not None
    with telemetry.trace_operation(name) as span:
        span.set_attribute("local.pending", pending)
        try:
            yield
        except Exception as exc:
            if pair is not None:
                if not outer:
                    pair.append(exc)
                elif len(pair) == 1:
                    span.set_attribute("local.same", exc is pair[0])
                    span.set_attribute("local.cause", exc.__cause__ is pair[0])
            raise
        finally:
            if outer and pair is not None:
                pair.clear()


def _trial(collector, group, seed, continuity):
    rng = random.Random(seed)
    parent, child = rng.sample(sorted(telemetry.OPERATIONS), 2)
    variants = {"status": [], "filtered": []}
    if continuity:
        variants.update(same=[], linked=[])
    for changed in (False, True):
        escaped = 0
        for _ in range(80):
            broken = changed and group != "stable" and rng.random() < 0.5
            pair = [] if continuity else None
            try:
                with _scope(parent, pair, outer=True):
                    if group == "handler":
                        try:
                            int("?")
                        except ValueError:
                            with _scope(child, pair):
                                int("?" if broken else "7")
                    elif group == "unwinding":
                        try:
                            int("?" if broken else "7")
                        finally:
                            try:
                                with _scope(child, pair):
                                    int("?" if broken else "7")
                            except ValueError:
                                pass
                    else:
                        try:
                            with _scope(child, pair):
                                int("?" if broken else "7")
                        except ValueError as error:
                            if group == "wrapped":
                                raise ArithmeticError from error
                            if group == "opaque":
                                raise ArithmeticError from None
                            if group != "recovered":
                                raise
                        if broken:
                            raise ArithmeticError
            except (ValueError, ArithmeticError):
                escaped += 1
                if not broken:
                    raise
        if bool(escaped) != (changed and group != "stable"):
            raise ValueError("unexpected failure frequency")
        # _rows numbers spans in export order before shuffling them.
        spans = collector.get_finished_spans()
        pending = {str(i) for i, s in enumerate(spans) if s.attributes["local.pending"]}
        rows = _rows(collector, rng, "post" if changed else "pre", False)
        variants["status"].append(rows)
        variants["filtered"].append(
            [(*r[:-1], "UNSET") if r[1] in pending else r for r in rows]
        )
        if continuity:
            # For paired synchronous scopes, retain only child errors
            # observed to escape the parent or explicitly cause its error.
            for method in ("same", "linked"):
                keep = {
                    str(i)
                    for i, s in enumerate(spans)
                    if s.attributes.get("local.same")
                    or (method == "linked" and s.attributes.get("local.cause"))
                }
                variants[method].append(
                    [
                        (*r[:-1], "UNSET")
                        if r[2] is not None and r[2] not in keep
                        else r
                        for r in rows
                    ]
                )
    target = parent if group in ("unwinding", "recovered") else child
    return variants, None if group == "stable" else target


def main(continuity=False):
    groups, inputs, predictions = {}, [], []
    population = (*GROUPS, "wrapped", "opaque") if continuity else GROUPS
    seed = 92347811 if continuity else 76915320
    with capture() as collector:
        for index, group in enumerate(population):
            counts = {"windows": REPEATS}
            for i in range(REPEATS):
                variants, truth = _trial(
                    collector, group, seed + REPEATS * index + i, continuity
                )
                inputs.append(digest(list(variants.values())))
                ranks = {}
                for name, windows in variants.items():
                    old, new = map(collect_requests, windows)
                    if len(old) != 80 or len(new) != 80:
                        raise ValueError("incomplete pair")
                    ranks[name] = rank_changed_origins(
                        old, new, separate_background=True
                    )
                    ranks[name + "_leaf"] = baselines(old, new)["leaf_change"]
                predictions.append(digest(ranks))
                for name, rank in ranks.items():
                    counts[name] = counts.get(name, 0) + credit(rank, truth)
                    key = name + "_referrals"
                    counts[key] = counts.get(key, 0) + int(bool(rank))
            groups[group] = counts
    result = {
        "sources": sources(__file__),
        "inputs": digest(inputs),
        "predictions": digest(predictions),
        "groups": groups,
    }
    LAB.mkdir(parents=True, exist_ok=True)
    filename = "continuity.json" if continuity else "pending.json"
    (LAB / filename).write_text(json.dumps(result, indent=2) + "\n")
    print(groups)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--continuity", action="store_true")
    main(parser.parse_args().continuity)
