"""Paired red team of the observed-parent assumption. Synthetic controls only."""

import hashlib
import json
import time
from collections import Counter, defaultdict

import numpy as np

from backend.investigator.topology_inference import infer_topology_hypotheses
from scripts.genesis18_innovation import DOC, fresh, innovations


def without_path(full, edges, child):
    """Zero one simulated coefficient, holding all structural innovations fixed."""
    delta = np.zeros_like(full)
    for u, v, lag, w in edges:
        if u == 0 and v == child:
            delta[lag:, v] -= w * full[:-lag, u]
        else:
            delta[lag:, v] += w * delta[:-lag, u]
    return full + delta


def visible(x, signal=None):
    # No hidden labels, parent indices, lag assignments or truth enter fitting.
    if signal is None:
        return innovations(x)
    with_signal = np.column_stack([x, signal])
    return {
        (i, j, k)
        for i, j, k in innovations(with_signal)
        if i < x.shape[1] and j < x.shape[1]
    }


def lagged_paths(edges, source):
    # Positive lags on the known simulator DAG. Only the grader uses this mapping.
    delays = defaultdict(set)
    delays[source].add(0)
    for u, v, lag, _ in edges:
        delays[v].update(a + lag for a in delays[u])
    return delays


def classify(extra, keep, edges):
    hidden = lagged_paths(edges, 0)
    counts = Counter()
    for u, v, k in extra:
        a, b = int(keep[u]), int(keep[v])
        aligned = any(lag + k in hidden[b] for lag in hidden[a])
        if {a, b} == {2, 3}:
            reason = "sibling_aligned" if aligned else "sibling_other_lag"
        elif any(i == a and j == b for i, j, _, _ in edges):
            reason = "extra_lag_on_real_pair"
        elif aligned:
            reason = "other_aligned_descendant"
        elif k in lagged_paths(edges, a)[b]:
            reason = "chain_shortcut"
        elif a in lagged_paths(edges, b) and lagged_paths(edges, b)[a]:
            reason = "reverse_path"
        else:
            reason = "other"
        counts[reason] += 1
    return counts


def paired(rows, keys):
    a = np.asarray(rows)
    sample = np.random.default_rng(4512).integers(len(a), size=(4000, len(a)))
    delta = a[:, :, 0] - a[:, :1, 0]
    limits = np.quantile(delta[sample].mean(axis=1), [0.025, 0.975], axis=0)
    return {
        k: {"counts": v.tolist(), "exact_delta_ci95": ci.round(6).tolist()}
        for k, v, ci in zip(keys, a.sum(axis=0), limits.T, strict=True)
    }


def score(found, truth, pairs):
    return [
        int(found == truth),
        len(found - truth),
        len(truth - found),
        sum((u, v) in pairs for u, v, _ in found - truth),
        sum((u, v) in pairs for u, v, _ in truth - found),
    ]


def replay(seed):
    expected = json.loads((DOC / "innovation.json").read_text())
    fingerprint = hashlib.sha256()
    errors = Counter()
    modes = defaultdict(Counter)
    systems = []
    scores = []
    lag_groups = defaultdict(Counter)
    rng = np.random.default_rng(8919)
    for family, x, truth, fixture in fresh(seed, audit=True):
        fingerprint.update(x.tobytes())
        if family != "hidden":
            continue
        full, keep, edges = fixture
        a, b = [int(np.flatnonzero(keep == v)[0]) for v in (2, 3)]
        pair = {(a, b), (b, a)}
        lags = {v: lag for u, v, lag, _ in edges if u == 0}
        gap = lags[3] - lags[2]
        found = visible(x)
        fake = classify(found - truth, keep, edges)
        errors.update(fake)
        outcomes = {
            "hidden": found,
            "irrelevant": visible(x, rng.permutation(full[:, 0])),
            "revealed": visible(x, full[:, 0]),
            "cut_first": visible(without_path(full, edges, 2)[:, keep]),
            "cut_second": visible(without_path(full, edges, 3)[:, keep]),
        }
        group = lag_groups[abs(gap)]
        group.update(
            n=1,
            exact=int(found == truth),
            sibling=int(any((u, v) in pair for u, v, _ in found)),
            aligned=int(fake["sibling_aligned"] > 0),
            reveal_exact=int(outcomes["revealed"] == truth),
        )
        for experimental in (False, True):
            hyp = infer_topology_hypotheses(
                x, None, [], experimental_structure=experimental
            )
            hits = pair & set(hyp.selected_edges)
            latent = any({a, b} <= set(g["nodes"]) for g in hyp.latent_factor_groups)
            linked = bool(pair & {(u, v) for u, v, _ in hyp.normal_confounded_pairs})
            forced = bool(hits) and bool(hyp.competing_graphs) and all(
                pair & set(graph) for graph in hyp.competing_graphs
            )
            mode = modes["experimental" if experimental else "default_discovery"]
            mode.update(
                n=1,
                selected=int(bool(hits)),
                lagged=int(bool(pair & set(hyp.lagged_edges))),
                common_group=int(latent),
                pair_flag=int(linked),
                selected_unflagged=int(bool(hits) and not (latent or linked)),
                all_alternatives_keep_pair=int(forced),
            )
        scores.append([score(pred, truth, pair) for pred in outcomes.values()])
        systems.append(
            {
                "case": len(systems),
                "delay_difference": gap,
                "extras": dict(fake),
                "misses": len(truth - found),
                "exact_by_arm": [int(s[0]) for s in scores[-1]],
            }
        )
    if fingerprint.hexdigest() != expected["inputs_sha256"] or len(scores) != 64:
        raise ValueError("input identity changed")
    matrix = paired(scores, list(outcomes))
    if (
        matrix["hidden"]["counts"][:3]
        != expected["panels"]["hidden"]["scores"]["innovation"][:3]
    ):
        raise ValueError("historical counts changed")
    return {
        "all_input_sha256": fingerprint.hexdigest(),
        "arms": matrix,
        "arm_order": list(outcomes),
        "topology_probe": modes,
        "by_gap": lag_groups,
        "errors": errors,
        "systems": systems,
    }


