"""Research-only graph ranking via competing colored-disturbance spectra.

No observed association identifies the direct effect in general. The returned
triples are hypotheses under a linear, stationary, feed-forward response and
one delayed independent AR(1) factor per studied pair, not causal certificates.
"""
import numpy as np
from scipy.optimize import minimize

from scripts.genesis18_innovation import innovations


def _residual(a, cov):
    if cov.shape[1]:
        a = a - cov @ np.linalg.lstsq(cov, a, rcond=None)[0]
    return a - a.mean(axis=0)


def _fit(y, d, phase, direct, shared):
    # Columns of y are source and destination; d is lagged source on
    # destination rows, adjusted for the same other incoming regressors as y.
    n = len(y)
    freq = np.fft.rfftfreq(n)[1:]
    cos = np.cos(2 * np.pi * freq)
    # Multiplicity of positive frequencies in the full real-valued series.
    weights = np.full(len(freq), 2.0)
    if n % 2 == 0:
        weights[-1] = 1.0
    du, dv = (np.fft.rfft(y, axis=0)[1:] / np.sqrt(n)).T
    dx = np.fft.rfft(d, axis=0)[1:] / np.sqrt(n)
    ph = np.exp(2j * np.pi * freq * phase)
    # S_uv denotes U * conj(V), positive phase when the latent input to V lags.
    hu = abs(du) ** 2
    p = d.shape[1] if direct else 0
    epsilon = 1e-10

    def obj(theta):
        a, b, va, vb = theta[:4]
        Da, Db = 1 + a*a - 2*a*cos, 1 + b*b - 2*b*cos
        A, B = va/Da, vb/Db
        C = np.zeros_like(ph)
        if shared:
            h, f, g = theta[4:7]
            Dh = 1 + h*h - 2*h*cos
            H = 1/Dh
            A = A + f*f*H
            B = B + g*g*H
            C = f*g*H*ph
        vv = dv - dx @ theta[-p:] if p else dv
        hv = abs(vv)**2
        hc = du * vv.conj()
        det = np.maximum(A*B - abs(C)**2, epsilon)
        inv = 1/det
        q = (B*hu + A*hv - 2*(C.conj()*hc).real)*inv
        loss = weights @ (np.log(det)+q)
        s = weights*inv
        GA = s*(B*(1-q)+hv)
        GB = s*(A*(1-q)+hu)
        GC = -2*s*(C*(1-q)+hc)
        grad = [GA @ (2*va*(cos-a)/Da**2), GB @ (2*vb*(cos-b)/Db**2),
                GA @ (1/Da), GB @ (1/Db)]
        if shared:
            cross = (GC.conj()*ph).real
            grad.extend([(GA*f*f + GB*g*g + cross*f*g) @ (2*(cos-h)*H**2),
                         (2*f*GA + g*cross) @ H, (2*g*GB + f*cross) @ H])
        if p:
            r = (A*vv - C.conj()*du) * s
            grad.extend(-2*(dx.conj().T @ r).real)
        return loss/n, np.asarray(grad)/n

    beta = np.linalg.lstsq(d, y[:,1], rcond=None)[0] if p else np.array([])
    r = y.copy()
    if p:
        r[:,1] -= d @ beta
    ar = np.clip(np.sum(r[1:]*r[:-1],axis=0) / np.maximum((r[:-1]**2).sum(axis=0),epsilon),-.9,.9)
    var = np.maximum(np.var(r[1:]-r[:-1]*ar,axis=0),.03)
    bc = [(-.95,.95)]*2 + [(.005,10.)]*2
    starts = [list(ar) + list(var)]
    if shared:
        # The sign and alignment are selected from data, never from a known graph.
        i = np.arange(max(0,phase),min(n,n+phase))
        cov = float(np.mean(r[i-phase,0] * r[i,1]))
        size = max(.13, min(.9, np.sqrt(abs(cov))))
        starts = [list(ar) + list(np.maximum(.08,var-.4*size**2)) +
                  [h,size,np.copysign(size,cov)] for h in (-.45,.45)]
        bc += [(-.95,.95),(.001,4.),(-4.,4.)]
    best = float('inf')
    for start in starts:
        out = minimize(obj,[*start,*beta],jac=True,method='L-BFGS-B',
                       bounds=bc+[(-4.,4.)]*p,
                       options={'maxiter':90,'ftol':1e-8})
        if out.success and np.isfinite(out.fun):
            best = min(best, n*out.fun+len(out.x)*np.log(n))
    return best


def _pair(x, u, v, edges, order):
    n = len(x)
    t = np.arange(2*order,n)
    channels = []
    for node, other in ((u,v),(v,u)):
        c = [(i,k) for i,j,k in sorted(edges) if j==node and i!=other]
        cov = np.column_stack([x[t-k,i] for i,k in c]) if c else np.empty((len(t),0))
        lags = [k for i,j,k in sorted(edges) if i==other and j==node]
        lagcols = np.column_stack([x[t-k,other] for k in lags]) if lags else np.empty((len(t),0))
        z = _residual(np.column_stack([x[t,node],lagcols]),cov)
        channels.append((z,lags))
    raw = np.column_stack([z[:,0] for z,_ in channels])
    phases = np.arange(-order,order+1)
    # Fixed n-2*order rows for every candidate latent delay.
    ii = np.arange(order,len(t)-order)
    phase = int(phases[np.argmax([abs(raw[ii-p,0]@raw[ii,1]) for p in phases])])
    scores = []
    empty = np.empty((len(t),0))
    for shared in (False,True):
        scores.append((_fit(raw,empty,phase,False,shared),frozenset()))
    for j, (z, lags) in enumerate(channels):
        if not lags:
            continue
        direct = frozenset(((v,u,k) if j==0 else (u,v,k)) for k in lags)
        y = raw[:,::-1] if j==0 else raw
        s = -phase if j==0 else phase
        for shared in (False,True):
            scores.append((_fit(y,z[:,1:],s,True,shared),direct))
    valid = [(cost,arcs) for cost,arcs in scores if np.isfinite(cost)]
    if not valid:
        return {e for e in edges if {e[0],e[1]}=={u,v}}
    return min(valid, key=lambda item:item[0])[1]


def infer(x, order=6):
    """Return only a research graph ranking (never a certified edge set)."""
    a = np.asarray(x,dtype=float)
    if a.ndim!=2 or not 1<=order<=16:
        raise ValueError("expected time by channel matrix and order 1..16")
    base = innovations(a,order=order)
    if len(a)<max(160,12*order) or not np.isfinite(a).all() or not base:
        return base
    scale = a.std(axis=0)
    x = (a-a.mean(axis=0))/np.where(scale>1e-12,scale,1.)
    result = set()
    for u,v in sorted({tuple(sorted((u,v))) for u,v,k in base}):
        result.update(_pair(x,u,v,base,order))
    return result
