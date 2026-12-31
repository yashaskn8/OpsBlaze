"""Coordinator-only challenge. Paired worlds share observations until restoration."""

from __future__ import annotations

import hashlib
import json
import time
from collections import defaultdict
from pathlib import Path

import numpy as np

from backend.investigator.scm_solver import (
    fit_scm_models,
    localize_scm,
    score_scm_block,
)

OUT = Path(".venv/g13")
DOC = Path("docs/engineering/genesis_xiii")


def seed(key):
    p = OUT / "sealed.local"
    value = json.loads((p if p.exists() else DOC / "seeds.json").read_text())[key]
    if (
        hashlib.sha256(value.encode()).hexdigest()
        != json.loads((DOC / "design.json").read_text())["seeds"][key]
    ):
        raise ValueError("trial commitment mismatch")
    return int(value, 16)


def interval(delta):
    rng = np.random.default_rng(139)
    return np.quantile(
        rng.choice(delta, size=(2000, len(delta))).mean(1), [0.025, 0.975]
    ).tolist()


def generate(rng, family):
    # Random layered graph, including diamonds, skip edges and disconnected nodes.
    d = int(rng.integers(6, 10))
    parents = [
        rng.choice(j, size=min(j, int(rng.integers(0, 4))), replace=False)
        for j in range(d)
    ]
    edges = [(int(i), j) for j, ps in enumerate(parents) for i in ps]
    coeff = rng.uniform(0.3, 0.8, (d, d)) * rng.choice([-1, 1], size=(d, d))
    w = int(rng.choice([16, 28, 40]))
    serial = family == "serial_t"

    def draw(n, shift=0, latent=0):
        x = rng.standard_t(3.5, (n, d)) * 0.66 if serial else rng.normal(size=(n, d))
        if serial:
            for t in range(1, n):
                x[t] += 0.62 * x[t - 1]
        x += shift
        if latent:
            x += rng.normal(size=(n, 1)) * np.asarray(shift) * 0.28
        for j, ps in enumerate(parents):
            for i in ps:
                z = x[:, i]
                if family == "softsign":
                    z = 2 * z / (1 + np.abs(z))
                elif family == "asymmetric":
                    z = np.maximum(z, 0.24 * z)
                elif serial:
                    z = np.r_[0, z[:-1]]
                x[:, j] += coeff[i, j] * z
        return x

    fit = draw(300)
    cal = np.stack([draw(w) for _ in range(39)])
    if family == "missing_edges":
        edges = edges[::2]
    pair = rng.choice(d, 3, replace=False)
    mag = (
        (6, 9)
        if family == "extreme"
        else ((1.25, 2) if family == "weak" else (2.5, 3.5))
    )
    v = np.zeros(d)
    v[pair] = rng.uniform(*mag, 3) * rng.choice([-1, 1], size=3)
    for size in (0, 1, 2, 3):
        effect = v.copy()
        effect[pair[size:]] = 0
        obs = draw(w, effect)
        for name in (
            ("independent", "shared_constant", "shared_noisy")
            if size == 2
            else (("null", "single", "pair", "triple")[size],)
        ):
            noisy = name == "shared_noisy"
            shared = name.startswith("shared")
            observed = draw(w, effect, noisy) if noisy else obs
            # Every possible intervention is simulated before any prediction.
            library = {}
            if size:
                for j in range(d):
                    left = effect.copy()
                    if not shared:
                        left[j] = 0
                    library[j] = draw(w, left, noisy)
            else:
                library = {j: draw(w) for j in range(d)}
            yield (
                fit,
                cal,
                edges,
                observed,
                library,
                name,
                sorted(map(int, pair[:size])),
            )


def trials():
    for panel, families in (
        ("mechanism", ("mixed_dag", "softsign", "asymmetric", "serial_t")),
        ("stress", ("weak", "extreme", "missing_edges")),
    ):
        rng = np.random.default_rng(seed(panel))
        for family in families:
            for system in range(24):
                for inputs in generate(rng, family):
                    yield family, system, inputs


def commit():
    inputs, labels = hashlib.sha256(), hashlib.sha256()
    for family, system, (fit, cal, edges, x, library, name, nodes) in trials():
        for arr in (fit, cal, x, *library.values()):
            inputs.update(arr.tobytes())
        inputs.update(json.dumps(edges).encode())
        labels.update(json.dumps((family, system, name, nodes)).encode())
    return {"inputs": inputs.hexdigest(), "labels": labels.hexdigest()}


