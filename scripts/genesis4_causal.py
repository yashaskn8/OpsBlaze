"""Research-only comparison of sets of disturbed conditional mechanisms."""

from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from math import comb, log

import numpy as np


@dataclass(frozen=True)
class Localization:
    selected: tuple[int, ...]
    ambiguous: tuple[int, ...]
    ranking: tuple[int, ...]
    alternatives: tuple[tuple[int, ...], ...]
    propagation_nodes: tuple[int, ...]
    propagation_edges: tuple[tuple[int, int], ...]
    complete: bool
    serial_nodes: tuple[int, ...] = ()
    nonlinear_nodes: tuple[int, ...] = ()
    shared_driver_possible: bool = False


def validate(fit, calibration, observed, graphs):
    for a, ndim in ((fit, 2), (calibration, 3), (observed, 2)):
        if (not isinstance(a, np.ndarray) or a.ndim != ndim or a.dtype.kind not in "fiu"
                or a.size > 1_000_000 or not np.isfinite(a).all()
                or np.max(np.abs(a.astype(float, copy=False)), initial=0) > 1e30):
            raise ValueError("expected finite bounded numeric arrays")
    n, d = fit.shape
    m, w, channels = calibration.shape
    if (not 64 <= n <= 8192 or not 2 <= d <= 64 or not 19 <= m <= 256
            or not 4 <= w <= 128 or channels != d or observed.shape != (w, d)
            or not isinstance(graphs, (tuple, list)) or not 1 <= len(graphs) <= 8):
        raise ValueError("incompatible shapes or graph count")
    unique = set()
    for graph in graphs:
        if not isinstance(graph, (tuple, list)) or len(graph) > 8 * d:
            raise ValueError("invalid influence graph")
        parents = {i: set() for i in range(d)}
        for edge in graph:
            if (not isinstance(edge, (tuple, list)) or len(edge) != 2
                    or any(type(i) is not int or not 0 <= i < d for i in edge)):
                raise ValueError("invalid influence edge")
            parents[edge[1]].add(edge[0])
        if any(len(p) > 8 for p in parents.values()):
            raise ValueError("too many parents")
        try:
            TopologicalSorter(parents).prepare()
        except CycleError as exc:
            raise ValueError("cyclic influence graph") from exc
        unique.add(tuple(tuple(sorted(p)) for p in parents.values()))
    return tuple(sorted(unique))


def _terms(x, prior, kind):
    if kind == "lag":
        return np.concatenate((x, prior), axis=-1)
    if kind == "curved":
        return np.concatenate((x, np.minimum(x*x, 16)), axis=-1)
    if kind == "saturating":
        bounded = np.tanh(x)
        derivative = 1-bounded**2
        # Allow displacement and scale of the bend to differ from the
        # centering and scale of the parent measurement.
        return np.concatenate((bounded, derivative, derivative*x), axis=-1)
    return x


def _prediction_design(parents, reference, phi):
    """Factor the shared predictive variance induced by an estimated normal fit."""
    fit = np.column_stack((np.ones(len(reference)), reference))
    blocks = np.concatenate((np.ones((*parents.shape[:2], 1)), parents), axis=-1)
    if phi:
        # Sensitivities use the same innovation operator as the errors.
        for x in (fit, blocks):
            x[..., 1:, :] -= phi*x[..., :-1, :]
            x[..., 0, :] *= np.sqrt(1-phi**2)
    r = np.linalg.qr(fit, mode="r")
    return blocks @ np.linalg.solve(r, np.eye(len(r)))


