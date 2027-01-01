from paths import BASE, OUTPUT, HERE, rss_kib
import sys, hashlib, json, time
from pathlib import Path
from fractions import Fraction
from functools import lru_cache
from audit_core import load
from data.freeze import acq
from data.outage_cases import outages
import numpy as np

v1 = HERE / "archive/first_planner.py"
v2 = BASE / "scripts/genesis19_acquisition.py"
h = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
assert (
    h(v1) == "01ee20bcddddc1937379110bb23e19a75b439d34b314aaad4eca781fa77d827c"
    and h(v2) == "c52f02fd2d1e6f3571227402dddaf237190a7cc24d868e8b970b247c3ec70e05"
)
m = load("w4out", v2)
old = load("w4old", v1)


def encode(mod, p):
    return tuple(mod.Probe(k, c, tuple(frozenset(x) for x in z)) for k, c, z in p)


compat = 0
for y, p, b, r in acq():
    a = old.plan(tuple(y), encode(old, p), budget=b, reads=r)
    c = m.plan(tuple(y), encode(m, p), budget=b, reads=r)
    assert a.__dict__ == c.__dict__
    compat += 1
counts = dict(
    n=0,
    exact_bounds=0,
    realized_bound_correct=0,
    better_worst_than_default=0,
    guaranteed_default=0,
    guaranteed_candidate=0,
    worse_worst_than_default=0,
    reachable_states=0,
    false_labels=0,
)
lat = []
for y, p, b, r, outages_left in outages():
    y = tuple(y)
    ps = encode(m, p)
    ids = tuple(range(len(y)))
    avail = tuple(range(len(ps)))

    def groups(q, worlds):
        return {
            v: tuple(i for i in worlds if v in q.supports[i])
            for v in sorted({v for i in worlds for v in q.supports[i]})
        }

    @lru_cache(None)
    def optimal(worlds, todo, bd, rn, oc):
        result = len({y[i] for i in worlds})
        if rn <= 0 or result < 2:
            return result
        for a in todo:
            q = ps[a]
            if q.cost <= bd:
                rem = tuple(k for k in todo if k != a)
                kids = [
                    optimal(w, rem, bd - q.cost, rn - 1, oc)
                    for w in groups(q, worlds).values()
                ]
                if oc > 0:
                    kids.append(optimal(worlds, rem, bd - q.cost, rn - 1, oc - 1))
                result = min(result, max(kids))
        return result

    def actual(hist, live, oc, aware):
        z = m.plan(
            y,
            ps,
            budget=b,
            reads=r,
            history=hist,
            additional_outages=oc if aware else 0,
        )
        assert tuple(z.survivors) == live
        counts["reachable_states"] += 1
        if z.label is not None and (
            len({y[i] for i in live}) != 1 or any(z.label != y[i] for i in live)
        ):
            counts["false_labels"] += 1
        if z.next_probe is None:
            return len({y[i] for i in live})
        a = next(q for q in ps if q.key == z.next_probe)
        res = [
            actual(hist + ((a.key, v),), w, oc, aware)
            for v, w in groups(a, live).items()
        ]
        if oc:
            res.append(actual(hist + ((a.key, None),), live, oc - 1, aware))
        return max(res)

    t = time.perf_counter()
    zz = m.plan(y, ps, budget=b, reads=r, additional_outages=outages_left)
    lat.append(1000 * (time.perf_counter() - t))
    o = optimal(ids, avail, b, r, outages_left)
    va = actual((), ids, outages_left, True)
    vb = actual((), ids, outages_left, False)
    counts["n"] += 1
    counts["exact_bounds"] += zz.worst_labels == o
    counts["realized_bound_correct"] += va == o
    counts["better_worst_than_default"] += va < vb
    counts["worse_worst_than_default"] += va > vb
    counts["guaranteed_default"] += vb == 1
    counts["guaranteed_candidate"] += va == 1
print(
    json.dumps(
        dict(
            sha256=h(v2),
            default_protocol_compatibility=compat,
            results=counts,
            candidate_latency_ms=list(np.percentile(lat, [50, 95, 99])),
        ),
        indent=2,
    )
)
