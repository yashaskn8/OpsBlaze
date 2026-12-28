"""Aggregate the exact corrected held role receipts before custody scoring."""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from statistics import median

from backend.agentic_contracts import ALL_ANALYTICAL_AGENT_CONTRACTS
from scripts.qualify_genesis_collective import GROUPS
from scripts.report_genesis_collective import ROLE_SCOPE


def main():
    p=argparse.ArgumentParser()
    for arg in ("projections","native","audit","ablations"):
        p.add_argument(arg,type=Path)
    a=p.parse_args()
    rows=[json.loads(x.read_bytes()) for x in sorted(a.projections.glob("*.json"))]
    rows=[r for r in rows if r["split"]=="held"]
    if len(rows)!=24 or len({r["window_id"] for r in rows})!=24:
        raise ValueError("expected 24 distinct held windows")
    native=[];ab=[]
    for row in rows:
        i=row["window_id"]
        x=json.loads((a.native/(i+".json")).read_bytes());y=json.loads((a.native/(i+"-ablate.json")).read_bytes())
        if x["window_id"]!=i or y["window_id"]!=i:
            raise ValueError("mismatched receipt")
        native.append(x);ab.append(y)
    ext=[x["results"]["extended"] for x in native]
    abs_=[x["results"] for x in ab]
    roles={}
    for k,contract in sorted(ALL_ANALYTICAL_AGENT_CONTRACTS.items(),key=lambda z:z[1].agent_number):
        scope=ROLE_SCOPE[k]
        roles[k]={"number":contract.agent_number,"responsibility":scope[0],"algorithm_input":scope[1],"limits":scope[2],
                  "actual_status":dict(Counter(x["status"][k] for x in ext)),
                  "solo_status":dict(Counter(x[f"only:{k}"]["status"] for x in abs_)),
                  "solo_numeric_votes":sum(x[f"only:{k}"]["alert"] is not None for x in abs_),
                  "solo_positive_alerts":sum(x[f"only:{k}"]["alert"] is True for x in abs_),
                  "changed_full_native_warning_on_removal":sum(x[f"minus:{k}"]!=y["triage"] for x,y in zip(abs_,ext,strict=True)),
                  "input_ref_mentions_if_vote_available":sum(x["refs"].get(k,0) for x in ext),
                  "median_nominal_role_ms":median(x["role_ms"][k] for x in ext),"can_mutate":False}
    groups={g:sum(x[f"group:{g}"]!=y["triage"] for x,y in zip(abs_,ext,strict=True)) for g in GROUPS}
    modes={f:sum(x[f"modality:{f}"]!=y["triage"] for x,y in zip(abs_,ext,strict=True)) for f in ("logs","metrics","traces")}
    info={f:{"raw_rows":sum(r["tally"][f]["raw"] for r in rows),
             "native_projectable":sum(r["tally"][f]["projectable"] for r in rows),
             "native_used":sum(r["tally"][f]["used"] for r in rows),
             "card_descriptor_samples":sum(c["count"] for r in rows for c in r["cards"] if c["producer"]==f),
             "cards":sum(c["producer"]==f for r in rows for c in r["cards"])}
          for f in ("logs","metrics","traces")}
    report={"held_windows":24,"paired_cases":12,"native_individual_configurations_per_window":46,
            "native_total_investigations":24*46,"resource_process_seconds_native_and_ablations":sum(x["cpu_seconds"] for x in native+ab),
            "raw_projection_cpu_seconds_includes_native_and_cards":sum(r["elapsed_cpu"] for r in rows),"role_audit":roles,
            "group_warning_changes":groups,"modality_warning_changes":modes,"admission":info,
            "graph_unknown_or_nonanswer":sum(x["graph_unknown"] for x in ext),
            "graph_total_role_mentions":sum(x["citing_roles_counted"] for x in ext),
            "graph_unique_record_count":sum(x["unique_cited_records"] for x in ext),
            "legacy_confirmed_security":sum(x["confirmed_security"] for x in ext),
            "read_only_scope":"Original producer family records may overlap across role views; role reference count is not independent evidence. No credit for governance abstention as a diagnosis. Graph nonanswers are not negative classifications. Native typed projection retains bounded data whereas raw study receives rich cards.",
            "promotion_eligible":False,"real_world_effect_authorized":False,"production_accepted":False,"independent_external_review":False}
    a.audit.write_text(json.dumps(report,sort_keys=True,indent=2)+"\n")
    out=[]
    for r,x in zip(rows,abs_,strict=True):
        votes={}
        for k,v in x.items():
            votes[k]=(None if v["alert"] is None else int(v["alert"])) if isinstance(v,dict) else v
        out.append({"window_id":r["window_id"],"split":"held","scores":votes})
    a.ablations.write_text(json.dumps({"predictions":out},sort_keys=True,allow_nan=False))


if __name__=="__main__":
    main()
