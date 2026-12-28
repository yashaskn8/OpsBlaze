"""Calibration-only confidence comparators for a custodian-owned labelled replay.

Rows have phase ("cal" or "held"), confidence (nominal probability of top-one
correctness), correct (bool), answered (bool), and id (opaque unique string).
An abstained case remains in the answer-coverage denominator. Forced ranking
risk and returned-answer risk are reported separately. With small calibration
sets these are descriptive; no conformal risk-control guarantee is claimed.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from statistics import mean


def _prob(value):
    if type(value) not in (int, float) or not 0 <= value <= 1:
        raise ValueError("confidence must be a finite probability in [0,1]")
    return float(value)


def _metrics(rows, probabilities):
    usable = [(r, p) for r, p in zip(rows, probabilities, strict=True) if p is not None]
    n = len(usable)
    if not n:
        return {"n": 0, "brier": None, "log_loss": None, "ece_3": None, "bins": []}
    def log_loss(r, p):
        p = max(1e-15, min(1-1e-15,p))
        return -math.log(p if r["correct"] else 1-p)
    bins = []
    for i in range(3):
        group = [(r, p) for r, p in usable if min(2, int(3*p)) == i]
        if group:
            conf = mean(p for _,p in group)
            acc = mean(r["correct"] for r,_ in group)
            bins.append({"n":len(group),"mean_confidence":conf,"accuracy":acc})
    return {
        "n": n,
        "brier": mean((p-r["correct"])**2 for r,p in usable),
        "log_loss": mean(log_loss(r,p) for r,p in usable),
        "ece_3":sum(b["n"]*abs(b["mean_confidence"]-b["accuracy"]) for b in bins)/n,
        "bins":bins,
    }


def report(rows):
    seen=set()
    for r in rows:
        if (not isinstance(r["id"],str) or r["id"] in seen
                or r["phase"] not in {"cal","held"}
                or type(r["correct"]) is not bool or type(r["answered"]) is not bool):
            raise ValueError("invalid independent answer row")
        seen.add(r["id"])
        _prob(r["confidence"])
    cal = [r for r in rows if r["phase"]=="cal"]
    held = [r for r in rows if r["phase"]=="held"]
    if not cal or not held:
        raise ValueError("disjoint calibration and evaluation populations required")
    # A simple small-sample comparator rather than fitting a multivariate model
    # to six observations. Both parameters fixed without held labels.
    prior = (1+sum(r["correct"] for r in cal))/(2+len(cal))
    p_raw = [_prob(r["confidence"]) for r in held]
    probabilities = {"native":p_raw,"cal_prior":[prior]*len(held),
                     "cal_shrink_50":[0.5*(prior+p) for p in p_raw]}
    modes = {}
    for name,probs in probabilities.items():
        selected = []
        for threshold in (0.,0.5,0.8,0.9):
            accepted = [r for r,p in zip(held,probs,strict=True) if r["answered"] and p>=threshold]
            failures = sum(not r["correct"] for r in accepted)
            selected.append({"threshold":threshold,"answers":len(accepted),
                             "coverage":len(accepted)/len(held),
                             "errors":failures,
                             "risk":failures/len(accepted) if accepted else None})
        answered_probs = [p if r["answered"] else None for r,p in zip(held,probs,strict=True)]
        modes[name]={"forced_top1":_metrics(held,probs),"answered_only":_metrics(held,answered_probs),
                     "selective":selected}
    return {"calibration_n":len(cal),"held_n":len(held),"calibration_beta11_prior":prior,
            "native_answer_coverage":mean(r["answered"] for r in held),"mode_results":modes,
            "caveat":"Nominal scores interpreted as top-one probability for this diagnostic. Calibrated prevalence/50% shrinkage are predeclared simple comparators; no default adoption or finite-sample distribution-shift guarantees."}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("rows",type=Path);p.add_argument("output",type=Path)
    args=p.parse_args()
    args.output.write_text(json.dumps(report(json.loads(args.rows.read_text())),indent=2,allow_nan=False)+"\n")

if __name__=="__main__":
    main()