def _contrasts(errors, reference, parents, parent_reference, phi, prediction_variance):
    """Contrast persistent and partial changes, with their serial innovation filters."""
    width = errors.shape[1]
    scale = max(reference.std(), 1e-6)
    tail = np.mean((reference / scale) ** 4)
    cap = 2.5 if tail > 5 else 4.
    e = np.clip(errors / scale, -cap, cap)
    r = np.clip(reference / scale, -cap, cap)
    e -= r.mean()
    r -= r.mean()
    e /= max(r.std(), 1e-6)
    # Absolute innovations also detect reductions in residual variation.
    amplitude = np.abs(r / max(r.std(), 1e-6))
    energy = (np.abs(e) - amplitude.mean()) / max(amplitude.std(), 1e-6)
    x = np.clip(parents, -3, 3)
    x = x - np.clip(parent_reference, -3, 3).mean(axis=0)
    initial = np.sqrt(1 - phi**2)
    design = _prediction_design(parents, parent_reference, phi) if prediction_variance else None
    windows = [(0, width)]
    if width >= 8:
        windows += [(0, width//2), (width//2, width)]
    if width >= 16:
        windows += [(width//4, 3*width//4), (3*width//4, width)]
    evidence = []
    for start, end in windows:
        response = e[:, start:end]
        step = np.full(end-start, 1.-phi)
        step[0] = initial if start == 0 else 1.
        # Repeated extrapolation errors share coefficient uncertainty. For a
        # projection w the additional variance is ||w' X_query R^-1||^2.
        location = (response @ step / np.linalg.norm(step)) ** 2
        if design is not None:
            local = design[:, start:end]
            location /= 1 + np.sum((step @ local)**2, axis=1) / (step @ step)
        spread = energy[:, start:end].sum(axis=1)**2 / (end-start)
        stats = [location, spread]
        if x.shape[-1]:
            # Filter a putative change in slope by the same AR operator.
            instrument = x[:, start:end].copy()
            instrument[:, 1:] -= phi*x[:, start:end-1]
            if start == 0:
                instrument[:, 0] *= initial
            norm = np.maximum(np.linalg.norm(instrument, axis=1), 1e-6)
            projected = (response[:, :, None]*instrument).sum(axis=1)/norm
            slopes = projected**2
            if design is not None:
                shared = instrument.swapaxes(1, 2) @ local
                slopes /= 1 + np.sum(shared**2, axis=2) / norm**2
            stats.extend(slopes.T)
        # Mix alternatives over contrasts and locations without selecting a
        # fault family or giving high-dimensional nodes extra tests for free.
        evidence.append(np.logaddexp.reduce(0.5*np.asarray(stats), axis=0)-log(len(stats)))
    return np.logaddexp.reduce(evidence, axis=0) - log(len(windows))


@dataclass
class Mechanism:
    scores: np.ndarray
    innovations: np.ndarray
    phi: float
    kind: str
    supported_parents: tuple[int, ...]


def _fit_mechanism(fit, blocks, target, parents, prediction_variance):
    x = fit[:, parents]
    y = fit[1:, target]
    n = len(y)
    best = float("inf")
    # Historical BIC chooses curvature and a delayed contribution. A free
    # intercept and an extra selection penalty protect the linear default.
    for kind in (("linear", "saturating", "curved", "lag") if parents else ("linear",)):
        features = _terms(x[1:], x[:-1], kind)
        design = np.column_stack((np.ones(n), features))
        beta, _, rank, singular = np.linalg.lstsq(design, y, rcond=1e-8)
        if rank != len(beta) or singular[-1] < 1e-8*singular[0]:
            continue
        residual = y-design@beta
        loss = n*log(max(np.mean(residual**2), 1e-14))
        loss += (len(beta) + (kind != "linear"))*log(n)
        if loss < best:
            best, choice, coef, reference, predictors = loss, kind, beta, residual, features
    if not np.isfinite(best) or reference.std() < 1e-7:
        raise ValueError("unidentified normal mechanism")
    bx = blocks[..., parents]
    if choice == "lag":
        features = _terms(bx[:, 1:], bx[:, :-1], choice)
        targets = blocks[:, 1:, target]
    else:
        features = _terms(bx, bx, choice)
        targets = blocks[:, :, target]
    error = targets - coef[0] - features@coef[1:]
    phi = float(reference[:-1] @ reference[1:] / (reference[:-1] @ reference[:-1]))
    phi = float(np.clip(phi, -0.95, 0.95)) if abs(phi) > np.sqrt(log(n)/n) else 0.
    innovations = reference[1:] - phi*reference[:-1]
    error[:, 1:] -= phi*error[:, :-1]
    error[:, 0] *= np.sqrt(1-phi**2)
    scores = _contrasts(error, innovations, features, predictors, phi, prediction_variance)
    influence = predictors.std(axis=0)*np.abs(coef[1:])
    if len(influence) > len(parents):
        influence = influence.reshape(-1, len(parents)).sum(axis=0)
    supported = tuple(p for p, w in zip(parents, influence, strict=True) if w > .10)
    return Mechanism(scores, innovations, phi, choice, supported)


def _set_scores(panel, width):
    """Optimal complete explanation for each size under an additive saving.

    Charge a BIC-style effect parameter per member and identify the set among
    all subsets up to this size. Costs and savings are ranking criteria in nats.
    """
    d = panel.shape[1]
    order = np.argsort(-panel, axis=1, kind="stable")
    cumulative = np.take_along_axis(panel, order, axis=1).cumsum(axis=1)
    count = 1
    costs = []
    for k in range(1, d+1):
        count += comb(d, k)
        costs.append(k*(1 + .5*log(width)) + log(count))
    return order, np.column_stack((np.zeros(len(panel)), cumulative-costs))


def _onset(values):
    width = len(values)
    span = min(5, max(2, width//5))
    local = np.lib.stride_tricks.sliding_window_view(values, span)
    active = (np.abs(local.mean(axis=-1)) > 1.25) | (np.mean(local**2, axis=-1) > 4)
    indices = np.flatnonzero(active)
    return int(indices[0]) if len(indices) else None


def localize(fit, calibration, observed, graphs, *, prediction_variance=True) -> Localization:
    family = validate(fit, calibration, observed, graphs)
    scale = fit.std(axis=0, dtype=float)
    if np.any(scale == 0):
        raise ValueError("constant reference channel")
    center = fit.mean(axis=0, dtype=float)
    fit = (fit - center)/scale
    blocks = (np.concatenate((calibration, observed[None])) - center)/scale
    if np.any(np.abs(blocks) > 1e8):
        raise ValueError("unsupported extrapolation")
    d = len(scale)
    cache = {}
    marginal = []
    for node in range(d):
        model = _fit_mechanism(fit, blocks, node, (), prediction_variance)
        cache[node, ()] = model
        marginal.append(model.scores)
    panels, options, mechanisms = [], [], []
    for graph in family:
        models = []
        for node, parents in enumerate(graph):
            if (node, parents) not in cache:
                cache[node, parents] = _fit_mechanism(fit, blocks, node, parents, prediction_variance)
            models.append(cache[node, parents])
        panel = np.column_stack([model.scores for model in models])
        if not np.isfinite(panel).all():
            raise ValueError("nonfinite contrast")
        panels.append(panel)
        options.append(_set_scores(panel, observed.shape[0]))
        mechanisms.append(models)
    # Global blocked gate includes the subset search and graph alternatives.
    # Ties count against opening an incident.
    maxima = np.max([utility.max(axis=1) for _, utility in options], axis=0)
    active = 20*(1+np.count_nonzero(maxima[:-1] >= maxima[-1])) <= len(maxima)
    winners, alternatives, edge_sets = [], set(), []
    latent = False
    marginal = np.column_stack(marginal)
    changed = marginal[-1] > np.quantile(marginal[:-1], .95, axis=0)
    starts = [_onset(blocks[-1, :, i]) for i in range(d)]
    serial, nonlinear = set(), set()
    for (orders, utilities), models, panel in zip(options, mechanisms, panels, strict=True):
        order = orders[-1]
        size = int(np.argmax(utilities[-1])) if active else 0
        roots = tuple(sorted(order[:size].tolist()))
        agreed = set(roots)
        if prediction_variance:
            # A second intervention and a change in extrapolated response
            # are observationally confounded outside normal parent support.
            for child in roots:
                for parent in graph[child]:
                    history = fit[:, parent]
                    typical = np.median(blocks[-1, :, parent])
                    if not history.min() <= typical <= history.max():
                        agreed.discard(child)
            alternatives.add(tuple(sorted(agreed)))
        winners.append(agreed)
        alternatives.add(roots)
        if active:
            # Keep the nearest alternative cardinalities and the best swap
            # only if the difference is at most half a natural-log unit.
            for other in (size-1, size+1):
                if 0 <= other <= d and utilities[-1, size]-utilities[-1, other] <= .5:
                    alternatives.add(tuple(sorted(order[:other].tolist())))
            if 0 < size < d and panel[-1, order[size-1]]-panel[-1, order[size]] <= .5:
                alternatives.add(tuple(sorted([*order[:size-1].tolist(), int(order[size])])))
        residuals = [models[i].innovations for i in roots]
        if len(roots) >= 2:
            corr = np.corrcoef(residuals)
            # Co-moving normal innovations make a shared disturbance plausible.
            # Remove that pair from a competing observable-root explanation.
            for a, b in zip(*np.where(np.triu(np.abs(corr), 1) > .70), strict=True):
                if corr[a, b]*blocks[-1, :, roots[a]].mean()*blocks[-1, :, roots[b]].mean() > 0:
                    latent = True
                    alternatives.add(tuple(n for n in roots if n not in (roots[a], roots[b])))
        edges = set()
        for child, model in enumerate(models):
            if model.phi:
                serial.add(child)
            if model.kind in ("curved", "saturating"):
                nonlinear.add(child)
            for parent in model.supported_parents:
                if (child not in roots and changed[child] and (changed[parent] or parent in roots)
                        and marginal[-1, child] > panel[-1, child]
                        and starts[parent] is not None and starts[child] is not None
                        and starts[parent] <= starts[child]+1):
                    edges.add((parent, child))
        edge_sets.append(edges)
    selected = set.intersection(*winners)
    possible = set.union(*(set(option) for option in alternatives))
    certain = set.intersection(*(set(option) for option in alternatives))
    # Only graph consensus, plus explicit shared-driver uncertainty, affects
    # the point estimate. Near-tied statistical alternatives remain visible.
    if latent:
        selected &= certain
    ambiguous = possible-selected
    reachable = set(selected)
    edges = set.intersection(*edge_sets)
    for _ in range(d):
        more = {c for p, c in edges if p in reachable and c not in ambiguous}
        if more <= reachable:
            break
        reachable |= more
    propagation = tuple(sorted((p, c) for p, c in edges if p in reachable and c in reachable))
    scores = np.mean([panel[-1] for panel in panels], axis=0)
    ranking = tuple(sorted(range(d), key=lambda i: (i not in selected, -scores[i], i)))
    complete = len(alternatives) == 1 and not latent and not any(
        changed[i] and i not in reachable for i in range(d)
    )
    return Localization(tuple(sorted(selected)), tuple(sorted(ambiguous)), ranking,
                        tuple(sorted(alternatives)), tuple(sorted(reachable-selected)), propagation,
                        bool(complete), tuple(sorted(serial)), tuple(sorted(nonlinear)), latent)
