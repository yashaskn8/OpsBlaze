from paths import BASE, OUTPUT, HERE, rss_kib
import random, json, hashlib, time, itertools, statistics, sys
from pathlib import Path

p = BASE / "scripts/genesis19_route_acquisition.py"
h = hashlib.sha256(p.read_bytes()).hexdigest()
assert h == "c6a6587d13a99ecfb65d0ebb71979f1d0a97a3a3ee957f27c06f67da40512b03"
sys.path.insert(0, str(p.parents[1]))
from scripts.genesis19_route_acquisition import choose_path, PathRead

r = random.Random(775491541)
count = dict(
    menus=0,
    possibility_sets=0,
    marginal_bins=0,
    outage_conditional_labels=0,
    charged_without_elimination=0,
    budget_refusals=0,
    scope_refusals=0,
    inconsistent=0,
)
lat = []
digest = hashlib.sha256()
for i in range(48):
    d = r.randrange(2, 5)
    A = [[r.randrange(2) for j in range(d)] for k in range(r.randrange(2, 7))]
    levels = [0] * d
    for j in r.sample(range(d), r.randrange(3)):
        levels[j] = r.choice([1, 2, 3])
    bias = r.randrange(3)
    y = [bias + sum(u * v for u, v in zip(a, levels)) for a in A]
    L = [v - r.randrange(2) for v in y]
    U = [v + r.randrange(2) for v in y]
    error = r.randrange(2)
    lo = -error
    hi = 2 + min(2, d) * 3 + error
    menu = tuple(
        PathRead(
            str(j),
            r.randint(1, 2),
            tuple(r.randrange(2) for _ in range(d)),
            tuple(sorted(r.sample(list(range(lo, hi)), r.randint(1, 4)))),
        )
        for j in range(r.randrange(1, 4))
    )
    opts = dict(
        minimum_effect=1,
        maximum_effect=3,
        intercept_limit=2,
        max_faults=2,
        measurement_error=error,
        hypothesis_budget=32,
        reads=2,
        budget=3,
        basis="frozen",
        menu_basis="frozen",
    )
    digest.update(
        json.dumps([A, L, U, [q.__dict__ for q in menu], opts], sort_keys=True).encode()
    )
    start = time.perf_counter()
    result = choose_path(A, L, U, menu, **opts)
    lat.append((time.perf_counter() - start) * 1000)
    assert result.status == "model_conditional"
    feasible = {}
    for vec in itertools.product(range(4), repeat=d):
        support = tuple(j for j, v in enumerate(vec) if v)
        if len(support) > 2:
            continue
        for off in range(3):
            if all(
                ll <= off + sum(u * v for u, v in zip(a, vec)) <= uu
                for a, ll, uu in zip(A, L, U)
            ):
                feasible.setdefault(support, []).append((vec, off))
    assert set(result.feasible) == set(feasible)
    count["possibility_sets"] += 1
    for k, pr in enumerate(menu):
        for j, s in enumerate(result.feasible):
            bins = list(zip([lo, *[c + 1 for c in pr.cuts]], [*pr.cuts, hi]))
            expected = set()
            for vec, off in feasible[s]:
                estimate = off + sum(u * v for u, v in zip(pr.path, vec))
                for t in range(estimate - error, estimate + error + 1):
                    for a, b in bins:
                        if a <= t <= b:
                            expected.add(f"{a}:{b}")
            assert set(result.probes[k].supports[j]) == expected
            count["marginal_bins"] += 1
    if result.recommendation.next_probe:
        from scripts.genesis19_acquisition import plan

        q = next(k for k in menu if k.key == result.recommendation.next_probe)
        failed = plan(
            tuple(map(str, result.feasible)),
            result.probes,
            reads=2,
            budget=3,
            history=((q.key, None),),
        )
        assert failed.spent == q.cost and len(failed.survivors) == len(result.feasible)
        count["charged_without_elimination"] += 1
    guard = choose_path(A, L, U, menu, **(opts | {"hypothesis_budget": 0}))
    assert (
        guard.status == "incomplete"
        and not guard.probes
        and guard.recommendation is None
    )
    count["budget_refusals"] += 1
    try:
        choose_path(A, L, U, menu, **(opts | {"menu_basis": "different"}))
    except ValueError:
        count["scope_refusals"] += 1
    else:
        raise AssertionError("accepted out-of-scope")
    bad = choose_path([[0] * d], [20], [21], menu, **opts)
    assert bad.status == "inconsistent" and bad.recommendation is None
    count["inconsistent"] += 1
    count["menus"] += 1
print(
    json.dumps(
        dict(
            sha256=h,
            fixtures=digest.hexdigest(),
            counts=count,
            latency_ms=[statistics.median(lat), sorted(lat)[45], max(lat)],
            scope="Supplied finite path and error model, marginal prospective read supports with common nuisance parameters. Refit actual reads jointly. No service diagnosis or operational auth.",
        ),
        indent=2,
    )
)
