"""Offline only: sparse joint disturbance coding and model-conditional root repair.

All arrays use the IV numerical-only interface. No labels, system names,
incident type, coefficients, root count or incident-derived edges are accepted.
"""

from dataclasses import dataclass
from graphlib import TopologicalSorter
from math import comb, log

import numpy as np

from scripts.genesis4_causal import Localization, validate


def _design(x, kind):
    if kind == "bend":
        # Bounded sigmoid with a linear tail available independently.
        return np.concatenate([x, np.tanh(x)], axis=-1)
    if kind == "hinge":
        return np.concatenate([x, np.maximum(x, 0)], axis=-1)
    return x


def _lag(x):
    return np.concatenate([x[..., :1, :], x[..., :-1, :]], axis=-2)


@dataclass
class NormalEquation:
    parents: tuple[int, ...]
    kind: str
    beta: np.ndarray
    reference: np.ndarray
    phi: float
    sigma: float

    def predict(self, x):
        p = x[..., self.parents]
        design = np.concatenate([p, _lag(p)], axis=-1) if self.kind == "delay" else _design(p, self.kind)
        return self.beta[0] + design @ self.beta[1:]


def _equation(fit, child, parents):
    x, y = fit[:, parents], fit[1:, child]
    n = len(y)
    best = None
    for kind in (("linear", "bend", "hinge", "delay") if parents else ("linear",)):
        a = np.concatenate([x[1:], x[:-1]], axis=1) if kind == "delay" else _design(x[1:], kind)
        design = np.column_stack([np.ones(n), a])
        # Ridge stabilizes weak or redundant edges; an unidentified individual
        # edge is never deemed established merely because it has a coefficient.
        reg = np.eye(design.shape[1]) * np.sqrt(n) * 0.015
        reg[0, 0] = 0
        weight = np.ones(n)
        for _ in range(2):
            xtw = design.T * weight
            beta = np.linalg.solve(xtw @ design + reg, xtw @ y)
            e = y - design @ beta
            s = max(np.median(np.abs(e - np.median(e))) * 1.4826, 1e-5)
            weight = np.minimum(1.0, 2.5 * s / np.maximum(np.abs(e), 1e-8))
        # Robust likelihood surrogate; choose only using historical measurements.
        ae = np.abs(e)
        loss = np.where(ae <= 2.5*s, e*e, 5*s*ae - (2.5*s)**2)
        ic = n * np.log(max(np.mean(loss), 1e-10)) + len(beta) * log(n)
        if best is None or ic < best[0]:
            best = ic, kind, beta, e
    _, kind, beta, e = best
    # Estimate positive and negative serial dependence on bounded scores.
    q = np.clip(e, *np.quantile(e, [.015, .985]))
    phi = float(np.clip(q[:-1] @ q[1:] / max(q[:-1] @ q[:-1], 1e-12), -.92, .92))
    if abs(phi) < 2 / np.sqrt(n):
        phi = 0.0
    v = e[1:] - phi*e[:-1]
    sigma = max(np.std(np.clip(v, *np.quantile(v, [.01, .99]))), .02)
    return NormalEquation(parents, kind, beta, e, phi, sigma)


def _bf(z, width):
    """Log marginal likelihood against zero, N(0,1) effect size prior."""
    return .5*(width/(1+width)*np.minimum(z*z, 1e4) - np.log1p(width))


