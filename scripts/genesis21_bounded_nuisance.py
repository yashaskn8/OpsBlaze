"""Opt-in bounded controlled-experiment reasoning; no I/O, authentication or causal certification."""
from dataclasses import dataclass

from .genesis19_enterprise_route import bounded_route_origins


@dataclass(frozen=True)
class ControlledPair:
    scope: str
    block: str
    site: str
    target_id: str
    sham_id: str
    restore_difference: int
    sham_difference: int


@dataclass(frozen=True)
class NuisanceProjection:
    status: str
    forced: tuple[str, ...] = ()
    possible: tuple[str, ...] = ()
    absent: tuple[str, ...] = ()
    states_examined: int = 0


def _integer(x, low, high):
    return type(x) is int and low <= x <= high


def _name(x):
    return type(x) is str and 0 < len(x) <= 128 and bool(x.strip())


def _names(items, lo, hi):
    return (type(items) is tuple and lo <= len(items) <= hi
            and all(_name(x) for x in items) and len(set(items)) == len(items))


def project_local_effects(sites, blocks, readings, *, scope, loadings, effect_floor, drift_limit,
                          mismatch_limit, local_error, sham_error, grounded, exact=True, state_limit=50000):
    """Project all allowable persistent local additive effects, not arbitrary fault causes.

    In block b: restore_difference[s,b] = theta[s] + loading[s]*g[b] + e[s,b],
    sham_difference[s,b] = loading[s]*h[b] + v[s,b]. The integer common factors
    satisfy abs(g),abs(h)<=drift_limit and abs(g-h)<=mismatch_limit. Error bounds
    include local cointervention and measurement difference; theta is constant,
    zero or at least effect_floor in absolute value. These are *assumptions*
    established outside this function, never inferred from a good fit.
    exact=False is a conservative envelope ablation that forgets cross-site
    coupling rather than pretending it does not exist.
    """
    if type(grounded) is not bool or type(exact) is not bool:
        raise ValueError("require explicit assumption review")
    if not grounded or any(x is None for x in (drift_limit, mismatch_limit, local_error, sham_error)):
        return NuisanceProjection("unsupported_model_or_bounds")
    if (not _name(scope) or not _names(sites,1,16) or not _names(blocks,2,16)
            or type(loadings) is not tuple or len(loadings)!=len(sites)
            or not all(_integer(x,-32,32) for x in loadings)
            or not _integer(effect_floor,1,10**6) or not _integer(state_limit,1,50000)
            or not _integer(drift_limit,0,128) or not _integer(mismatch_limit,0,256)
            or not _integer(local_error,0,10**6) or not _integer(sham_error,0,10**6)
            or type(readings) is not tuple or len(readings)>len(sites)*len(blocks)):
        raise ValueError("outside controlled identification profile")
    valid={(s,b) for s in sites for b in blocks}
    observed={}
    ids=set()
    for row in readings:
        if (type(row) is not ControlledPair or row.scope != scope
                or (row.site,row.block) not in valid or (row.site,row.block) in observed
                or not _name(row.target_id) or not _name(row.sham_id) or row.target_id==row.sham_id
                or row.target_id in ids or row.sham_id in ids
                or not _integer(row.restore_difference,-10**9,10**9)
                or not _integer(row.sham_difference,-10**9,10**9)):
            raise ValueError("inconsistent scope or reused/invalid reading")
        ids.update((row.target_id,row.sham_id))
        observed[row.site,row.block]=row
    if observed.keys()!=valid:
        return NuisanceProjection("incomplete_panel")

    def domain(lo,hi):
        zero=lo<=0<=hi
        effect=lo<=-effect_floor or hi>=effect_floor
        return zero,effect

    states={tuple((-10**12,10**12) for _ in sites)}
    visits=0
    for b in blocks:
        rows=tuple(observed[s,b] for s in sites)
        h_values=[h for h in range(-drift_limit,drift_limit+1)
                  if all(abs(row.sham_difference-a*h)<=sham_error
                         for row,a in zip(rows,loadings,strict=True))]
        if not h_values:
            return NuisanceProjection("inconsistent_sham_model",states_examined=visits)
        # Sham feasible h values form a contiguous integer interval. Any g within
        # mismatch allowance of this interval has at least one compatible h.
        g_lo=max(-drift_limit,h_values[0]-mismatch_limit)
        g_hi=min(drift_limit,h_values[-1]+mismatch_limit)
        candidates=[tuple((row.restore_difference-a*g-local_error,
                           row.restore_difference-a*g+local_error)
                          for row,a in zip(rows,loadings,strict=True))
                    for g in range(g_lo,g_hi+1)]
        if not exact:
            # Orthogonal ablation: each site may choose its own factor, so this is
            # a superset of the exact feasible effects, never a tighter conclusion.
            candidates=[tuple((min(c[i][0] for c in candidates),max(c[i][1] for c in candidates)) for i in range(len(sites)))]
        next_states=set()
        for previous in states:
            for candidate in candidates:
                visits+=1
                if visits>state_limit:
                    return NuisanceProjection("search_incomplete",states_examined=visits)
                box=tuple((max(lo,l),min(hi,h)) for (lo,hi),(l,h) in zip(previous,candidate,strict=True))
                if all(lo<=hi and any(domain(lo,hi)) for lo,hi in box):
                    next_states.add(box)
        if not next_states:
            return NuisanceProjection("inconsistent_effect_model",states_examined=visits)
        states=next_states
    forced=[]; possible=[]; absent=[]
    for i,s in enumerate(sites):
        zero=any(domain(*box[i])[0] for box in states)
        effect=any(domain(*box[i])[1] for box in states)
        if effect: possible.append(s)
        if not zero: forced.append(s)
        if not effect: absent.append(s)
    status="conditional_local_support" if forced==possible else "partially_identified"
    return NuisanceProjection(status,tuple(forced),tuple(possible),tuple(absent),visits)


