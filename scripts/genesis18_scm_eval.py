"""Frozen, read-only structural comparison against published historical solvers."""

from __future__ import annotations

import argparse
import cProfile
import hashlib
import importlib.util
import json
import os
import pstats
import subprocess
import sys
import time
import tracemalloc
from collections import Counter, defaultdict
from functools import partial
from pathlib import Path
from unittest.mock import patch

import numpy as np

from backend.investigator import scm_solver, topology_inference
from scripts import genesis17_eval_suite as prior

ROOT = Path("docs/engineering/genesis_xviii")
CACHE = Path(".venv/g18/scm")
VERSIONS = {
    "g15": "1c595a8f821e9a01c33c80bcc34dc643588b95e3",
    "g16": "bbee514ab7866b70ac61e859856ac43215545a7a",
    "g17": "5888555fa391dfef2f633d3b2a5f58902e594376",
}
FAMILIES = (
    "missing_50", "missing_75", "empty_graph", "wrong_spurious", "reversed_edges",
    "hidden_intermediate", "mixed_nonlinear", "clean_control",
)
OPTIONS = {
    "mode": "bma_student_t", "alpha": 0.025, "suppress_confounded_roots": True,
    "partial_identification": True,
}


def published(tag):
    """Load the precise committed files, redirecting only their internal module imports."""
    cache = CACHE / tag
    cache.mkdir(parents=True, exist_ok=True)
    names = ["topology_inference", "scm_solver"]
    if tag != "g15":
        names.insert(0, "temporal_latent")
    modules = {}
    for name in names:
        path = f"backend/investigator/{name}.py"
        src = subprocess.check_output(["git", "show", f"{VERSIONS[tag]}:{path}"]).decode("utf-8")
        for dep in modules:
            src = src.replace(f"from backend.investigator.{dep} import", f"from {tag}_{dep} import")
        dest = cache / f"{name}.py"
        dest.write_text(src, encoding="utf-8")
        alias = f"{tag}_{name}"
        spec = importlib.util.spec_from_file_location(alias, dest)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[alias] = mod
        spec.loader.exec_module(mod)
        modules[name] = mod
    return modules["scm_solver"], modules["topology_inference"]


def seeds18():
    seeds = json.loads(Path(".venv/g18/seeds.json").read_text(encoding="utf-8"))
    design = json.loads((ROOT / "design.json").read_text(encoding="utf-8"))
    for key in ("topology_competing", "latent_precision", "collective_preserv", "multilag_preserv"):
        name = key + "_xviii1"
        if hashlib.sha256(seeds[name].encode()).hexdigest() != design["seed_commitments_sha256"][name]:
            raise ValueError("seed mismatch")
    return seeds


def snapshot():
    files = [Path(m.__file__) for m in (scm_solver, topology_inference)]
    files.append(ROOT / "scm_protocol.md")
    return {file.name: hashlib.sha256(file.read_bytes().replace(b"\r\n", b"\n")).hexdigest() for file in files}


def summary(ms):
    return dict(zip(("median_ms", "p95_ms", "p99_ms"), np.quantile(ms, [0.5, 0.95, 0.99]).round(4).tolist(), strict=True))


def grade(results, tag, arm, family, r):
    true, pred = set(arm["nodes"]), set(r.localized_nodes)
    covered = r.identifiability_status == "IDENTIFIABLE"
    for group in (family, "overall"):
        c = results[group][tag]
        c["n"] += 1
        c["exact"] += int(true == pred)
        c["fp"] += len(pred - true)
        c["fn"] += len(true - pred)
        c["tp"] += len(true & pred)
        c["abstentions"] += int(not covered)
        c["shared_n"] += int(arm["shared"])
        c["unsupported_joint"] += int(arm["shared"] and r.independent_certified)
        c["shared_nonempty_selected"] += int(arm["shared"] and bool(r.selected))
        c["correct_conclusions"] += int(covered and not arm["shared"] and set(r.selected) == true)
        info = r.topology_uncertainty or {}
        c["reports_complete"] += int(info.get("invariance_complete", False))
        c["truncated"] += int(info.get("graph_generation_truncated", False))
        c["truncated_nonempty"] += int(info.get("graph_generation_truncated", False) and bool(r.selected))
        c["agreement_proven"] += int(info.get("root_set_invariance_proven", False))
    return int(true == pred)


