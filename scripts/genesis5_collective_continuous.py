"""C3 continuous evidence severity, fit only on independently admitted normal groups.

Not a default, probability of incident, security classification, or authority.
Nothing in this module establishes that caller-supplied groups are exchangeable.
"""
from dataclasses import dataclass
from itertools import combinations

import numpy as np

from scripts.genesis5_collective import _read

FEATURES = ("journal:volume", "journal:adverse", "trace:volume", "trace:adverse")
FLOOR = np.array([.01, .001, .01, .001])
MAX_REFERENCE = 4096
MIN_REFERENCE = 32


def contrasts(reference, decision):
    """Continuous signed volume shift and worst-case positive adverse shift.

    For the capture's all-row adverse rate use closed partial-ID intervals, not
    the subset of rows with a status. With absent or incomparable exposure
    leave the head unavailable. This does not infer absent-source health.
    """
    r, q = _read(reference, 120), _read(decision, 60)
    out = np.full(4, np.nan)
    for i, cols in enumerate(((0, 1, 4), (2, 3, 5))):
        a, b = r[:, cols], q[:, cols]
        if np.any(a < 0) or np.any(b < 0):
            continue
        n, e, k = a.sum(axis=0)
        m, f, j = b.sum(axis=0)
        if not n + m:
            continue
        # 0.5/s regularizer is fixed across all arms; outages/bursts remain signed.
        out[2*i] = np.log1p(2*m/60.) - np.log1p(2*n/120.)
        if n and m and k and j:
            out[2*i+1] = max(0., f/m - (e+n-k)/n)
    return out


def masks():
    # All nonempty subsets; availability changes do not imply negative evidence.
    return [indices for n in range(1,5) for indices in combinations(range(4),n)]


@dataclass(frozen=True)
class NormalModel:
    indices: tuple[int, ...]
    center: np.ndarray
    scale: np.ndarray
    precision: np.ndarray
    pair_precision: tuple[tuple[tuple[int, ...], np.ndarray], ...]

    def normalized(self, x):
        a = (x[list(self.indices)]-self.center)/self.scale
        # Retain signed volume. An adverse decrease is not an anomaly head.
        return np.where(np.array(self.indices)%2==1,np.maximum(0.,a),a)


def _frozen(x):
    x = np.asarray(x, dtype=float).copy()
    x.flags.writeable = False
    return x


def fit_normals(contrasts, group_ids):
    a = np.asarray(contrasts,float)
    if (a.ndim != 2 or a.shape[1] != 4 or not MIN_REFERENCE <= len(a) <= MAX_REFERENCE
            or len(group_ids) != len(a) or len(set(group_ids)) != len(group_ids)
            or np.isinf(a).any()):
        raise ValueError("bounded independently identified normal group feature table required")
    if any(type(g) is not str or not 1 <= len(g) <= 256 for g in group_ids):
        raise ValueError("invalid group key")
    if np.any(a[:,1::2][np.isfinite(a[:,1::2])]<0):
        raise ValueError("negative adverse contrast")
    models = {}
    for ix in masks():
        x = a[:, ix]
        x = x[np.isfinite(x).all(axis=1)]
        if len(x) < MIN_REFERENCE:
            continue
        # Per head robust location and scale; fallback to normal-group RMS if
        # sparse/tied MAD. The fixed floor bounds a weakly supported denominator.
        center = np.median(x,axis=0)
        mad = 1.4826*np.median(abs(x-center),axis=0)
        sd = np.std(x,axis=0,ddof=1)
        scale = np.maximum(np.where(mad>FLOOR[list(ix)],mad,sd),FLOOR[list(ix)])
        z = (x-center)/scale
        cov = np.atleast_2d(np.cov(z,rowvar=False,ddof=1))
        # Standardize covariance to a regularized correlation. Degenerate axes
        # contribute their marginal score, not arbitrary correlation blowups.
        denom = np.sqrt(np.maximum(np.diag(cov),1e-8))
        corr = np.clip(cov / denom[:,None] / denom[None,:],-1.,1.)
        np.fill_diagonal(corr,1.)
        shrink = .75*corr+.25*np.eye(len(ix))
        pair = []
        for kind in (0,1):
            columns = tuple(i for i,k in enumerate(ix) if k%2==kind)
            if len(columns)==2:
                pair.append((columns,_frozen(np.linalg.inv(shrink[np.ix_(columns,columns)]))))
        models[ix] = NormalModel(ix,_frozen(center),_frozen(scale),
                                 _frozen(np.linalg.inv(shrink)),tuple(pair))
    return models


def _energy(z, precision):
    return float(np.sqrt(max(0., z @ precision @ z / len(z))))


def _flat_energy(z, precision):
    # Independent expression of the same continuous computation, not another
    # source of intelligence. Equal-information flat superiority is impossible.
    diagonal = sum(z[i]**2*precision[i,i] for i in range(len(z)))
    cross = sum(2*z[i]*z[j]*precision[i,j] for i,j in combinations(range(len(z)),2))
    return float(np.sqrt(max(0.,(diagonal+cross)/len(z))))


def _score_one(model, x, method):
    z = model.normalized(x)
    direct = {k:abs(float(z[i])) for i,k in enumerate(model.indices)}
    family = [max(v for k,v in direct.items() if k//2==i)
              for i in range(2) if any(k//2==i for k in direct)]
    if method=="max_family":
        return max(family)
    if method=="mean_family":
        return float(np.mean(family))
    if method=="joint":
        return _energy(z, model.precision)
    if method in ("candidate","matched_single"):
        energy = _flat_energy if method=="matched_single" else _energy
        return max(max(family), energy(z,model.precision),
                   *(energy(z[list(ix)],p) for ix,p in model.pair_precision))
    raise ValueError("unknown research arm")


def score(models, x, method="candidate", allowed=(0,1,2,3)):
    raw = np.asarray(x, float)
    if raw.shape != (4,) or np.isinf(raw).any():
        raise ValueError("four bounded-source continuous contrast inputs required")
    observed = tuple(i for i in allowed if np.isfinite(raw[i]))
    if not observed or observed not in models:
        return None
    return _score_one(models[observed],raw,method)


def scores(models, x):
    main = {k:score(models,x,k) for k in (
        "candidate","max_family","mean_family","matched_single","joint")}
    main.update({
        "journal_only":score(models,x,allowed=(0,1)),
        "trace_only":score(models,x,allowed=(2,3)),
        "volume_only":score(models,x,allowed=(0,2)),
        "adverse_only":score(models,x,allowed=(1,3)),
        **{f:score(models,x,allowed=(i,)) for i,f in enumerate(FEATURES)},
    })
    return main
