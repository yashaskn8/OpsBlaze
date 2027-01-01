from paths import BASE, OUTPUT, HERE, rss_kib
import json, hashlib, sys, itertools, math, time, statistics
from collections import defaultdict
from fractions import Fraction
from pathlib import Path
import numpy as np
from audit_core import load
from data.freeze import acq, witnessed, root
from statistics import NormalDist

C = NormalDist().inv_cdf(0.995)


def baseline(x, y, z):
    # Just-identified sandwich Wald using instrument z. Same predetermined lag, support and units.
    # This is not robust to weak identification, hence no-input guard is separately scored.
    x = x - x.mean()
    y = y - y.mean()
    z = z - z.mean()
    if not (np.isfinite(x).all() and np.isfinite(y).all() and np.isfinite(z).all()):
        return (None, None, None)
    n = len(x)
    cov = float(np.mean(x * z))
    if abs(cov) < 1e-10:
        return (None, None, None)
    beta = float(np.mean(y * z) / cov)
    e = (y - beta * x) * z
    e -= e.mean()
    b = int(n ** (1 / 3))
    w = float(e @ e)
    for k in range(1, b + 1):
        w += 2 * (1 - k / (b + 1)) * (e[k:] @ e[:-k])
    h = C * math.sqrt(max(w, 0)) / (n * abs(cov))
    return beta, beta - h, beta + h


def decision(iv, margin=0.15):
    b, l, h = iv
    if b is None:
        return "unresolved"
    if l > margin:
        return "conditional_material_positive"
    if h < -margin:
        return "conditional_material_negative"
    if -margin <= l and h <= margin:
        return "conditional_within_margin"
    return "unresolved"


def run_w1():
    p = BASE / "scripts/genesis19_instrument.py"
    sha = hashlib.sha256(p.read_bytes()).hexdigest()
    assert sha == "006de3725de586c3bad28bec6c5b4631e7df5744443acbe0bac0b316f5373f98"
    m = load("w1cand", p)
    contract = m.InstrumentContract(
        "W6-randomized-encouragement",
        "W6-controlled-source",
        1,
        1,
        True,
        True,
        True,
        True,
        True,
    )
    counts = defaultdict(
        lambda: defaultdict(
            lambda: dict(
                n=0, right=0, wrong=0, abstain=0, coverage=0, certified=0, ae=[]
            )
        )
    )
    times = []
    cpu = time.process_time()
    for f, i, M, true, c in witnessed():
        x = M[:-1, 0]
        y = M[1:, 1]
        z = M[:-1, 2]
        eligible = f != "equivalence"
        ytrue = (
            "conditional_material_positive"
            if true > 0.15
            else "conditional_material_negative"
            if true < -0.15
            else "conditional_within_margin"
        )
        t = time.perf_counter()
        r = m.assess_edge(
            x,
            y,
            instrument=z if eligible else None,
            contract=contract if eligible else None,
        )
        times.append((time.perf_counter() - t) * 1000)
        assert not r["certified"]
        ols = baseline(x, y, x) if eligible else (None, None, None)
        iv = baseline(x, y, z) if eligible else (None, None, None)
        for name, status, point, interval, cert in [
            ("ols", decision(ols), ols[0], [[ols[1], ols[2]]], False),
            ("same_evidence_wald", decision(iv), iv[0], [[iv[1], iv[2]]], False),
            (
                "candidate",
                r["status"],
                r.get("conditional_point"),
                r["effect_set"],
                r["certified"],
            ),
        ]:
            cc = counts[f][name]
            cc["n"] += 1
            cc["certified"] += cert
            if status == "unresolved":
                cc["abstain"] += 1
            elif eligible and status == ytrue:
                cc["right"] += 1
            else:
                cc["wrong"] += 1
            if eligible:
                cc["coverage"] += any(
                    (lo is None or lo <= true) and (hi is None or true <= hi)
                    for lo, hi in interval
                )
                if point is not None:
                    cc["ae"].append(abs(float(point) - true))
    for v in counts.values():
        for v2 in v.values():
            errs = v2.pop("ae")
            v2["mae"] = float(np.mean(errs)) if errs else None
    return {
        "artifact_sha": sha,
        "by_family": counts,
        "runtime_process_s_all_comparators": time.process_time() - cpu,
        "latency_ms_candidate": list(np.percentile(times, [50, 95, 99])),
        "maxrss_kib_process": rss_kib(),
        "notes": "Same-evidence regular Wald and AR point estimator coincide here; no full graph, no independent external evidence. Coverage only for identified 80 systems. Equivalent panel has no observed valid instrument or causal target; no definitive direct claim permitted.",
    }