def topology_run(historical):
    seed = prior._load_seeds()["topology_competing_xvii1"] if historical else seeds18()["topology_competing_xviii1"]
    rng = np.random.default_rng(int(seed, 16))
    versions = ["g17"] if historical else list(VERSIONS)
    solvers = {tag: published(tag) for tag in versions}
    solvers["g18"] = scm_solver, topology_inference
    solvers["declared"] = solvers["g17"]
    counts = defaultdict(lambda: defaultdict(Counter))
    latencies = defaultdict(list)
    setup = Counter()
    cpu = Counter()
    systems = []
    profile = {}
    families = FAMILIES if historical else tuple("stale" if f == "mixed_nonlinear" else f for f in FAMILIES)
    for family in families:
        for idx in range(18 if historical else 12):
            generator = prior._gen_topology_xvii1 if historical else fresh_system
            fit, cal, decl, edges, arms = generator(rng, family)
            system = Counter()
            for tag, (solver, topology) in solvers.items():
                discover = tag != "declared"
                start = time.process_time()
                research = {"experimental_structure": True} if tag == "g18" else {}
                fitted = solver.fit_scm_models(fit, decl, extended_bases=discover, **research)
                setup[tag] += time.process_time() - start
                opts = {
                    **OPTIONS, **research, "discover_topology": discover, "extended_bases": discover,
                    "empirical_restoration_gates": discover, "fitted": fitted,
                }
                if discover:
                    start = time.perf_counter()
                    h = topology.infer_topology_hypotheses(fit, arms[1]["obs"], decl, **research)
                    latencies[tag + "_topology_only"].append(1000 * (time.perf_counter() - start))
                    selected = set(h.selected_edges)
                else:
                    selected = set(decl)
                for group in (family, "overall"):
                    c = counts[group][tag]
                    c["edge_fp"] += len(selected - set(edges))
                    c["edge_tp"] += len(selected & set(edges))
                    c["edge_fn"] += len(set(edges) - selected)
                for arm in arms:
                    start = time.perf_counter()
                    p0 = time.process_time()
                    result = solver.localize_scm(fit, cal, arm["obs"], decl, **opts)
                    cpu[tag] += time.process_time() - p0
                    latencies[tag].append((time.perf_counter() - start) * 1000)
                    system[tag] += grade(counts, tag, arm, family, result)
                if idx == 0 and family == families[0] and tag in ("g17", "g18", "declared"):
                    profile[tag] = measure(solver, fit, cal, arms, decl, opts)
            systems.append(dict(system))
        print(family, {k: c["exact"] for k, c in counts[family].items()}, flush=True)
    for family in counts.values():
        for c in family.values():
            covered = c["n"] - c["abstentions"]
            c["coverage"] = covered / c["n"]
            c["selective_accuracy"] = c["correct_conclusions"] / covered if covered else None
            c["unconditional_accuracy"] = c["correct_conclusions"] / c["n"]
    sample = np.random.default_rng(1018).integers(0, len(systems), (4000, len(systems)))
    intervals = {}
    for tag in solvers:
        diff = np.array([x["g18"] - x.get(tag, 0) for x in systems]) / len(arms)
        intervals[tag] = np.quantile(diff[sample].mean(axis=1), [0.025, 0.975]).tolist()
    return {
        "counts": counts, "cpu_seconds": cpu, "fit_cpu_seconds": setup, "profile": profile,
        "latency": {tag: summary(values) for tag, values in latencies.items()},
        "paired_accuracy_gain_95": intervals, "system_exact_counts": systems,
    }


def measure(solver, fit, cal, arms, decl, opts):
    profiler = cProfile.Profile()
    profiler.enable()
    for arm in arms:
        solver.localize_scm(fit, cal, arm["obs"], decl, **opts)
    profiler.disable()
    tracemalloc.start()
    for arm in arms:
        solver.localize_scm(fit, cal, arm["obs"], decl, **opts)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    keep = {
        "_partial_identification", "_fit_node_ensemble", "_refit_changed_nodes", "_shift_evidence",
        "_fit_student_t_nu", "_huber_irls", "_build_design", "_detect_latent_residuals",
        "infer_topology_hypotheses", "discover_normal_latent_factors", "discover_multilag_edges",
        "cholesky", "solve", "localize_scm",
    }
    return {
        "python_traced_peak_bytes": peak,
        "functions": {
            key[2]: {"calls": stats[1], "cumulative_ms": round(1000 * stats[3], 3)}
            for key, stats in pstats.Stats(profiler).stats.items() if key[2] in keep
        },
    }