def challenge(seed):
    rng = np.random.default_rng(int(seed, 16))
    panels = defaultdict(list)
    digest = hashlib.sha256()
    predictions = hashlib.sha256()
    cpu = Counter()
    for i in range(96):
        n = int(rng.integers(420, 721))
        dim = int(rng.integers(7, 11))
        data = rng.standard_t(9, (n, dim))
        rho = rng.uniform(-0.68, 0.68, dim)
        for t in range(1, n):
            data[t] += rho * data[t - 1]
        children = (2, 3) if i % 2 == 0 else (2, 3, 4)
        deps = [(0, j) for j in children] + [(1, 3), (2, 5), (3, 5), (4, 6)]
        direct = (i // 2) % 2 == 1
        if direct:
            deps.append((2, 3))
        mapping = rng.permutation(np.arange(1, dim))
        pos = {int(node): j for j, node in enumerate(mapping)}
        truth = set()
        for u, v in sorted(deps, key=lambda p: p[1]):
            lag = int(rng.integers(1, 7))
            data[lag:, v] += (
                rng.uniform(0.55, 1.0) * rng.choice([-1, 1]) * data[:-lag, u]
            )
            if u != 0:
                truth.add((pos[u], pos[v], lag))
        x = data[:, mapping]
        driver = data[:, 0]
        noise = rng.normal(size=n) * np.std(driver)
        signals = {
            "hidden": None,
            "irrelevant": rng.permutation(driver),
            "noise_100": driver + noise,
            "noise_50": driver + 0.5 * noise,
            "noise_20": driver + 0.2 * noise,
            "revealed": driver,
        }
        pairs = {(pos[u], pos[v]) for u in children for v in children if u != v}
        row = []
        digest.update(x.tobytes())
        for tag, z in signals.items():
            if z is not None:
                digest.update(z.tobytes())
            start = time.process_time()
            found = visible(x, z)
            cpu[tag] += time.process_time() - start
            predictions.update(str(sorted(found)).encode())
            row.append(score(found, truth, pairs))
        for name in (
            "all",
            "direct" if direct else "no_direct",
            f"children_{len(children)}",
        ):
            panels[name].append(row)
    return {
        "inputs": digest.hexdigest(),
        "predictions": predictions.hexdigest(),
        "cpu_s": cpu,
        "panels": {
            k: {"n": len(v), "results": paired(v, list(signals))}
            for k, v in panels.items()
        },
    }


if __name__ == "__main__":
    inputs = json.loads((DOC / "innovation_protocol.json").read_text())
    config = json.loads((DOC / "hidden_protocol.json").read_text())
    result = {
        "columns": [
            "exact",
            "extras",
            "missed",
            "false_sibling_tuples",
            "missed_true_sibling_tuples",
        ],
        "historical": replay(inputs["seed"]),
        "new": challenge(config["seed"]),
    }
    (DOC / "hidden.json").write_text(
        json.dumps(result, sort_keys=True, indent=2) + "\n"
    )
