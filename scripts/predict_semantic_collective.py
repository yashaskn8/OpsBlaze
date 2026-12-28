"""Round-two unit-aware, conditional evidence study; exact same-card comparators."""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path

from backend.evaluation.dependence_fusion import FAMILIES
from backend.evaluation.semantic_card_fusion import fit_conditional, semantic_scores
from backend.evaluation.typed_operational_cards import EvidenceCard
from scripts.predict_genesis2_fusion import predict as previous_predict


def predict(rows,labels,native):
    previous, _=previous_predict(rows,labels,native)
    dev={r["window_id"]:r for r in labels}
    pairs=defaultdict(dict)
    for wid,r in dev.items():
        pairs[r["dev_case_id"]][r["incident"]]=wid
    if len(pairs)!=12 or any(set(p)!={False,True} for p in pairs.values()):
        raise ValueError("requires frozen 12 DEV case pairs")
    cards={k:[EvidenceCard(**c) for c in row["cards"]] for k,row in rows.items()}
    normals={g:p[False] for g,p in pairs.items()}
    families={};support={}
    for k,row in rows.items():
        group=dev[k]["dev_case_id"] if k in dev else None
        refs=[cards[i] for g,i in normals.items() if g!=group and rows[i]["system_group"]==row["system_group"]]
        families[k],support[k]=semantic_scores(cards[k],refs)
        support[k]["normal_reference_windows"]=len(refs)
    model=fit_conditional([(g, rows[p[False]]["system_group"],families[p[False]],families[p[True]]) for g,p in sorted(pairs.items())])
    def family_rank(f):
        matches=[(families[p[False]][f],families[p[True]][f]) for p in pairs.values()
                 if f in families[p[False]] and f in families[p[True]]]
        return (-(sum(1 if i>n else .5 if i==n else 0 for n,i in matches)+1)/(2+len(matches)),f)
    best=min(FAMILIES,key=family_rank)
    comparisons={x["window_id"]:x["scores"] for x in previous["predictions"]}
    out=[]
    for k,row in sorted(rows.items()):
        scores={f"previous:{a}":b for a,b in comparisons[k].items()}
        raw=families[k]; sys=row["system_group"]
        scores.update({f"semantic:{a}":b for a,b in model.predict(sys,raw).items()})
        scores.update({f"semantic:family:{f}":raw.get(f) for f in FAMILIES})
        scores["semantic:strongest_dev"]=raw.get(best)
        out.append({"window_id":k,"split":row["split"],"scores":scores})
    return {"predictions":out,"model":{"semantic":asdict(model),"semantic_strongest_dev":best,
                    "round1_incumbent":previous["model"],"round1_strongest_dev_family":previous["strongest_dev_family"],
                    "round1_strongest_dev_role":previous["strongest_dev_role"]},
            "scope":"New semantic producer scores and conditional weights fitted on prior grouped-OOF DEV only. Exposed CAL cutoff selection, entirely novel held groups. Unknown counter temporality never creates a rate."},support


def main():
    p=argparse.ArgumentParser()
    for k in ("projected","native","dev_truth","prediction","support"):
        p.add_argument(k,type=Path)
    a=p.parse_args()
    rows={x.stem:json.loads(x.read_bytes()) for x in a.projected.glob("*.json")}
    native={x.stem:json.loads(x.read_bytes()) for x in a.native.glob("*.json")}
    if rows.keys()!=native.keys():
        raise ValueError("unmatched views")
    result,support=predict(rows,json.loads(a.dev_truth.read_bytes()),native)
    a.prediction.write_text(json.dumps(result,sort_keys=True,allow_nan=False))
    a.support.write_text(json.dumps(support,sort_keys=True,allow_nan=False))
    print(len(rows),hashlib.sha256(a.prediction.read_bytes()).hexdigest())


if __name__=="__main__":
    main()