@dataclass(frozen=True)
class ScopedPathRead:
    scope: str
    epoch: str
    read_id: str
    path: tuple[int, ...]
    lower: int
    upper: int
    # Independently grounded interval for additive deviation from common drift;
    # None means only a supplied global bound is known.
    drift_reference: tuple[int,int] | None = None


def robust_paths(readings, *, scope, epoch, drift_slack, reference_grounded, **options):
    """A measurement-envelope guard for additive routes with per-read bounded drift.
    Interval input already includes sensor noise. Reference intervals concern the
    deviation only (not common drift); reference acquisition is not cost-free.
    Unknown drift/unverified calibration refuses classification. IDs check only
    consistency within the submitted panel, not authenticity or freshness.
    """
    if not reference_grounded or drift_slack is None:
        return None
    if (type(reference_grounded) is not bool or not _name(scope) or not _name(epoch)
            or not _integer(drift_slack,0,1024) or type(readings) is not tuple or not 1<=len(readings)<=256):
        raise ValueError("malformed scoped route panel")
    routes=[]; lower=[]; upper=[]; seen=set()
    for r in readings:
        if (type(r) is not ScopedPathRead or r.scope!=scope or r.epoch!=epoch
                or not _name(r.read_id) or r.read_id in seen
                or not _integer(r.lower,-10**9,10**9) or not _integer(r.upper,-10**9,10**9) or r.lower>r.upper):
            raise ValueError("mixed scope, epoch, reused id or invalid interval")
        seen.add(r.read_id)
        a,z=-drift_slack,drift_slack
        if r.drift_reference is not None:
            if (type(r.drift_reference) is not tuple or len(r.drift_reference)!=2
                    or not all(_integer(x,a,z) for x in r.drift_reference) or r.drift_reference[0]>r.drift_reference[1]):
                raise ValueError("invalid reference envelope")
            a,z=r.drift_reference
        routes.append(r.path)
        lower.append(r.lower-z)
        upper.append(r.upper-a)
    return bounded_route_origins(tuple(routes),tuple(lower),tuple(upper),**options)
