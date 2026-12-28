"""Custodian-only UTC hour-grid preparation for public historical pageview counts.

Freeze chronology and selected project/agent/access before any held requests.
Missing API rows are missing observations, not zero traffic. No personal data.
"""
from __future__ import annotations

import argparse
import calendar
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

START=datetime(2023,1,1,tzinfo=timezone.utc)
DEV_END=datetime(2023,7,1,tzinfo=timezone.utc)
CAL_END=datetime(2023,10,1,tzinfo=timezone.utc)
END=datetime(2024,4,1,tzinfo=timezone.utc)
API="https://wikimedia.org/api/rest_v1/metrics/pageviews/aggregate/en.wikipedia.org/all-access/user/hourly"
META={"project":"en.wikipedia","access":"all-access","agent":"user","granularity":"hourly"}
LICENSE="https://doc.wikimedia.org/generated-data-platform/aqs/analytics-api/documentation/access-policy.html"
DEFINITION="https://doc.wikimedia.org/generated-data-platform/aqs/analytics-api/concepts/page-views.html"


def _months(end):
    current=START
    while current<end:
        yield current.strftime("%Y%m")
        current += timedelta(days=calendar.monthrange(current.year,current.month)[1])


def _hours(a,b):
    return int((b-a).total_seconds()//3600)


def prepare(paths, dev_only=False):
    end=DEV_END if dev_only else END
    expected=set(_months(end))
    by_month={}
    for path in paths:
        month=path.stem
        if month in by_month or month not in expected:
            raise ValueError("duplicate or undeclared month")
        by_month[month]=path
    if set(by_month)!=expected:
        raise ValueError("incomplete requested-month population")
    values=[None]*_hours(START,end)
    manifest=[]
    for month,path in sorted(by_month.items()):
        raw=path.read_bytes()
        if len(raw)>2_000_000:
            raise ValueError("unexpectedly large monthly aggregate")
        record=json.loads(raw)
        items=record["items"]
        last=None
        for item in items:
            if any(item.get(k)!=v for k,v in META.items()):
                raise ValueError("response project or dimensions differ from frozen request")
            stamp=item["timestamp"]
            if type(stamp) is not str or len(stamp)!=10 or not stamp.isdigit() or not stamp.startswith(month):
                raise ValueError("invalid UTC hour timestamp")
            dt=datetime.strptime(stamp,"%Y%m%d%H").replace(tzinfo=timezone.utc)
            if not START<=dt<end or (last is not None and dt<=last):
                raise ValueError("non-increasing or out-of-population timestamp")
            last=dt
            views=item["views"]
            if type(views) is not int or not 0<=views<=2**53:
                raise ValueError("invalid pageview count")
            hour=_hours(START,dt)
            if values[hour] is not None:
                raise ValueError("duplicate hour")
            values[hour]=views
        days=calendar.monthrange(int(month[:4]),int(month[4:]))[1]
        manifest.append({"month":month,"observed_hours":len(items),"expected_hours":days*24,
                         "bytes":len(raw),"sha256":hashlib.sha256(raw).hexdigest(),
                         "url":f"{API}/{month}0100/{month}{days:02d}23"})
    dev=_hours(START,DEV_END)
    cal=dev if dev_only else _hours(START,CAL_END)
    data={"series":values,"period":24,"stride":6,"lower":0,"dev_end":dev,
          "calibration_end":cal,"score_start":cal}
    provenance={"source":"Wikimedia Analytics aggregate hourly user page views, English Wikipedia, all accesses",
                "license":"CC0 1.0","license_documentation":LICENSE,
                "measurement_definition":DEFINITION,"metadata":META,
                "utc_splits":[START.isoformat(),DEV_END.isoformat(),CAL_END.isoformat(),end.isoformat()],
                "manifest":manifest,"grid_hours":len(values),"missing_hours":sum(i is None for i in values),
                "split_observed":[sum(i is not None for i in s) for s in (values[:dev],values[dev:cal],values[cal:])],
                "limits":"Public service page-view demand proxy, not server CPU, latency, incidents or all HTTP requests. Historical provider counts, not real-time collection; actual arrival delays unavailable."}
    return data,provenance


def main():
    p=argparse.ArgumentParser()
    p.add_argument("output",type=Path);p.add_argument("provenance",type=Path)
    p.add_argument("months",nargs="+",type=Path);p.add_argument("--dev-only",action="store_true")
    args=p.parse_args()
    data,manifest=prepare(args.months, args.dev_only)
    args.output.write_text(json.dumps(data,allow_nan=False,separators=(",",":"))+"\n")
    manifest["prepared_sha256"]=hashlib.sha256(args.output.read_bytes()).hexdigest()
    args.provenance.write_text(json.dumps(manifest,indent=2)+"\n")

if __name__=="__main__":
    main()