def score():
    if json.loads((DOC / "causal_freeze.json").read_text()) != commit():
        raise ValueError("corpus changed")
    methods = ("xii", "partial", "restored", "median_restored")
    times = dict.fromkeys(methods, 0.0)
    stats = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    delta = defaultdict(list)
    predictions = hashlib.sha256()
    for family, system, (fit, cal, edges, x, library, name, nodes) in trials():
        if name == "null":
            scm = fit_scm_models(fit, edges)
            cached = np.stack(
                [score_scm_block(scm, a, mode="bma_student_t")[0] for a in cal]
            )
            gain = 0
        params = {
            "fitted": scm,
            "mode": "bma_student_t",
            "alpha": 0.025,
            "suppress_confounded_roots": True,
        }
        start = time.process_time()
        old = localize_scm(fit, cal, x, edges, cal_scores_cached=cached, **params)
        times["xii"] += time.process_time() - start
        start = time.process_time()
        new = localize_scm(fit, cal, x, edges, partial_identification=True, **params)
        inference = time.process_time() - start
        times["partial"] += inference
        start = time.process_time()
        request = (
            {j: library[j] for j in new.localized_nodes}
            if len(new.localized_nodes) > 1
            else {}
        )
        follow = (
            localize_scm(
                fit,
                cal,
                x,
                edges,
                partial_identification=True,
                isolation_windows=request,
                **params,
            )
            if request
            else new
        )
        times["restored"] += time.process_time() - start + inference
        start = time.process_time()
        # Same requested observations and shift detector. Test for local reversal
        # alone as a competing rule without a joint invariance requirement.
        med = np.median(fit, axis=0)
        simple = bool(request) and all(
            abs(np.median(block[:, j]) - med[j])
            < 0.5 * abs(np.median(x[:, j]) - med[j])
            for j, block in request.items()
        )
        times["median_restored"] += time.process_time() - start + inference
        shared = name.startswith("shared")
        effects = set(nodes)
        gain += int(set(new.localized_nodes) == effects) - int(
            set(old.anomaly_nodes) == effects
        )
        if name == "triple":
            delta[family].append(gain / 6)
        for key, est, chosen, abst, cert in (
            (
                "xii",
                old.anomaly_nodes,
                old.selected,
                old.identifiability_status != "IDENTIFIABLE",
                len(old.selected) > 1,
            ),
            (
                "partial",
                new.localized_nodes,
                new.selected,
                new.identifiability_status != "IDENTIFIABLE",
                new.independent_certified,
            ),
            (
                "restored",
                follow.localized_nodes,
                follow.selected,
                follow.identifiability_status != "IDENTIFIABLE",
                follow.independent_certified,
            ),
            (
                "median_restored",
                new.localized_nodes,
                new.localized_nodes if simple or not request else (),
                bool(request) and not simple,
                simple,
            ),
        ):
            predictions.update(
                repr((key, tuple(est), tuple(chosen), bool(abst), bool(cert))).encode()
            )
            for group in ("all", family, name):
                r = stats[group][key]
                r["n"] += 1
                r["localized_exact"] += int(set(est) == effects)
                r["tp"] += len(set(est) & effects)
                r["fp"] += len(set(est) - effects)
                r["fn"] += len(effects - set(est))
                r["abstain"] += int(abst)
                r["claims"] += int(cert)
                r["false_claim"] += int(cert and (shared or set(chosen) != effects))
                r["blocks"] += len(request) if key.endswith("restored") else 0
                if shared:
                    r["shared"] += 1
                    r["shared_false_independent"] += int(cert)
                    r["shared_any_root"] += int(bool(chosen))
                    r["shared_withheld"] += int(abst and not chosen)
                else:
                    r["identifiable"] += 1
                    r["covered"] += int(not abst)
                    r["correct"] += int(not abst and set(chosen) == effects)
                    r["independent_multi"] += int(len(nodes) > 1)
                    r["multi_certified_exact"] += int(
                        cert and set(chosen) == effects and len(nodes) > 1
                    )
        if system == 23 and name == "triple":
            print(family, "done", flush=True)
    for by_method in stats.values():
        for r in by_method.values():
            tp, fp, fn = r["tp"], r["fp"], r["fn"]
            for k, num, den in (
                ("precision", tp, tp + fp),
                ("recall", tp, tp + fn),
                ("f1", 2 * tp, 2 * tp + fp + fn),
                ("coverage", r["covered"], r["identifiable"]),
                ("selective", r["correct"], r["covered"]),
                ("unconditional", r["correct"], r["identifiable"]),
            ):
                r[k] = num / den if den else None
    delta["all"] = [gain for group in delta.values() for gain in group]
    return {
        "stats": stats,
        "query_cpu": times,
        "predictions": predictions.hexdigest(),
        "paired_localization_delta_ci": {k: interval(v) for k, v in delta.items()},
    }


if __name__ == "__main__":
    (OUT / "causal.json").write_text(json.dumps(score(), indent=2) + "\n")
