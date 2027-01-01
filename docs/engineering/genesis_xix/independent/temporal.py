from paths import BASE, OUTPUT, HERE, rss_kib
import json, sys, hashlib, statistics, random
from pathlib import Path
from audit_core import tempbench, temp_score
from data.freeze import root

b = BASE
p = b / "scripts/genesis19_temporal.py"
h = hashlib.sha256(p.read_bytes()).hexdigest()
assert h == "b43f89b83cad48814e69baa693e2043ddd78c5402a111f7e6f217120218201ff"
sys.path.insert(0, str(b))
from scripts.genesis19_temporal import temporal_hypotheses
from scripts.genesis18_sparse_delay import local_var
from scripts.genesis18_delay import full_var
import inspect
from collections import Counter

rstatuses = Counter()


def run(x):
    out = temporal_hypotheses(x, 6)
    rstatuses[out.status] += 1
    return out.edge_lags


rows = tempbench(run)
(OUTPUT / "temp_final_rows.json").write_text(json.dumps(rows))
base = json.loads((OUTPUT / "base_rows.json").read_text())


def compare(a, b):
    dif = [
        int(not i[3] and not i[4]) - int(not j[3] and not j[4]) for i, j in zip(a, b)
    ]
    rr = random.Random(10201)
    rep = sorted(100 * sum(rr.choices(dif, k=len(dif))) / len(dif) for _ in range(3000))
    return dict(
        fixed=dif.count(1),
        broken=dif.count(-1),
        ci95_percentage_points=[rep[74], rep[2924]],
    )


out = dict(
    candidate_sha=h,
    systems=112,
    results=temp_score(rows),
    statuses=rstatuses,
    exact_paired_vs_xviii=compare(rows, base),
)
for name, fn in [("local_var", local_var), ("full_var", full_var)]:
    print(name, inspect.signature(fn), file=sys.stderr)
    try:
        br = tempbench(lambda x: fn(x, 6))
        out[name] = temp_score(br)
        out["candidate_vs_" + name] = compare(rows, br)
    except Exception as e:
        out[name] = str(e)
print(json.dumps(out, indent=2))