def _contrast(fit, blocks, child, m):
    err = blocks[..., child] - m.predict(blocks)
    # Drop the unobserved pre-block lag, not a made-up historical value.
    raw = err[:, 1:]
    white = np.clip((raw-m.phi*err[:, :-1])/m.sigma, -5, 5)
    normal = np.clip((m.reference[1:] - m.phi*m.reference[:-1])/m.sigma, -5, 5)
    white -= normal.mean()
    ref_sd = max(normal.std(), .02)
    white /= ref_sd
    normal = (normal-normal.mean()) / ref_sd
    w = white.shape[1]
    # Persistent shifts are estimated in the original residual, with the AR
    # design's first observation; differencing alone would erase a level shift.
    first = np.clip(err[:, 0]*np.sqrt(1-m.phi**2)/m.sigma, -5, 5)
    if m.kind == "delay":
        # No actual pre-window lag even for the first innovation. Start at t=1.
        white = white[:, 1:]
        w = white.shape[1]
        first = np.clip(raw[:, 0]*np.sqrt(1-m.phi**2)/m.sigma, -5, 5)
    weights_sq = (1-m.phi**2) + w*(1-m.phi)**2
    z = (first*np.sqrt(1-m.phi**2) + white.sum(axis=1)*(1-m.phi))/np.sqrt(weights_sq)
    base = _bf(z, weights_sq)
    scale_error = (np.abs(white) - np.mean(np.abs(normal))) / max(np.std(np.abs(normal)), .15)
    # This variance contrast has no claim to an exact Gaussian likelihood.
    gains = [_bf(scale_error.sum(axis=1)/np.sqrt(w), w)]
    if w >= 6:
        cuts = (slice(0, w//2), slice(w//2, w))
        for k in cuts:
            part = white[:, k]
            gains.append(_bf(part.sum(axis=1)/np.sqrt(part.shape[1]), part.shape[1]))
    if m.parents:
        start = blocks.shape[1]-w
        for p in m.parents:
            x = np.clip(blocks[:, start:, p], -3., 3.)
            x = x - x.mean(axis=1, keepdims=True)
            xx = (x*x).sum(axis=1)
            # Demeaned instruments do not claim slope identification without
            # within-window variation.
            gains.append(_bf((x*white).sum(axis=1)/np.sqrt(np.maximum(xx, 1e-6)), xx))
    other = np.logaddexp.reduce(np.stack(gains), axis=0)-log(len(gains))
    # Diagonal location evidence is replaced by a joint covariance model below.
    mix = np.logaddexp(base, other) - log(2)
    return z, mix-base, normal, weights_sq


def _subsets(z, bonus, corr, tau):
    """Forward sparse marginal likelihood with exact covariance updates per path.

    Search ≤8 members for bounded work. k counts are estimated, never supplied.
    A small bounded beam would still be approximate; expose near alternatives
    rather than asserting this forward path globally optimal.
    """
    blocks, d = z.shape
    kmax = min(d, 8)
    prec = np.broadcast_to(np.linalg.inv(corr), (blocks, d, d)).copy()
    b = (prec @ z[..., None])[..., 0]
    used = np.zeros((blocks, d), dtype=bool)
    scores = np.zeros((blocks, kmax+1))
    order = np.zeros((blocks, kmax), dtype=int)
    row = np.arange(blocks)
    accumulated = np.zeros(blocks)
    initial = None
    for k in range(kmax):
        diag = np.diagonal(prec, axis1=1, axis2=2)
        den = 1+tau*diag
        gain = .5*(tau*b*b/den-np.log(den)) + bonus
        if initial is None:
            initial = gain.copy()
        j = np.argmax(np.where(used, -np.inf, gain), axis=1)
        order[:, k] = j
        accumulated += gain[row, j]
        # Prior 2^-k distributed uniformly over all subsets of each size.
        scores[:, k+1] = accumulated - (k+1)*log(2) - log(comb(d, k+1))
        col = prec[row, :, j].copy()
        update = tau[j] / den[row, j]
        b -= (update*b[row, j])[:, None]*col
        prec -= update[:, None, None]*(col[:, :, None]*col[:, None, :])
        used[row, j] = True
    return scores, order, initial[-1]


def _repair(observed, fit, models, graph, roots):
    """Estimate transmitted changes from matched residual-preserving paths.

    Replace selected root residual distributions with normal quantiles, keeping
    temporal rank within the observed block. No true counterfactual is consumed.
    Evaluate each active parent against the all-parent repair with that edge
    restored, not against an observational correlation.
    """
    d = len(models)
    counter = observed.copy()
    changed = set()
    edges = set()
    for c in TopologicalSorter({i: graph[i] for i in range(d)}).static_order():
        model = models[c]
        baseline = model.predict(observed)
        repaired = model.predict(counter)
        err = observed[:, c]-baseline
        if c in roots:
            # Map tied residuals identically; never introduce fake time ordering.
            _, inv, counts = np.unique(err, return_inverse=True, return_counts=True)
            quantiles = (counts.cumsum()-.5*counts)/len(err)
            synthetic_error = np.quantile(model.reference, quantiles)[inv]
            counter[:, c] = repaired + synthetic_error
            changed.add(c)
            continue
        support = set(graph[c]) & changed
        if not support:
            continue
        # Estimate expected transmitted response in units of healthy child
        # variation. This is effect size, not proof of direction or causation.
        counter[:, c] = repaired + err
        total = np.sqrt(np.mean((baseline-repaired)**2))
        floor = max(.12*np.std(fit[:, c]), .20*model.sigma)
        if total <= floor:
            counter[:, c] = observed[:, c]
            continue
        contributing = []
        for p in support:
            partial = counter.copy()
            partial[:, p] = observed[:, p]
            size = np.sqrt(np.mean((model.predict(partial)-repaired)**2))
            if size > floor:
                contributing.append(p)
        if contributing:
            changed.add(c)
            edges.update((p, c) for p in contributing)
        else:
            counter[:, c] = observed[:, c]
    return changed-set(roots), edges


def localize(fit, calibration, observed, graphs) -> Localization:
    family = validate(fit, calibration, observed, graphs)
    fit = fit.astype(float, copy=False)
    center, scale = fit.mean(axis=0), fit.std(axis=0)
    if np.any(scale == 0):
        raise ValueError("constant reference channel")
    fit = (fit-center)/scale
    blocks = (np.concatenate([calibration, observed[None]])-center)/scale
    if np.max(np.abs(blocks)) > 1e8:
        raise ValueError("unsupported extrapolation")
    d = fit.shape[1]
    cache, per_graph = {}, []
    for graph in family:
        models, features = [], []
        for c, parents in enumerate(graph):
            if (c, parents) not in cache:
                equation = _equation(fit, c, parents)
                cache[c, parents] = equation, _contrast(fit, blocks, c, equation)
            model, feature = cache[c, parents]
            models.append(model)
            features.append(feature)
        signed, bonuses, refs, tau = zip(*features, strict=True)
        normal = np.column_stack(refs)
        # Shrink towards independent disturbances; a latent common disturbance
        # can remain indistinguishable from multiple observed interventions.
        corr = normal.T @ normal / len(normal)
        shrink = max(.15, d/(len(normal)+d))
        corr = (1-shrink)*corr + shrink*np.eye(d)
        utility, orders, ranks = _subsets(np.column_stack(signed), np.column_stack(bonuses),
                                           corr, np.asarray(tau))
        per_graph.append((graph, models, corr, utility, orders, ranks))
    maxima = np.max([v[3].max(axis=1) for v in per_graph], axis=0)
    # Finite sample rank (entire block, all graphs, including subset search).
    active = (1+np.sum(maxima[:-1] >= maxima[-1]))*20 <= len(maxima)
    choices, alternatives, latent = [], set(), False
    for graph, models, corr, utility, order, _ in per_graph:
        k = int(np.argmax(utility[-1])) if active else 0
        roots = set(order[-1, :k].tolist())
        supported = roots.copy()
        for c in roots:
            for p in graph[c]:
                # Positive mass outside historical support is not a differentiable
                # root test. Retain the alternative; no fabricated complete set.
                med = np.median(blocks[-1, :, p])
                if not fit[:, p].min() <= med <= fit[:, p].max():
                    supported.discard(c)
        alternatives.update([tuple(sorted(roots)), tuple(sorted(supported))])
        if active:
            for a in np.flatnonzero(utility[-1] >= utility[-1, k]-log(2)):
                alternatives.add(tuple(sorted(order[-1, :a].tolist())))
        for c in roots:
            for p in roots:
                if c < p and abs(corr[c, p]) > .7:
                    latent = True
                    alternatives.add(tuple(sorted(roots-{c, p})))
                    supported -= {c, p}
        choices.append(supported)
    certain = set.intersection(*choices)
    nodes_edges = [_repair(blocks[-1], fit, v[1], v[0], certain) for v in per_graph]
    propagated = set.intersection(*(v[0] for v in nodes_edges))
    edges = set.intersection(*(v[1] for v in nodes_edges))
    # Intersecting DAGs can disconnect paths. Report only jointly reachable ones.
    reached = set(certain)
    for _ in range(d):
        more = {c for p, c in edges if p in reached}
        if more <= reached:
            break
        reached |= more
    propagated &= reached
    edges = {(p,c) for p,c in edges if p in reached and c in propagated}
    possible = set.union(*(set(a) for a in alternatives))
    ranks = np.mean([v[5] for v in per_graph], axis=0)
    ranking = tuple(sorted(range(d), key=lambda i: (i not in certain, -ranks[i], i)))
    serial = {c for v in per_graph for c,m in enumerate(v[1]) if m.phi}
    nonlinear = {c for v in per_graph for c,m in enumerate(v[1]) if m.kind in ("bend","hinge")}
    return Localization(tuple(sorted(certain)),tuple(sorted(possible-certain)),ranking,
                        tuple(sorted(alternatives)),tuple(sorted(propagated)),tuple(sorted(edges)),
                        False,tuple(sorted(serial)),tuple(sorted(nonlinear)),latent)


def graph_hypotheses(fit):
    """Build at most two DAG *hypotheses* using only a chronological healthy fit.

    A signed partial association must replicate in both halves. Asymmetric
    one-step predictability can orient that association under extra assumptions;
    it is not a causal proof. Unoriented links receive opposite tie orders, not
    a claim to enumerate a full equivalence class. No incident data are read.
    """
    if (not isinstance(fit, np.ndarray) or fit.ndim != 2 or fit.dtype.kind not in "fiu"
            or not 64 <= len(fit) <= 8192 or not 2 <= fit.shape[1] <= 64
            or not np.isfinite(fit).all() or np.max(np.abs(fit.astype(float))) > 1e30):
        raise ValueError("expected finite bounded historical matrix")
    n, d = fit.shape
    halves = np.array_split(fit.astype(float), 2)
    runs = []
    standardized = []
    for a in halves:
        mu, sd = a.mean(0), a.std(0)
        if np.any(sd == 0):
            # No reproducible skeleton can be claimed for all this roster.
            return ((),)
        x = np.clip((a-mu)/sd, -4, 4)
        x -= x.mean(0)
        standardized.append(x)
        # Shrunk partial associations condition on every measured channel;
        # unmeasured sources and contemporaneous colliders still matter.
        prec = np.linalg.inv(x.T@x/len(x) + np.eye(d)*max(.025, d/len(x)))
        partial = -prec/np.sqrt(np.outer(np.diag(prec), np.diag(prec)))
        runs.append(partial)
    threshold = np.sqrt(2*np.log(max(4, d*(d-1)))/min(map(len, halves)))
    evidence = []
    for i in range(d):
        for j in range(i):
            left, right = runs[0][j,i], runs[1][j,i]
            if left*right > 0 and min(abs(left),abs(right)) > threshold:
                evidence.append((min(abs(left),abs(right)), j, i))

    # Bound fan-in for every returned graph. Indistinguishable exact ties use
    # a numerical historical ordering; that order is not a causal assertion.
    degree = [0]*d
    links = []
    votes = []
    train, valid = standardized
    known = [set() for _ in range(d)]

    def gain(p, c):
        own = train[:-1, c]
        design = np.stack([own, train[:-1,p]], axis=-1)
        target = train[1:, c]
        beta = np.linalg.solve(design.T@design + .2*np.eye(2), design.T@target)
        phi = own@target/(own@own + .2)
        old = valid[1:, c] - phi*valid[:-1, c]
        new = valid[1:, c] - valid[:-1, [c,p]]@beta
        return len(old)*np.log(max(1e-10,old@old)/max(1e-10,new@new))

    for strength, p, c in sorted(evidence, reverse=True):
        if max(degree[p],degree[c]) >= 4:
            continue
        degree[p] += 1
        degree[c] += 1
        links.append((p,c))
        fwd, rev = gain(p,c), gain(c,p)
        penalty = np.log(len(valid)) + 2*np.log(d)
        if max(fwd,rev) > penalty and abs(fwd-rev) > penalty:
            a,b = (p,c) if fwd > rev else (c,p)
            votes.append((abs(fwd-rev),strength,a,b))
    # An inconsistent temporal order cannot license a directed cycle in this
    # DAG adapter; retain the strongest compatible constraints only.
    def ancestors(i):
        seen, stack = set(), [i]
        while stack:
            t = stack.pop()
            for parent in known[t]-seen:
                seen.add(parent)
                stack.append(parent)
        return seen

    for _, _, a,b in sorted(votes, reverse=True):
        if b not in ancestors(a):
            known[b].add(a)
    moment = np.mean(train**3, axis=0)
    variants = []
    for sign in (1,-1):
        ordered = []
        placed = set()
        while len(ordered) < d:
            ready = [i for i in range(d) if i not in placed and known[i] <= placed]
            i = min(ready, key=lambda j, sign=sign: (sign*moment[j],sign*j))
            ordered.append(i)
            placed.add(i)
        rank = {node:i for i,node in enumerate(ordered)}
        edges = tuple(sorted((p,c) if rank[p] < rank[c] else (c,p) for p,c in links))
        if edges not in variants:
            variants.append(edges)
    return tuple(variants)
