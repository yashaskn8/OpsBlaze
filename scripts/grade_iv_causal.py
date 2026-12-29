"""New graphs and unmodified Genesis III interventions. No truth in localizers."""

from collections import Counter
from hashlib import sha256

import numpy as np
from threadpoolctl import threadpool_limits

from scripts import genesis3_sparse, genesis3_sparse_grade as design
from scripts.genesis4_causal import Localization, localize
from scripts.genesis4_causal_controls import localize_control
from scripts.grade_iv import Timer, check, encoded, memory, save

METHODS = ("candidate", "first_pass", "sparse", "likelihood", "default", "v4", "robust_max", "earliest", "dependency")
FAMILIES = design.PLAN["families"]


def propagation(normal, actual, graphs, roots):
    # Only for grading. In the generating braid both children of its source
    # have indegree one. Reversing the first edge breaks this invariant.
    def original(graph):
        degree = Counter(c for _, c in graph)
        return all(degree[c] == 1 for p, c in graph if not degree[p])

    (true_graph,) = [g for g in graphs if original(g)]
    moved = set(np.flatnonzero(np.any(~np.isclose(normal, actual), axis=0)))
    nodes = moved - roots
    return nodes, {(p, c) for p, c in true_graph if p in moved and c in nodes}


def control(method, fit, cal, obs, graphs):
    if method == "candidate":
        return localize(fit, cal, obs, graphs)
    if method == "first_pass":
        return localize(fit, cal, obs, graphs, prediction_variance=False)
    if method in ("default", "v4"):
        return localize_control(fit, cal, obs, graphs, version=method)
    if method == "sparse":
        out = genesis3_sparse.localize(fit, cal, obs, graphs)
        return Localization(out.selected, out.ambiguous, (), (), (), (), False)
    if method == "likelihood":
        selected, unsure = design.old.baseline(fit, cal, obs, graphs, method)
        return Localization(tuple(sorted(selected)), tuple(sorted(unsure)), (), (), (), (), False)

    center = np.median(fit, axis=0)
    scale = 1.4826 * np.median(abs(fit - center), axis=0)
    # Sparse counts can vary while their median absolute deviation is zero.
    scale = np.where(scale > 0, scale, fit.std(axis=0))
    if np.any(scale <= 0):
        raise ValueError("constant reference channel")
    z = abs(np.concatenate([cal, obs[None]]) - center) / scale
    peaks = z.max(axis=1)
    score = peaks[-1]
    if method == "earliest":
        times = np.arange(len(obs) - 1)[:, None]
        first = np.where((z[-1, :-1] > 2) & (z[-1, 1:] > 2), times, len(obs)).min(axis=0)
        rank = np.lexsort((-score, first))
    elif method == "dependency":
        supported = score.copy()
        for graph in graphs:
            for p, c in graph:
                supported[p] += min(score[p], score[c]) / len(graphs)
        rank = np.argsort(-supported)
    else:
        rank = np.argsort(-score)
    active = 20 * np.count_nonzero(peaks.max(axis=1) >= score.max()) <= len(peaks)
    ranking = tuple(rank.tolist())
    return Localization(ranking[:1] if active else (), (), ranking, (), (), (), False)


def overlap(expected, given):
    return len(expected & given), len(given - expected), len(expected - given)


def metrics(raw):
    base = design.old.summarize(raw[..., :8])
    rows = raw.reshape(-1, raw.shape[-1])
    total = rows.sum(axis=0)
    _, tp, fp, fn = total[:4]

    def ratio(a, b):
        return float(a / b) if b else None

    def f1(offset):
        hits, extra, missing = total[offset:offset + 3]
        return ratio(2 * hits, 2 * hits + extra + missing)

    return dict(**base, exact_count=total[0], precision=ratio(tp, tp+fp), recall=ratio(tp, tp+fn),
                all_roots=np.mean(rows[:, 3] == 0) if tp+fn else None,
                top1=ratio(total[9], total[8]), node_f1=f1(10), edge_f1=f1(13),
                complete_calls=total[16], exact_given_complete=ratio(total[17], total[16]))


