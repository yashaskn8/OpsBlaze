"""Offline paired-window group attribution with an explicit context alternative.

No event times, labels, names or causal graph are inference inputs. The rows
represent a predeclared common observation grid, with NaN only for actual
unobserved samples. Point hypotheses are not established physical causes.
"""
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class GroupAttribution:
    selected: tuple[int, ...]
    ranking: tuple[int, ...]
    alternatives: tuple[tuple[int, ...], ...]
    marginal_selected: tuple[int, ...]
    ambiguous: tuple[int, ...]
    unknown_groups: tuple[int, ...]
    context_validated: tuple[int, ...]
    context_unavailable_or_outside: tuple[int, ...]
    scope: str
    null_reference_ranks: tuple[tuple[int, float], ...]
    complete: bool = False


def _validate(fit, cal, pair, groups):
    for a, ndim in ((fit, 4), (cal, 4), (pair, 3)):
        if (not isinstance(a, np.ndarray) or a.ndim != ndim or a.dtype.kind not in "fiu"
                or a.size > 8_000_000 or np.isinf(a).any()
                or np.max(np.abs(a.astype(float, copy=False)), where=~np.isnan(a), initial=0) > 1e30):
            raise ValueError("bounded numeric arrays; NaN denotes unobserved samples")
    m, phases, w, d = fit.shape
    if (phases != 2 or not 24 <= m <= 128 or not 19 <= len(cal) <= 128
            or not 8 <= w <= 128 or not 2 <= d <= 512
            or cal.shape[1:] != fit.shape[1:] or pair.shape != fit.shape[1:]
            or fit.size + cal.size + pair.size > 8_000_000):
        raise ValueError("incompatible paired-window budget")
    if (not isinstance(groups, (tuple, list)) or len(groups) != d
            or any(type(i) is not int or not -1 <= i < 128 for i in groups)):
        raise ValueError("invalid public measurement scope map")
    group_ids = tuple(sorted(set(groups)-{-1}))
    if len(group_ids) < 2:
        raise ValueError("at least two observable groups required")
    members = {i: tuple(j for j, g in enumerate(groups) if g == i) for i in group_ids}
    return group_ids, members, tuple(j for j, g in enumerate(groups) if g == -1)


def _median_support(a):
    """Window median with explicit missingness; no imputed sensor values."""
    count = np.isfinite(a).sum(axis=1)
    med = np.ma.median(np.ma.masked_invalid(a), axis=1).filled(np.nan)
    med[count * 4 < 3*a.shape[1]] = np.nan
    return med


def _contrasts(pairs):
    pre, post = pairs[:, 0], pairs[:, 1]
    a, b = _median_support(pre), _median_support(post)
    pre_spread = _median_support(np.abs(pre-a[:, None, :]))
    post_spread = _median_support(np.abs(post-b[:, None, :]))
    split = pairs.shape[2]//2
    return np.stack((b-a, post_spread-pre_spread,
                     _median_support(post[:, :split])-a,
                     _median_support(post[:, split:])-a), axis=-1)


def _robust_location_scale(values):
    center = np.median(values)
    scale = 1.4826*np.median(np.abs(values-center))
    if scale == 0:
        scale = (np.quantile(values, .75)-np.quantile(values, .25))/1.349
    if scale == 0:
        scale = values.std()
    return float(center), float(scale)


