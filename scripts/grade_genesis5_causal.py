"""Independent same-panel judging. Candidate receives only pre-treatment matrices and permitted graphs."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
from threadpoolctl import threadpool_limits

from scripts import grade_iv_causal as iv
from scripts.grade_iv import Timer, encoded
from scripts.grade_genesis5_custody import V, sha

METHODS = (
    "v",
    "iv_support_repair",
    "iv_published",
    "iv_first",
    "sparse",
    "likelihood",
    "default",
    "v4",
    "robust_max",
    "earliest",
    "dependency",
)


def load(path, pin, name):
    if sha(path.read_bytes()) != pin:
        raise ValueError("implementation mismatch")
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ValueError("no local module")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def panel(args):
    plan = json.loads((V / "w6_custody_freeze.json").read_bytes())["causal"]
    seedstr = args.seed_file.read_text()
    if sha(seedstr.encode()) != plan["seed_commitment"]:
        raise ValueError("seed mismatch")
    seed = int(seedstr)
    cand = load(args.model, args.model_pin, "genesisv_causal_frozen")
    fix = load(
        args.fix,
        "1fdf886b7a450dbdea8a5ac9702de09fa1d399d1bbc8597526794f94077fa515",
        "genesisv_iv_fix",
    )
    fit_graph = (
        load(args.graph, args.graph_pin, "genesisv_graph_frozen").graph_hypotheses
        if args.graph is not None
        else lambda x: ((),)
    )
    methods = METHODS
    design = iv.design
    arms, families = design.PLAN["arms"], design.PLAN["families"]
    reps = plan["replicates_per_family"]
    rows = np.zeros((len(methods), len(families), reps, len(arms), 18), dtype=int)
    timers = {k: Timer() for k in methods}
    preds = {k: hashlib.sha256() for k in methods}
    examples = hashlib.sha256()

    def control(method, fit, cal, block, permitted):
        if method == "v":
            return cand.localize(fit, cal, block, permitted)
        if method == "iv_support_repair":
            return fix.localize(fit, cal, block, permitted)
        return iv.control(
            {"iv_published": "candidate", "iv_first": "first_pass"}.get(method, method),
            fit,
            cal,
            block,
            permitted,
        )

    for f, family in enumerate(families):
        for r in range(reps):
            cases = dict(design.cases(family, np.random.default_rng([seed, f, r])))
            if list(cases) != arms:
                raise ValueError("intervention roster changed")
            common = cases["null"][0]
            fitonly = fit_graph(common)
            for a, (fit, cal, block, oracle, truth) in enumerate(cases.values()):
                if not np.array_equal(fit, common):
                    raise ValueError("different normal histories within family")
                permitted = oracle if args.privileged else fitonly
                for v in (fit, cal, block):
                    v.flags.writeable = False
                    examples.update(v.astype("<f8").tobytes())
                examples.update(encoded([oracle, sorted(truth), permitted]))
                nodes, edges = iv.propagation(cases["null"][2], block, oracle, truth)
                for off in range(len(methods)):
                    i = (r * len(arms) + a + off) % len(methods)
                    key = methods[i]
                    out = timers[key].run(control, key, fit, cal, block, permitted)
                    preds[key].update(encoded(vars(out)))
                    selected = set(out.selected)
                    counts = design.old.counts(truth, selected, set(out.ambiguous))
                    # Every single-root case in Top-1 denominator; empty ranking misses.
                    eligible = len(truth) == 1
                    hit = bool(eligible and out.ranking and out.ranking[0] in truth)
                    rows[i, f, r, a] = (
                        *counts,
                        eligible,
                        hit,
                        *iv.overlap(nodes, set(out.propagation_nodes)),
                        *iv.overlap(edges, set(out.propagation_edges)),
                        out.complete,
                        out.complete and selected == truth,
                    )
    rs = {}
    two = np.take(rows, [arms.index(k) for k in design.PLAN["two_faults"]], axis=3)
    for i, k in enumerate(methods):
        rs[k] = dict(
            two=iv.metrics(two[i]),
            single=iv.metrics(rows[i, :, :, 1:3]),
            null=iv.metrics(rows[i, :, :, 0]),
            two_by_condition={
                family: iv.metrics(two[i, f]) for f, family in enumerate(families)
            },
            cost=timers[k].report(),
            prediction_sha256=preds[k].hexdigest(),
        )
    # Same fixed 32 whole graphs within each family; each graph carries its three paired arms.
    rng = np.random.default_rng(seed + 1)
    w = rng.multinomial(reps, [1 / reps] * reps, size=(4000, len(families))).reshape(
        4000, -1
    )
    total = two.sum(axis=3).reshape(len(methods), -1, 18)
    agg = np.einsum("br,mrk->bmk", w, total)
    measures = {"exact": agg[:, :, 0] / (len(families) * reps * 3)}
    for label, offset in (("root_f1", 1), ("node_f1", 10), ("edge_f1", 13)):
        tp, fp, fn = agg[:, :, offset : offset + 3].transpose(2, 0, 1)
        measures[label] = np.divide(
            2 * tp,
            2 * tp + fp + fn,
            out=np.zeros_like(tp, dtype=float),
            where=(2 * tp + fp + fn) > 0,
        )
    intervals = {
        k: {
            label: np.quantile(x[:, 0] - x[:, i], [0.025, 0.975]).tolist()
            for label, x in measures.items()
        }
        for i, k in enumerate(methods)
        if i
    }
    report = dict(
        candidate=args.model_pin,
        judge_seed_commitment=plan["seed_commitment"],
        source_commit="345862b71dda4c760470af1fec85cd2e8d328e14",
        data_sha256=examples.hexdigest(),
        graph_projection="generator privileged"
        if args.privileged
        else (args.graph_pin or "empty no oracle"),
        counts=[len(families), reps, len(arms)],
        results=rs,
        paired95=intervals,
        note="Procedure shares OS. Synthetic only. Native/III set-only no-ranking controls cannot earn full-denominator Top-1. Graph family supplied only to explicitly privileged secondary if run, never primary.",
    )
    with args.result.open("xb") as f:
        f.write(encoded(report) + b"\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("model", type=Path)
    p.add_argument("model_pin")
    p.add_argument("fix", type=Path)
    p.add_argument("seed_file", type=Path)
    p.add_argument("result", type=Path)
    p.add_argument("--graph", type=Path)
    p.add_argument("--graph-pin")
    p.add_argument("--privileged", action="store_true")
    with threadpool_limits(limits=1):
        panel(p.parse_args())
