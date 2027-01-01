from paths import BASE, OUTPUT, HERE, rss_kib
import json, hashlib, sys, time, statistics
from pathlib import Path
from collections import defaultdict
from itertools import permutations
from importlib.util import spec_from_file_location, module_from_spec
from data.freeze import temporal, acq, witnessed, root


def load(name, path):
    spec = spec_from_file_location(name, path)
    mod = module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


base = BASE
ranks = base / "docs/engineering/omega_xiii_rca"


def run_w3():
    f = BASE / "scripts/genesis19_enterprise_rank.py"
    h = hashlib.sha256(f.read_bytes()).hexdigest()
    if h != "bac902485737ce9ac3bb75847721030f98bb3173f66da48d019fc1a90dbdbb1c":
        raise ValueError("candidate not frozen")
    mod = load("w3cand", f)
    candidates = ["a", "b", "c", "d"]
    import random

    rng = random.Random(101)
    controls = 0

    def lex(anchor, *others):
        views = []
        for v in [anchor, *others]:
            if v not in views:
                views.append(v)
        costs = {
            i: [(v.index(i) + 1 if i in v else 4) for v in views]
            for i in set(tuple(k for v in views for k in v))
        }
        return tuple(
            sorted(costs, key=lambda i: (max(costs[i]), sum(costs[i]), costs[i][0], i))
        )

    for k in range(300):
        vv = [tuple(rng.sample(candidates, rng.randint(1, 3))) for _ in range(3)]
        if k % 3 == 0:
            vv += vv[1:]
        assert mod.consensus(*vv) == lex(*vv)
        controls += 1
    out = {}
    ids = set()
    for p, q in [
        ("replay_metrics_all5", "shortlist_exposed_metric_43"),
        ("later_public_date_results", "shortlist_secondary_seen_19"),
    ]:
        tab = {}
        for file in [p, q]:
            for algo, rows in json.loads((ranks / (file + ".json")).read_text())[
                "per_case"
            ].items():
                if algo not in tab:
                    tab[algo] = {r["case_id"]: r for r in rows}
        ctr = defaultdict(lambda: defaultdict(lambda: [0, 0, 0, 0, 0, 0]))
        for cid, r in tab["v4"].items():
            assert cid not in ids
            ids.add(cid)
            gold = r["root"]
            decision = lex(
                *[
                    tuple(tab[v][cid]["top3"])
                    for v in ("v4", "baro_style", "v6_directional_peers")
                ]
            )[:3]
            assert (
                decision
                == mod.consensus(
                    *[
                        tuple(tab[v][cid]["top3"])
                        for v in ("v4", "baro_style", "v6_directional_peers")
                    ]
                )[:3]
            )
            for k in [*tab, "candidate"]:
                rr = r if k == "candidate" else tab[k][cid]
                assert gold == rr["root"]
                o = decision if k == "candidate" else rr["top3"]
                for dom in [r["system"], "total"]:
                    count = ctr[dom][k]
                    for j, v in enumerate(
                        [
                            True,
                            o[0] == gold,
                            gold in o,
                            not rr["abstain"],
                            not rr["abstain"] and o[0] == gold,
                            len(o) >= 1,
                        ]
                    ):
                        count[j] += v
        out[p] = ctr
    return {
        "candidate_sha256": h,
        "distinct_incidents": len(ids),
        "oracle_checked_random_shortlists": controls,
        "columns": ["n", "top1", "top3", "answered", "actionable_top1", "complete"],
        "out": out,
    }


def tempbench(fun):
    rows = []
    for family, rep, X, g in temporal():
        start = time.perf_counter()
        pt = time.process_time()
        err = None
        try:
            preds = sorted([list(map(int, z)) for z in fun(X)])
        except Exception as e:
            preds = []
            err = type(e).__name__ + " " + str(e)[:120]
        lat = time.perf_counter() - start
        cpu = time.process_time() - pt
        actual = set(map(tuple, g))
        pred = set(tuple(z) for z in preds)
        rows.append(
            [
                family,
                rep,
                len(actual & pred),
                len(pred - actual),
                len(actual - pred),
                lat,
                cpu,
                err,
                sorted(pred),
            ]
        )
    return rows


def temp_score(rows):
    out = {}
    for f in set(r[0] for r in rows) | {"total"}:
        group = [r for r in rows if f == "total" or r[0] == f]
        hits, fp, fn = [sum(r[k] for r in group) for k in (2, 3, 4)]
        times = sorted(r[5] for r in group)
        n = len(times)
        out[f] = dict(
            exact=sum(not r[3] and not r[4] and not r[7] for r in group),
            systems=n,
            errors=sum(r[7] is not None for r in group),
            fp=fp,
            fn=fn,
            tp=hits,
            precision=hits / (hits + fp) if hits + fp else None,
            recall=hits / (hits + fn) if hits + fn else None,
            f1=2 * hits / (2 * hits + fp + fn),
            cpu_s=sum(r[6] for r in group),
            median_ms=statistics.median(times) * 1000,
            p95_ms=times[int(0.95 * n - 0.00000001)] * 1000,
            p99_ms=times[int(0.99 * n - 0.00000001)] * 1000,
            rss_end_kib=rss_kib(),
        )
    return out


if __name__ == "__main__":
    if sys.argv[1] == "w3":
        print(json.dumps(run_w3(), indent=2))
    if sys.argv[1] == "baseline":
        sys.path.insert(0, str(base))
        from scripts.genesis18_innovation import innovations

        rows = tempbench(lambda x: innovations(x, 6))
        (OUTPUT / "base_rows.json").write_text(json.dumps(rows))
        print(json.dumps(temp_score(rows), indent=2))