def run_w4():
    p = HERE / "archive/first_planner.py"
    sha = hashlib.sha256(p.read_bytes()).hexdigest()
    assert sha == "01ee20bcddddc1937379110bb23e19a75b439d34b314aaad4eca781fa77d827c"
    m = load("w4cand", p)
    counts = dict(
        systems=0,
        optimal_worst=0,
        conditional_labels_wrong=0,
        history_nodes=0,
        cost_mismatch=0,
        survivors_mismatch=0,
        unsupported_status=0,
        unavailable_checks=0,
        contradiction_checks=0,
        malformed_checks=0,
        unsupported_zero_budget=0,
        exact_certifiable=0,
        greedy_certifiable=0,
        better_than_greedy=0,
        worse_than_greedy=0,
    )

    def oracle(labels, probes, live, todo, reads, money, mode):
        base = len(set(labels[i] for i in live))
        if reads == 0 or base < 2:
            return base

        def children(p):
            return [
                frozenset(i for i in live if v in probes[p][2][i])
                for v in set.union(*(set(probes[p][2][i]) for i in live))
            ]

        afford = [p for p in todo if probes[p][1] <= money]
        if not afford:
            return base
        if mode == "greedy":

            def metric(p):
                kids = children(p)
                ds = [len({labels[i] for i in g}) for g in kids]
                return max(ds), Fraction(sum(ds), len(ds)), probes[p][1], probes[p][0]

            afford = [min(afford, key=metric)]
        return min(
            [base]
            + [
                max(
                    oracle(
                        labels,
                        probes,
                        g,
                        todo - {p},
                        reads - 1,
                        money - probes[p][1],
                        mode,
                    )
                    for g in children(p)
                )
                for p in afford
            ]
        )

    st = time.process_time()
    lat = []
    for labels, probes, budget, reads in acq():
        labels = tuple(labels)
        rp = tuple(
            m.Probe(k, c, tuple(frozenset(x) for x in sup)) for k, c, sup in probes
        )
        n = len(labels)
        todos = set(range(len(probes)))
        allw = frozenset(range(n))
        counts["systems"] += 1
        minimax = oracle(labels, probes, allw, todos, reads, budget, "full")
        greedy = oracle(labels, probes, allw, todos, reads, budget, "greedy")
        counts["exact_certifiable"] += minimax == 1
        counts["greedy_certifiable"] += greedy == 1
        counts["better_than_greedy"] += minimax < greedy
        counts["worse_than_greedy"] += minimax > greedy
        t = time.perf_counter()
        ans = m.plan(labels, rp, reads=reads, budget=budget)
        lat.append((time.perf_counter() - t) * 1000)
        counts["optimal_worst"] += ans.worst_labels == minimax

        def check(hist, live, used, money):
            ans = m.plan(labels, rp, reads=reads, budget=budget, history=tuple(hist))
            counts["history_nodes"] += 1
            counts["cost_mismatch"] += ans.spent != money or ans.reads_used != len(hist)
            counts["survivors_mismatch"] += set(ans.survivors) != live
            possible = {labels[i] for i in live}
            if ans.status == "CONDITIONAL":
                counts["conditional_labels_wrong"] += possible != {ans.label}
            if len(possible) > 1 and ans.label is not None:
                counts["unsupported_status"] += 1
            if ans.next_probe:
                idx = next(k for k in range(len(rp)) if rp[k].key == ans.next_probe)
                p = rp[idx]
                assert (
                    idx not in used and p.cost + money <= budget and len(hist) < reads
                )
                outs = {v for i in live for v in p.supports[i]}
                for v in outs:
                    check(
                        [*hist, (p.key, v)],
                        {i for i in live if v in p.supports[i]},
                        used | {idx},
                        money + p.cost,
                    )
                missing = m.plan(
                    labels,
                    rp,
                    reads=reads,
                    budget=budget,
                    history=tuple([*hist, (p.key, None)]),
                )
                counts["unavailable_checks"] += 1
                assert (
                    set(missing.survivors) == live and missing.spent == money + p.cost
                )
                bad = m.plan(
                    labels,
                    rp,
                    reads=reads,
                    budget=budget,
                    history=tuple([*hist, (p.key, "never-a-valid-token")]),
                )
                counts["contradiction_checks"] += 1
                assert (
                    bad.status == "CONTRADICTORY"
                    and not bad.survivors
                    and bad.label is None
                )

        check([], set(allw), set(), 0)
        for kw in [
            dict(budget=-1, reads=reads),
            dict(budget=budget, reads=-1),
            dict(budget=0, reads=1, history=((rp[0].key, None),)),
            dict(budget=budget, reads=1, history=(("not-a-probe", None),)),
        ]:
            try:
                m.plan(labels, rp, **kw)
            except ValueError:
                counts["malformed_checks"] += 1
            else:
                raise AssertionError("malformed input accepted")
    return dict(
        artifact_sha=sha,
        results=counts,
        runtime_process_s_with_oracle=time.process_time() - st,
        latency_ms_candidate=list(np.percentile(lat, [50, 95, 99])),
        maxrss_kib_process=rss_kib(),
    )


if __name__ == "__main__":
    print(json.dumps((run_w1 if sys.argv[1] == "w1" else run_w4)(), indent=2))