def intervals(raw, seed):
    # One draw per graph shared across all simultaneous interventions and methods.
    _, families, reps, arms, _ = raw.shape
    rng = np.random.default_rng(seed)
    weights = rng.multinomial(reps, [1/reps]*reps, size=(4000, families)).reshape(4000, -1)
    values = raw[..., :4].sum(axis=3).reshape(len(METHODS), -1, 4)
    exact, tp, fp, fn = (weights.astype(float) @ values).transpose(2, 0, 1)
    f1 = 2 * tp / (2 * tp + fp + fn)

    def bounds(x):
        return np.quantile(x, [.025, .975]).tolist()

    return {k: dict(exact=bounds((exact[0]-exact[i]) / (families*reps*arms)),
                    micro_f1=bounds(f1[0]-f1[i])) for i, k in enumerate(METHODS) if i}


def study(seed, reps):
    arms = design.PLAN["arms"]
    rows = np.zeros((len(METHODS), len(FAMILIES), reps, len(arms), 18), dtype=int)
    timers = {k: Timer() for k in METHODS}
    predictions, dataset = sha256(), sha256()
    probe = None
    for f, family in enumerate(FAMILIES):
        for r in range(reps):
            rng = np.random.default_rng([seed, f, r])
            cases = dict(design.cases(family, rng))
            if list(cases) != arms:
                raise ValueError("incorrect intervention roster")
            for a, (*inputs, truth) in enumerate(cases.values()):
                if probe is None:
                    probe = inputs
                for array in inputs[:3]:
                    dataset.update(array.astype("<f8").tobytes())
                dataset.update(encoded((inputs[3], sorted(truth))))
                nodes, edges = propagation(cases["null"][2], inputs[2], inputs[3], truth)
                for offset in range(len(METHODS)):
                    i = (r*len(arms)+a+offset) % len(METHODS)
                    method = METHODS[i]
                    out = timers[method].run(control, method, *inputs)
                    predictions.update(encoded((method, vars(out))))
                    selected = set(out.selected)
                    counts = design.old.counts(truth, selected, set(out.ambiguous))
                    ranked = bool(len(truth) == 1 and out.ranking)
                    rows[i, f, r, a] = (
                        *counts, ranked, ranked and out.ranking[0] in truth,
                        *overlap(nodes, set(out.propagation_nodes)), *overlap(edges, set(out.propagation_edges)),
                        out.complete, out.complete and selected == truth,
                    )
    two = [arms.index(k) for k in design.PLAN["two_faults"]]
    double = np.take(rows, two, axis=3)
    paired = intervals(double, seed+1)
    results = {}
    for i, k in enumerate(METHODS):
        results[k] = dict(null=metrics(rows[i, :, :, 0]), single=metrics(rows[i, :, :, 1:3]),
                          two=metrics(double[i]), by_condition={s: metrics(double[i, j]) for j, s in enumerate(FAMILIES)},
                          cost=dict(**timers[k].report(), peak_traced_bytes=memory(control, k, *probe)))
    return predictions.hexdigest(), dict(data_sha256=dataset.hexdigest(), methods=results, paired95=paired)


def twins(seed, reps):
    """Contrast identical observations under a latent shift or two direct shifts."""
    result = {}
    for shared in (False, True):
        exact, ambiguous, complete = 0, 0, 0
        for r in range(reps):
            rng = np.random.default_rng([seed, 101, r])
            x = rng.normal(size=(512+40*24, 4))
            # In the shared case the very same shift could be applied once
            # before broadcasting the driver or twice to its measurements.
            if shared:
                x[:, :2] += 2.5*rng.normal(size=(len(x), 1))
            x[-24:, :2] += 6.
            out = localize(x[:512], x[512:-24].reshape(39, 24, 4), x[-24:], ((),))
            exact += out.selected == (0, 1)
            ambiguous += not out.complete and {(0, 1), ()} <= set(out.alternatives)
            complete += out.complete
        result["shared" if shared else "independent"] = dict(
            n=reps, named_pair=exact, both_explanations=ambiguous, complete=complete)
    return result


if __name__ == "__main__":
    with threadpool_limits(limits=1):
        plan = check()
        pin, report = study(plan["recheck_seed"], plan["replicates"])
        report["twins"] = twins(plan["recheck_seed"], plan["replicates"])
        save("causal_recheck", __file__, pin, report)