def _metric_scores(raw, nfit):
    n, d, features = raw.shape
    z = np.full_like(raw, np.nan)
    novel_constant = np.zeros((n,d), dtype=bool)
    required = max(12, (4*nfit+4)//5)
    for j in range(d):
        for k in range(features):
            a = raw[:, j, k]
            valid = np.isfinite(a)
            fit = a[:nfit][valid[:nfit]]
            if len(fit) < required:
                continue
            center, scale = _robust_location_scale(fit)
            if scale == 0:
                # Structurally quiet histories admit exact observed equality,
                # not an invented scale for new states in a dormant counter.
                equal = valid & (a == center)
                novel_constant[:, j] |= valid & ~equal
                z[equal, j, k] = 0.
            else:
                # Clip in original units before division to avoid tiny-scale overflow.
                z[valid, j, k] = np.clip((a[valid]-center), -12*scale, 12*scale)/scale
    found = np.isfinite(z).any(axis=-1)
    metric = np.max(np.where(np.isfinite(z), np.abs(z), 0.), axis=-1)
    metric[~found] = np.nan
    return metric, novel_constant


def _group_scores(metric, members):
    out = np.full((len(metric), len(members)), np.nan)
    for k, ix in enumerate(members.values()):
        block = metric[:, ix]
        enough = np.isfinite(block).sum(axis=1)*4 >= 3*len(ix)
        maxima = np.max(np.where(np.isfinite(block), block, 0.), axis=1)
        out[enough, k] = maxima[enough]
    return out


def _context_scores(metric, indices):
    if not indices:
        return np.full((len(metric), 2), np.nan)
    result = np.full((len(metric), 2), np.nan)
    for i, row in enumerate(metric[:, indices]):
        values = row[np.isfinite(row)]
        if 4*len(values) >= 3*len(indices):
            result[i] = [np.median(values), np.quantile(values, .90)]
    return result


def _context_fit(x, y):
    """Huber ridge on bounded normal-context contrasts."""
    design = np.column_stack((np.ones(len(x)), x))
    reg = np.diag([0., .5, .5])
    weights = np.ones(len(x))
    for _ in range(3):
        xtw = design.T*weights
        beta = np.linalg.solve(xtw @ design + reg, xtw @ y)
        residual = y-design @ beta
        _, scale = _robust_location_scale(residual)
        weights = np.minimum(1., 2.5*max(.5, scale)/np.maximum(np.abs(residual), 1e-9))
    return beta


def _predict_context(x, beta):
    return beta[0]+x @ beta[1:]


def _adjust(group, context, nfit):
    adjusted = group.copy()
    accepted, unsupported = [], []
    context_valid = np.isfinite(context).all(axis=1)
    ntrain = nfit//2
    for j in range(group.shape[1]):
        y = group[:, j]
        ok = context_valid & np.isfinite(y)
        if (np.count_nonzero(ok[:ntrain]) < max(8, (4*ntrain+4)//5)
                or np.count_nonzero(ok[ntrain:nfit]) < max(8, (4*(nfit-ntrain)+4)//5)):
            continue
        train_x, train_y = context[:ntrain][ok[:ntrain]], y[:ntrain][ok[:ntrain]]
        val_x, val_y = context[ntrain:nfit][ok[ntrain:nfit]], y[ntrain:nfit][ok[ntrain:nfit]]
        beta = _context_fit(train_x, train_y)
        base_error = np.mean(np.abs(val_y-np.median(train_y)))
        # Eligibility is determined by chronological healthy validation, not
        # by test labels or how many groups are ultimately selected.
        new_error = np.mean(np.abs(val_y-_predict_context(val_x,beta)))
        if base_error <= 1e-8 or new_error >= .90*base_error:
            continue
        fx = context[:nfit][ok[:nfit]]
        fy = y[:nfit][ok[:nfit]]
        full = _context_fit(fx,fy)
        support = ok & (context >= fx.min(axis=0)).all(axis=1) & (context <= fx.max(axis=0)).all(axis=1)
        adjusted[support, j] = y[support]-_predict_context(context[support],full)
        # Outside historical context, use the original group score as a
        # separate hypothesis; never extrapolate the fitted residual mechanism.
        adjusted[~support,j] = np.nan
        accepted.append(j)
        if not support[-1]:
            unsupported.append(j)
    return adjusted, tuple(accepted), tuple(unsupported)


def _normal_scores(scores, nfit):
    normalized = np.full_like(scores, np.nan)
    admitted = []
    for j in range(scores.shape[1]):
        y = scores[:,j]
        valid = np.isfinite(y)
        ref = y[:nfit][valid[:nfit]]
        if len(ref)*5 < 4*nfit:
            continue
        center, scale = _robust_location_scale(ref)
        # This is already a dimensionless group statistic. A lower bound
        # prevents spuriously dividing by small/zero normal dispersion.
        normalized[valid,j] = (y[valid]-center)/max(.5,scale)
        admitted.append(j)
    return normalized, tuple(admitted)


def _rank_gate(scores, nfit, admitted):
    if not admitted:
        return (), {}, ()
    view = scores[:, admitted]
    # Any missing calibration coordinate in the admitted family counts
    # conservatively against opening an incident, never as a zero score.
    maxima = np.max(np.where(np.isfinite(view[nfit:-1]),view[nfit:-1],np.inf),axis=1)
    p = {i:(1+int(np.count_nonzero(maxima >= scores[-1,i])))/(1+len(maxima))
         for i in admitted if np.isfinite(scores[-1,i])}
    order = tuple(sorted(p,key=lambda i:(-scores[-1,i],i)))
    return tuple(sorted(i for i in p if p[i] <= .05)), p, order


def localize(fit_pairs, calibration_pairs, observed_pair, groups, *, use_context=True) -> GroupAttribution:
    """Return a graph-free sparse set of evidential attributions.

    A second view removes only a healthy-validated context response. Its
    marginal alternative stays visible because context can be a descendant or
    confounded, not a known intervention-free causal reference.
    """
    if type(use_context) is not bool:
        raise ValueError("use_context must be boolean")
    group_ids, members, context_ids = _validate(fit_pairs,calibration_pairs,observed_pair,groups)
    nfit = len(fit_pairs)
    pairs = np.concatenate((fit_pairs,calibration_pairs,observed_pair[None]),axis=0).astype(float,copy=False)
    metric, novel = _metric_scores(_contrasts(pairs),nfit)
    raw = _group_scores(metric,members)
    marginal, madmit = _normal_scores(raw,nfit)
    marginal_set, mp, mrank = _rank_gate(marginal,nfit,madmit)
    adjusted, eligible, unsupported = _adjust(raw,_context_scores(metric,context_ids),nfit) if use_context else (raw,(),())
    corrected, cadmit = _normal_scores(adjusted,nfit)
    # Always preserve the marginal path as an explicit alternative. The
    # primary residual regime is used only if its own full healthy support exists.
    chosen = marginal.copy()
    replaced = set(eligible) & set(cadmit)
    for j in replaced:
        # Use the identical predeclared fallback on calibration and query
        # rows when their context coordinates cannot support a residual.
        usable = np.isfinite(corrected[:,j])
        chosen[usable,j] = corrected[usable,j]
    admitted = tuple(sorted(set(madmit) | replaced))
    chosen_set, p, ranking = _rank_gate(chosen,nfit,admitted)
    unknown = {j for j in range(len(group_ids)) if j not in p}
    unknown.update(j for j, indices in enumerate(members.values()) if novel[-1,list(indices)].any())
    alternatives = {marginal_set, chosen_set}
    possible = set(marginal_set) | set(chosen_set)
    # A context-confounded root is unresolved, not disproven. Report it even
    # if the residual selector declines to name it.
    def convert(indices):
        return tuple(group_ids[i] for i in indices)
    return GroupAttribution(convert(chosen_set),convert(ranking),
                            tuple(sorted(convert(a) for a in alternatives)),
                            convert(marginal_set),convert(sorted(possible-set(chosen_set))),
                            convert(sorted(unknown)),convert(sorted(replaced)),
                            convert(sorted(set(unsupported)&replaced)),
                            "retrospective_group_attribution_not_identified_cause",
                            tuple(sorted((group_ids[i],v) for i,v in p.items())))
