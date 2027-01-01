from paths import BASE, OUTPUT, HERE, rss_kib
import random, json, hashlib, itertools, time, statistics
from audit_core import load
from pathlib import Path

p = BASE / "scripts/genesis19_enterprise_route.py"
h = hashlib.sha256(p.read_bytes()).hexdigest()
assert h == "f6fc3074961eb520c03ffb9145090e5f4386248646ad117b017f513dbe589a1b"
m = load("routecand", p)
s = 7193824
r = random.Random(s)
rows = []
stats = dict(
    total=0,
    exact_sets=0,
    total_supports=0,
    singletons=0,
    true_generating_support_contained=0,
    full_budget=0,
    atomic_incomplete=0,
)
lat = []
st = time.process_time()
for n in range(120):
    d = r.randrange(2, 7)
    num = r.randrange(2, 9)
    mat = [[r.randrange(2) for _ in range(d)] for _ in range(num)]
    vals = [r.choice([0, 0, 1, 2, 3]) for j in range(d)]
    keep = set(r.sample(range(d), r.randrange(3)))
    vals = [v if j in keep else 0 for j, v in enumerate(vals)]
    off = r.randrange(3)
    Y = [off + sum(u * v for u, v in zip(a, vals)) for a in mat]
    L = [v - r.choice([0, 0, 1]) for v in Y]
    U = [v + r.choice([0, 0, 1]) for v in Y]
    rows.append((mat, L, U))
    # Reference explicitly enumerates complete coefficient grids (not the candidate's elimination).
    possible = set()
    for vec in itertools.product(range(4), repeat=d):
        support = tuple(i for i, v in enumerate(vec) if v)
        if len(support) > 2:
            continue
        for drift in range(3):
            if all(
                lo <= drift + sum(x * b for x, b in zip(a, vec)) <= hi
                for a, lo, hi in zip(mat, L, U)
            ):
                possible.add(support)
                break
    count = 1 + d + d * (d - 1) // 2
    t = time.perf_counter()
    o = m.bounded_route_origins(mat, L, U, maximum_effect=3, intercept_limit=2)
    lat.append((time.perf_counter() - t) * 1000)
    assert not set(o.possible_supports).symmetric_difference(possible)
    stats["total"] += 1
    stats["exact_sets"] += set(o.possible_supports) == possible
    stats["total_supports"] += len(possible)
    stats["singletons"] += len(possible) == 1
    stats["true_generating_support_contained"] += (
        tuple(i for i, v in enumerate(vals) if v) in o.possible_supports
    )
    stats["full_budget"] += o.hypotheses_examined == count
    partial = m.bounded_route_origins(
        mat, L, U, maximum_effect=3, intercept_limit=2, hypothesis_budget=count - 1
    )
    stats["atomic_incomplete"] += (
        partial.status == "incomplete"
        and partial.hypotheses_examined == 0
        and not partial.possible_supports
    )
assert (
    hashlib.sha256(json.dumps(rows).encode()).hexdigest()
    == "1a392f47d087e09710e108612a0aebe59a9b0d4d349b2d25e48af574eed79d31"
)
alias = m.bounded_route_origins(
    [[1, 1], [0, 0]], [3, 0], [3, 0], maximum_effect=3, intercept_limit=0
)
assert set(alias.possible_supports) == {(0,), (1,), (0, 1)}
ins = m.bounded_route_origins([[0, 0], [0, 0]], [0, 1], [0, 1], intercept_limit=8)
assert ins.status == "inconsistent" and not ins.possible_supports
mix = m.bounded_route_origins(
    [[1, 0], [0, 1], [0, 0]], [2, 1, 0], [2, 1, 0], intercept_limit=0
)
assert set(mix.possible_supports) == {(0, 1)}
print(
    json.dumps(
        dict(
            candidate_sha=h,
            results=stats,
            postfreeze_controls=dict(
                inconsistent="withheld",
                alias="three possible explanations",
                joint="unique simultaneous pair",
            ),
            latency_ms=[statistics.median(lat), sorted(lat)[113], sorted(lat)[118]],
            all_work_cpu_s=time.process_time() - st,
            maxrss_kib=rss_kib(),
            scope="Synthetic integer interval systems, not authentic placement or fault detection.",
        ),
        indent=2,
    )
)
