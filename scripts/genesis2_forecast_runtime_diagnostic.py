"""DEV-only integration shape/reset diagnosis, not a runtime-equivalence claim."""
from __future__ import annotations

import argparse
import hashlib
import inspect
import json
from pathlib import Path

from pydantic import ValidationError

from backend.evaluation.genesis2_online_raw import StandaloneOnlineRaw
from backend.evaluation.genesis_adaptive_forecast import AdaptiveForecaster
from backend.routers.security import SecurityForecastRequest


def diagnose(data, digest):
    series=data["series"]
    if len(series)!=data["dev_end"]:
        raise ValueError("must receive DEV-only data")
    origins=set(range(600,min(4201,len(series)+1),300))
    full=StandaloneOnlineRaw(freeze_at=data["dev_end"])
    rows=answers=diff=estdiff=0
    maxpoint=maxlo=maxhi=maxrel=0.0
    for i,y in enumerate(series):
        z=full.update(y)
        origin=i+1
        if origin not in origins:
            continue
        fresh=StandaloneOnlineRaw(freeze_at=data["dev_end"])
        for v in series[origin-500:origin]:
            f=fresh.update(v)
        for h in (1,3,6):
            actual=z.get(h,{}).get("online_raw",(None,None,None))
            restart=f.get(h,{}).get("online_raw",(None,None,None))
            rows+=1
            if None not in (*actual,*restart):
                answers+=1
                diff+=actual!=restart
                estdiff+=actual[0]!=restart[0]
                delta=[abs(x-y) for x,y in zip(actual,restart,strict=True)]
                maxpoint=max(maxpoint,delta[0])
                maxlo=max(maxlo,delta[1])
                maxhi=max(maxhi,delta[2])
                maxrel=max(maxrel,delta[0]/max(1.,abs(actual[0])))
    try:
        StandaloneOnlineRaw(period=288,freeze_at=24)
    except ValueError as e:
        padding=str(e)
    else:
        padding=None
    try:
        SecurityForecastRequest(values=[1.0]*501)
    except ValidationError:
        api_limit=True
    else:
        api_limit=False
    bounded=SecurityForecastRequest(values=[1.0]*30,horizons=[2,24],upper_bound=1.0)
    return {"source":"exact current API request model and research standalone; no deployment",
            "reset_diagnostic":{"data_sha256":digest,"origins":sorted(origins),
                                "api_history_cap":500,"matched_rows":rows,"full_interval_rows":answers,
                                "nonidentical_rows":diff,"point_differences":estdiff,
                                "max_abs_estimate_diff":maxpoint,"max_abs_lower_diff":maxlo,
                                "max_abs_upper_diff":maxhi,"max_relative_point_diff":maxrel,
                                "scope":"DEV forecast-output equality diagnostic, not accuracy or production behavior. Reconstructing from last 500 slots is not exactly original long state."},
            "contracts":{"request_rejects_501":api_limit,"request_accepts_horizons":bounded.horizons,
                         "request_upper_bound":bounded.upper_bound,"daily_period_5_minutes":288,
                         "candidate_error":padding,"candidate_init_parameters":list(inspect.signature(StandaloneOnlineRaw).parameters),
                         "candidate_methods":list(inspect.signature(AdaptiveForecaster.update).parameters),
                         "actual_http_default_step_s":300,"predictive_role_buckets":48,
                         "remaining":"No timestamp/tenant/source state persistence, no upper-bound API compatibility, no exact warm-state restore, no late-arrival interface. Research-only, do not integrate defaults."}}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("input",type=Path);p.add_argument("output",type=Path)
    args=p.parse_args()
    raw=args.input.read_bytes()
    args.output.write_text(json.dumps(diagnose(json.loads(raw),hashlib.sha256(raw).hexdigest()),indent=2)+"\n")

if __name__=="__main__":
    main()
