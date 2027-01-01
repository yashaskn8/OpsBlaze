from paths import BASE, OUTPUT, HERE, rss_kib
import json, sys, hashlib, time, statistics
from pathlib import Path
from collections import Counter, defaultdict
import numpy as np
from audit_core import load
from data.chain_freeze import cases

f = BASE / "scripts/genesis19_temporal_probe.py"
h = hashlib.sha256(f.read_bytes()).hexdigest()
assert h == "55d3c1f97ed2454e1705ffb327f830cde9227ba290a12179918910cd7870a398"
m = load("chain_cand", f)
c = defaultdict(Counter)
tt = []
counts = Counter()
for fam, i, x, dates, ids, lags, mode in cases():
    t = time.perf_counter()
    res = m.chain_probe(
        x, *ids, *lags, assumptions_verified=fam != "invalid_scope", timestamps=dates
    )
    tt.append(1000 * (time.perf_counter() - t))
    goal = {"state": "physical_state", "filtered": "observation_filter"}.get(
        mode, "unresolved"
    )
    c[fam]["n"] += 1
    c[fam][res.preference] += 1
    c[fam]["correct_nonabstaining"] += (
        res.preference != "unresolved" and res.preference == goal
    )
    c[fam]["wrong_nonabstaining"] += (
        res.preference != "unresolved" and res.preference != goal
    )
    counts[res.reason] += 1
print(
    json.dumps(
        dict(
            sha=h,
            families=c,
            reasons=counts,
            latency_ms=list(np.percentile(tt, [50, 95, 99])),
            scope="Preference only. Failure to reject equality is not an equivalence proof. Weaker signal panel analyzed separately; missing readings do not prove no propagation.",
        ),
        indent=2,
    )
)