def fresh_system(rng, family):
    """A permuted, layered system with mixed static/serial innovations."""
    dim = 8
    edges = [(0, 2), (0, 3), (1, 3), (1, 4), (2, 5), (3, 5), (4, 6), (5, 7)]
    if rng.random() < 0.5:
        edges.append((3, 6))
    if rng.random() < 0.5:
        edges.append((1, 7))
    edges.sort(key=lambda pair: pair[1])
    coef = rng.uniform(0.55, 0.95, len(edges)) * rng.choice([-1, 1], len(edges))
    scale = rng.uniform(0.78, 1.16, dim)
    width = int(rng.choice([26, 34, 42]))
    nonlinear = rng.random(len(edges)) < 0.25
    serial = rng.random() < 0.4
    keep = rng.permutation([j for j in range(dim) if not (family == "hidden_intermediate" and j == 2)])
    indices = {int(x): i for i, x in enumerate(keep)}

    def draw(n, changes=None, stochastic=False):
        values = (rng.standard_t(6, (n, dim)) * np.sqrt(2/3) if serial else rng.normal(size=(n, dim))) * scale
        if serial:
            for t in range(1, n):
                values[t] += 0.35 * values[t - 1]
        if changes is not None:
            values += changes
            if stochastic:
                values += rng.normal(size=(n, 1)) * changes * 0.28
        for (u, v), weight, nl in zip(edges, coef, nonlinear, strict=True):
            source = values[:, u]
            if nl:
                source = source / np.sqrt(1 + 0.42 * source**2)
            values[:, v] += weight * source
        return values[:, keep]

    truth = [(indices[u], indices[v]) for u, v in edges if u in indices and v in indices]
    declared = list(truth)
    if family == "hidden_intermediate":
        truth.append((indices[0], indices[5]))
    if family.startswith("missing"):
        pct = 0.5 if family == "missing_50" else 0.25
        rng.shuffle(declared)
        declared = declared[:round(len(declared) * pct)]
    if family == "empty_graph":
        declared = []
    if family == "reversed_edges":
        declared = [(v, u) for u, v in truth]
    if family in ("wrong_spurious", "stale"):
        extras = [(indices[u], indices[v]) for u in indices for v in indices if u < v and (u, v) not in edges]
        rng.shuffle(extras)
        if family == "stale":
            declared = declared[::2]
        declared += extras[:3]
    fit = draw(360)
    cal = np.stack([draw(width) for _ in range(39)])
    trio = rng.choice(len(keep), 3, replace=False)
    magnitudes = rng.uniform(2.5, 4.0, 3) * rng.choice([-1, 1], 3)
    arms = []
    for k, shared, stochastic in ((0, False, False), (1, False, False), (2, False, False),
                                  (3, False, False), (2, True, False), (2, True, True)):
        shift = np.zeros(dim)
        shift[keep[trio[:k]]] = magnitudes[:k]
        arms.append({"nodes": trio[:k].tolist(), "shared": shared, "obs": draw(width, shift, stochastic)})
    return fit, cal, declared, truth, arms


