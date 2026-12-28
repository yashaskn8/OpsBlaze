"""Freeze all producer comparisons from group OOF DEV and untouched windows."""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path

from backend.evaluation.dependence_fusion import FAMILIES, fit_oof
from backend.evaluation.operational_fusion import (
    Window,
    family_distances,
    fit_reliability,
    fuse,
)
from backend.evaluation.typed_operational_cards import (
    EvidenceCard,
    as_families,
    card_distances,
)


def predict(rows, labels, native):
    dev={r["window_id"]:r for r in labels}
    if set(dev)!={wid for wid,r in rows.items() if r["split"]=="dev"} or len(dev)!=len(labels):
        raise ValueError("only exact DEV outcomes allowed")
    pairs=defaultdict(dict)
    for wid,r in dev.items():
        c=r["dev_case_id"]
        if type(r["incident"]) is not bool or r["incident"] in pairs[c]:
            raise ValueError("nonpaired DEV")
        pairs[c][r["incident"]]=wid
    if any(set(x)!={True,False} for x in pairs.values()):
        raise ValueError("incomplete paired DEV")
    cards={k:[EvidenceCard(**card) for card in r["cards"]] for k,r in rows.items()}
    pooled={k:Window(r["system_group"],as_families(cards[k])) for k,r in rows.items()}
    historical={k:Window(r["system_group"],r["historical_pooled"]) for k,r in rows.items()}
    normals={g:pair[False] for g,pair in pairs.items()}
    families={}; flat={}; legacy={}; counts={}; lineage={}
    for k,r in rows.items():
        group=dev[k]["dev_case_id"] if k in dev else None
        refs=[i for g,i in normals.items() if g!=group and r["system_group"]==rows[i]["system_group"]]
        families[k],detail=card_distances(cards[k],[cards[n] for n in refs])
        lineage[k]={"comparisons":len(detail),"reference_windows":len(refs),"scores":families[k]}
        flat[k]=family_distances(pooled[k],[pooled[n] for n in refs])
        legacy[k]=family_distances(historical[k],[historical[n] for n in refs])
        def cnt(i):
            return Window(rows[i]["system_group"],{f:{"count":float(rows[i]["tally"][f]["raw"])} for f in FAMILIES})
        counts[k]=family_distances(cnt(k),[cnt(n) for n in refs])
    model=fit_oof([(g,families[p[False]],families[p[True]]) for g,p in sorted(pairs.items())])
    historical_weights=fit_reliability([(legacy[p[False]],legacy[p[True]]) for p in pairs.values()])
    primitive_weights=fit_reliability([(families[p[False]],families[p[True]]) for p in pairs.values()])
    strongest=min(primitive_weights,key=lambda f:(-primitive_weights[f],f)) if primitive_weights else None
    native_roles=sorted({k for i in dev for k in native[i]["results"]["extended"]["votes"]})
    def native_dev_rank(role):
        votes=[(native[k]["results"]["extended"]["votes"].get(role),row["incident"]) for k,row in dev.items()]
        tp=sum(v is True and incident for v,incident in votes)
        fp=sum(v is True and not incident for v,incident in votes)
        fn=sum(v is not True and incident for v,incident in votes)
        f1=2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else 0.0
        # No "correct benign" credit to undefined/abstaining role outputs.
        return -f1,-sum(v is not None for v,_ in votes),role
    best_native=min(native_roles,key=native_dev_rank) if native_roles else None
    output=[]
    for k,r in sorted(rows.items()):
        v=families[k]
        f=model.predict(v)
        n=native[k]["results"];ex=n["extended"]
        s={"card:"+a:b for a,b in f.items()}
        s.update({"same_card_pooled:"+a:b for a,b in fuse(flat[k],{}).items()})
        s.update({"historical:"+a:b for a,b in fuse(legacy[k],historical_weights).items()})
        s.update({f"card:{f}":v.get(f) for f in FAMILIES})
        s.update({"card:strongest_dev":v.get(strongest),"control:counts_mean":fuse(counts[k],{})["mean"],
                  "native:core12":n["core"],"native:extended19":ex["triage"],"native:graph":ex["graph"],
                  "native:best_dev":int(ex["votes"][best_native]) if best_native in ex["votes"] else None})
        for role in native_roles:
            s[f"role:{role}"]=int(ex["votes"][role]) if role in ex["votes"] else None
        for family in FAMILIES:
            sub=model.predict({p:x for p,x in v.items() if p!=family})
            for arm in ("regularized","dependence","simple_mean","simple_max"):
                s[f"drop:{family}:{arm}"]=sub[arm]
        output.append({"window_id":k,"split":r["split"],"scores":s})
    return {"model":asdict(model),"strongest_dev_family":strongest,"strongest_dev_role":best_native,
            "oof_role":"all DEP/stack inputs derived with complete paired group excluded; no CAL or HELD outcomes",
            "predictions":output},lineage


def main():
    p=argparse.ArgumentParser()
    for k in ("projections","native","dev_truth","prediction","lineage"):
        p.add_argument(k,type=Path)
    args=p.parse_args()
    rows={x.stem:json.loads(x.read_bytes()) for x in args.projections.glob("*.json")}
    native={x.stem:json.loads(x.read_bytes()) for x in args.native.glob("*.json") if not x.stem.endswith("-ablate")}
    assert set(rows)==set(native)
    out,lineage=predict(rows,json.loads(args.dev_truth.read_bytes()),native)
    args.prediction.write_text(json.dumps(out,sort_keys=True,allow_nan=False))
    args.lineage.write_text(json.dumps(lineage,sort_keys=True,allow_nan=False))
    print(len(rows),hashlib.sha256(args.prediction.read_bytes()).hexdigest())


if __name__=="__main__":
    main()
