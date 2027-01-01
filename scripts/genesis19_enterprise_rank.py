"""Experimental offline comparison of archived OpenRCA component shortlists.

The pure prediction function accepts candidate names only. No labels, component
class, time, incident ID, ground-truth rank or inferred domain enter prediction.
Views share telemetry: exact duplicates cannot add an extra vote. No result is
a causal certificate. The truncation penalty is local to the displayed top 3.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "docs/engineering/omega_xiii_rca"
PANELS = (
    ("five_dates", "replay_metrics_all5", "7fa5fa9d5ebfb29ee93c0a2888755f6aa1cc1ca8381e719db6bc64c24c830463",
     "shortlist_exposed_metric_43", "bbbbe48bb88a6034b3dae06b45e0d99d19338c7b23bf03920ebb170e6a28db70"),
    ("two_later_dates", "later_public_date_results", "a6434e1a1ac6ef97abfa7a5d88e51bf0d6f10f9861fefd10859e0f280c375ca4",
     "shortlist_secondary_seen_19", "1f541e92b0ef41d8449eaba6c8f3a926b8450702ed72bdf26dd8608248c2aab5"),
)
VIEWS = ("baro_style", "v4", "v6_directional_peers")


def consensus(anchor: tuple[str, ...], *other: tuple[str, ...]) -> tuple[str, ...]:
    """Minimize the worst then cumulative truncated rank; stable prior on ties."""
    views = tuple(dict.fromkeys((anchor, *other)))
    for v in views:
        if not isinstance(v, tuple) or not 1 <= len(v) <= 3 or len(set(v)) != len(v):
            raise ValueError("each ordered shortlist must contain 1..3 distinct names")
        if not all(isinstance(x, str) and x for x in v):
            raise ValueError("empty or invalid component identifier")
    def pos(v, x):
        return v.index(x) + 1 if x in v else 4
    def loss(x):
        ranks = [pos(v, x) for v in views]
        return max(ranks), sum(ranks), pos(anchor, x), x
    return tuple(sorted(set().union(*views), key=loss))


def receipt(name, sha):
    data = (SOURCE / (name + ".json")).read_bytes()
    if hashlib.sha256(data).hexdigest() != sha:
        raise ValueError("input receipt changed: " + name)
    views = json.loads(data)["per_case"]
    output = {}
    for key, rows in views.items():
        index = {r["case_id"]: r for r in rows}
        if len(index) != len(rows):
            raise ValueError("duplicate incident")
        output[key] = index
    return output


def summarize(rows, anchor):
    gains = sum(a and not b for (a, _, _, _), (b, _, _, _) in zip(rows, anchor, strict=True))
    losses = sum(b and not a for (a, _, _, _), (b, _, _, _) in zip(rows, anchor, strict=True))
    return {"n":len(rows), "top1":sum(r[0] for r in rows), "top3":sum(r[1] for r in rows),
            "answered":sum(r[2] for r in rows), "actionable_top1":sum(r[0] and r[2] for r in rows),
            "gained_vs_v4":gains, "lost_vs_v4":losses}


def evaluate():
    result = {}
    seen = set()
    for panel, doc, sha, other, sha2 in PANELS:
        table = receipt(doc, sha)
        for key, value in receipt(other, sha2).items():
            if key in table and {i:(r['top3'],r['root'],r['abstain']) for i,r in value.items()} != {i:(r['top3'],r['root'],r['abstain']) for i,r in table[key].items()}:
                raise ValueError("disagreeing shared comparator: "+key)
            table.setdefault(key,value)
        ids = set(table["v4"])
        if any(set(t) != ids for t in table.values()) or ids & seen:
            raise ValueError("unmatched or repeated incident roster")
        seen |= ids
        # Make all predictions before consulting expected labels.
        guesses = {}
        for i in sorted(ids):
            available = {k:tuple(table[k][i]["top3"]) for k in VIEWS}
            order = consensus(available["v4"], available["baro_style"], available["v6_directional_peers"])
            guesses[i] = order[:3]
        digest = hashlib.sha256(json.dumps(guesses,sort_keys=True,separators=(",",":")).encode()).hexdigest()
        groups = {}
        for i in sorted(ids):
            truth, domain, date = (table["v4"][i][k] for k in ("root","system","date"))
            for name in [*table, "deduplicated_minimax"]:
                row = table["v4" if name == "deduplicated_minimax" else name][i]
                if (row["root"],row["system"],row["date"])!=(truth,domain,date):
                    raise ValueError("inconsistent scoring receipt")
                top = guesses[i] if name == "deduplicated_minimax" else row["top3"]
                vals = (top[0]==truth, truth in top,not row["abstain"],date)
                for g in (domain, "both"):
                    groups.setdefault(g,{}).setdefault(name,[]).append(vals)
        result[panel]={"scope":"EXPOSED archived shortlist reranking, no raw-telemetry replay",
                       "prediction_sha256":digest, "groups":{g:{k:summarize(rows,m["v4"]) for k,rows in m.items()} for g,m in groups.items()}}
    return result


if __name__ == "__main__":
    print(json.dumps(evaluate(),indent=2,sort_keys=True))
