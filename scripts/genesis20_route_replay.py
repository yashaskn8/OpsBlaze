"""Paired exposed replay. No origin label enters selection; both arms consume identical bins."""
from collections import Counter
from itertools import combinations
import argparse
import json

from .genesis19_enterprise_route import bounded_route_origins
from .genesis19_route_acquisition import choose_path
from .genesis19_route_lab import cases
from .genesis20_joint_routes import choose_joint_path


def rollout(case, policy):
    origin, err, routes, lo, hi, menu, recorded, _ = case
    attempts = spent = 0
    opts = dict(minimum_effect=1, maximum_effect=3, max_faults=2, intercept_limit=2, hypothesis_budget=64)
    while attempts < 2:
        avail = tuple(p for p in menu if p.cost <= 4 - spent)
        if not avail:
            break
        opts2 = dict(reads=2-attempts, budget=4-spent, basis="sim/fixed/ticks", menu_basis="sim/fixed/ticks",
                     measurement_error=err, **opts)
        if policy in ("joint", "marginal"):
            fn = choose_joint_path if policy == "joint" else choose_path
            q = fn(routes, lo, hi, avail, **opts2)
            if q.status != "model_conditional":
                break
            key = q.next_probe if policy == "joint" else q.recommendation.next_probe
            if key is None:
                break
            p = next(p for p in avail if p.key == key)
        else:
            p = avail[0]
        attempts += 1
        spent += p.cost
        menu = tuple(x for x in menu if x.key != p.key)
        y = recorded[p.key]
        a = max((c+1 for c in p.cuts if c < y), default=-err)
        b = min((c for c in p.cuts if c >= y), default=8+err)
        routes, lo, hi = (*routes,p.path), (*lo,a-err), (*hi,b+err)
    r = bounded_route_origins(routes, lo, hi, **opts)
    return len(r.possible_supports), origin in r.possible_supports, attempts, spent


def evaluate(seed):
    total = Counter()
    for case in cases(seed):
        states = []
        for policy in ("marginal", "joint"):
            size, true_survives, reads, cost = rollout(case, policy)
            exact = size == 1 and true_survives
            total[f"{policy}_correct"] += exact
            total[f"{policy}_wrong"] += size == 1 and not true_survives
            total[f"{policy}_lost_truth"] += not true_survives
            total[f"{policy}_reads"] += reads
            total[f"{policy}_cost"] += cost
            states.append(exact)
        # Hindsight bound only: may choose which affordable pair after seeing all outcomes.
        opts = dict(minimum_effect=1, maximum_effect=3, max_faults=2, intercept_limit=2, hypothesis_budget=64)
        origin, err, routes, lo, hi, menu, recorded, _ = case
        def identifiable(subset, routes=routes, lo=lo, hi=hi, recorded=recorded, err=err, opts=opts, origin=origin):
            paths, lows, highs = list(routes), list(lo), list(hi)
            for p in subset:
                y = recorded[p.key]
                paths.append(p.path)
                lows.append(max((c+1 for c in p.cuts if c<y), default=-err)-err)
                highs.append(min((c for c in p.cuts if c>=y), default=8+err)+err)
            return bounded_route_origins(paths, lows, highs, **opts).possible_supports == (origin,)
        total["hindsight_upper_correct"] += any(identifiable(s) for k in range(3) for s in combinations(menu,k)
                                                if sum(p.cost for p in s)<=4)
        total["wins"] += int(states == [False, True])
        total["losses"] += int(states == [True, False])
        total["n"] += 1
    return total


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("seed", type=int, nargs="*", default=[191304])
    seeds = parser.parse_args().seed
    print(json.dumps({s:evaluate(s) for s in seeds}, sort_keys=True))
