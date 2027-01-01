import hashlib, json, time, sys, math
from collections import defaultdict
from pathlib import Path

base = Path(__file__).resolve().parent
from paths import BASE, OUTPUT

sys.path.insert(0, str(BASE))
from scripts.genesis18_batch import NOW, Meter
from scripts.genesis18_policy_eval import stress, success, result
from scripts.genesis18_policy import investigate as old
from scripts.genesis19_witness_menu import investigate as new
from scripts import genesis19_witness_menu as module

h = hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()


def evaluate():
    # Same generator, new seed. Deliberately no claim of new architecture.
    out = {}
    for reads, budget in [(4, 10), (5, 10), (5, 14), (6, 28)]:
        tab = defaultdict(
            lambda: dict(
                n=0, right=0, wrong_roots=0, paid=0, reads=0, issued_any=0, cpu=0.0
            )
        )
        deltas = []
        for fam, menu, cost, truth in stress("b62ad697213f"):
            pair = []
            for name, policy in [("xviii", old), ("xix", new)]:
                mt = Meter(menu, None, cost, reads, budget)
                st = time.process_time()
                res = policy(mt, cost, reads, budget, NOW)
                cpu = time.process_time() - st
                roots = result(res["certifiable_root_causes"])
                assert (
                    len(mt.paid) == len(res["probed_kinds"])
                    and mt.spent == res["probe_cost_units"]
                    and mt.spent <= budget
                )
                ok = bool(success(fam, res["report"], roots, truth))
                pair.append(int(ok))
                for col, v in [
                    ("n", 1),
                    ("right", ok),
                    ("wrong_roots", len(roots - truth)),
                    ("paid", mt.spent),
                    ("reads", len(mt.paid)),
                    ("issued_any", bool(roots)),
                    ("cpu", cpu),
                ]:
                    tab[name][col] += v
            deltas.append(pair[1] - pair[0])
        out[f"{reads}_{budget}"] = {
            "methods": dict(tab),
            "fixed": deltas.count(1),
            "broken": deltas.count(-1),
        }
    return {
        "candidate_sha": h,
        "scope": "Fresh seed within the published generator only; not construction-disjoint; read all genuine menus; no production change.",
        "budgets": out,
    }


if __name__ == "__main__":
    print(json.dumps(evaluate(), indent=2))