def controls():
    seeds = seeds18()
    old = prior._load_seeds()
    g17, top17 = published("g17")
    out = {}
    for name, keys, suffix in (("historical", old, "xvii1"), ("replication", seeds, "xviii1")):
        results = {}
        for tag, solver, topology in (("g17", g17, top17), ("g18", scm_solver, topology_inference)):
            opts = {"experimental_structure": True} if tag == "g18" else {}
            with patch.multiple(
                prior, localize_scm=partial(solver.localize_scm, **opts),
                fit_scm_models=partial(solver.fit_scm_models, **opts),
                infer_topology_hypotheses=partial(topology.infer_topology_hypotheses, **opts),
            ):
                results[tag] = {
                    "latent": prior.run_latent_precision_xvii1(keys["latent_precision_" + suffix]),
                    "collective": prior.run_collective_preserv_xvii1(keys["collective_preserv_" + suffix]),
                }
        # The direct temporal discovery function is unchanged since XVII.
        results["unchanged_temporal"] = prior.run_multilag_preserv_xvii1(keys["multilag_preserv_" + suffix])
        out[name] = results

    stream = np.random.default_rng(int(seeds["latent_precision_xviii1"], 16)).spawn(1)[0]
    latent = defaultdict(lambda: defaultdict(Counter))
    for name in ("overlap", "correlated", "nonlinear", "changing", "weak", "cancellation", "triangle"):
        for _ in range(28):
            x = stream.normal(size=(400, 8)) * 0.55
            u, v = stream.normal(size=(2, len(x)))
            first = (0, 1, 2, 3)
            second = (3, 4, 5, 6) if name == "overlap" else (4, 5, 6, 7)
            truth = {first, second}
            declared = []
            if name in ("triangle", "cancellation"):
                declared = [(0, 1), (0, 2), (1, 2)]
                a, b = stream.uniform(0.65, 1.15, 2)
                c = -a * b + stream.uniform(-0.06, 0.06) if name == "cancellation" else 0.85
                x[:, 1] += a * x[:, 0]
                x[:, 2] += b * x[:, 1] + c * x[:, 0]
                truth = set()
            else:
                if name == "correlated":
                    v = 0.6 * u + 0.8 * v
                for group, driver in ((first, u), (second, v)):
                    for i, j in enumerate(group):
                        z = np.tanh(driver * 1.5) if name == "nonlinear" and i % 2 else driver
                        coefficient = 0.48 if name == "weak" else 1.3
                        x[:, j] += coefficient * z
                        if name == "changing" and i % 2:
                            x[len(x)//2:, j] -= 2 * coefficient * z[len(x)//2:]
            for tag, mod in (("g17", top17), ("g18", topology_inference)):
                opts = {"experimental_structure": True} if tag == "g18" else {}
                hyp = mod.infer_topology_hypotheses(x, None, declared, **opts)
                groups = {tuple(sorted(g["nodes"])) for g in hyp.latent_factor_groups}
                c = latent[name][tag]
                c["n"] += 1
                c["exact_groups"] += int(groups == truth)
                c["any_group"] += int(bool(groups))
                c["likely"] += int(any(g["confounder_status"] == "LIKELY_LATENT_FACTOR" for g in hyp.latent_factor_groups))
                c["bidirected_cases"] += int(bool(hyp.bidirected_edges))
                c["nonadjacent_flags"] += int(bool(hyp.normal_confounded_pairs))
    out["latent_new"] = latent
    temporal = defaultdict(Counter)
    stream = np.random.default_rng(int(seeds["multilag_preserv_xviii1"], 16)).spawn(1)[0]
    for family in ("fork_2_5", "merge_1_4", "serial_near_null"):
        for _ in range(28):
            x = stream.standard_t(6, size=(420, 7))
            targets = [(0, 2, 2), (0, 3, 5)] if family == "fork_2_5" else [(0, 2, 1), (1, 2, 4)]
            if family == "serial_near_null":
                targets = []
                x[1:] += 0.22 * x[:-1]
            for u, v, lag in targets:
                x[lag:, v] += 0.68 * x[:-lag, u]
            result = prior.discover_multilag_edges(x, max_lag=6)
            found = {(u, v, lag) for (u, v), lags in result.edge_lags.items() for lag in lags}
            c = temporal[family]
            c["n"] += 1
            c["exact_edges_and_lags"] += int(found == set(targets))
            c["extra_edges_and_lags"] += len(found - set(targets))
            c["missed_edges_and_lags"] += len(set(targets) - found)
    out["temporal_new"] = temporal
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("population", choices=("historical", "fresh", "controls"))
    name = parser.parse_args().population
    if any(os.environ.get(k) != "1" for k in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS")):
        raise ValueError("pin numerical threads to one")
    before = snapshot()
    results = controls() if name == "controls" else topology_run(name == "historical")
    if before != snapshot():
        raise ValueError("candidate changed during evaluation")
    artifact = {
        "sources": before, "classification": "EXPOSED_REGRESSION_ONLY", "baseline_revisions": VERSIONS,
        "population": name, **results,
    }
    (ROOT / f"scm_{name}.json").write_text(json.dumps(artifact, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
