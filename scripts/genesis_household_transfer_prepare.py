"""Custodian-only frozen preprocessing of UCI dataset 235 for transfer evaluation.

The experiment preselects 2007 DEV, 2008 H1 CAL, 2008 H2 held before reading the
archive. No row data is published. All minutes/hours stay on publisher's local
calendar grid with no inferred timezone conversion. Hourly active-power mean is
admitted only with >=45 distinct valid minute observations.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
from datetime import datetime
from pathlib import Path
from zipfile import ZipFile

START = datetime(2007,1,1)
DEV_END = datetime(2008,1,1)
CAL_END = datetime(2008,7,1)
END = datetime(2009,1,1)
SOURCE = "https://archive.ics.uci.edu/dataset/235/individual+household+electric+power+consumption"
ARCHIVE = "https://archive.ics.uci.edu/static/public/235/individual%2Bhousehold%2Belectric%2Bpower%2Bconsumption.zip"
NAME = "household_power_consumption.txt"


def _hours(a,b):
    return int((b-a).total_seconds()//3600)


def prepare(path):
    count = [0]*_hours(START,END)
    total = [0.0]*len(count)
    seen_slots = set()
    last = None
    with ZipFile(path) as z:
        matches = [m for m in z.infolist() if Path(m.filename).name == NAME and not m.is_dir()]
        if len(matches)!=1 or not 0 < matches[0].file_size <= 200_000_000:
            raise ValueError("unexpected publisher archive contents")
        with z.open(matches[0]) as raw, io.TextIOWrapper(raw,encoding="utf-8-sig",newline="") as stream:
            columns = stream.readline().rstrip("\r\n").split(";")
            expected = ["Date","Time","Global_active_power","Global_reactive_power","Voltage",
                        "Global_intensity","Sub_metering_1","Sub_metering_2","Sub_metering_3"]
            if columns != expected:
                raise ValueError("unexpected publisher column schema")
            for row in stream:
                fields = row.rstrip("\r\n").split(";")
                if len(fields)!=len(expected):
                    raise ValueError("malformed publisher row")
                stamp = datetime.strptime(fields[0]+" "+fields[1],"%d/%m/%Y %H:%M:%S")
                if stamp.second or (last is not None and stamp<=last):
                    raise ValueError("non-minute or non-increasing publisher calendar")
                last = stamp
                if not START <= stamp < END:
                    continue
                hour=int((stamp-START).total_seconds()//3600)
                seen_slots.add(hour)
                if fields[2] in {"","?"}:
                    continue
                value=float(fields[2])
                if not math.isfinite(value) or not 0 <= value <= 1e100:
                    raise ValueError("invalid physical active-power reading")
                total[hour]+=value
                count[hour]+=1
                if count[hour] > 60:
                    raise ValueError("duplicate minute within calendar hour")
    series = [su/n if n>=45 else None for su,n in zip(total,count,strict=True)]
    dev = _hours(START,DEV_END)
    cal = _hours(START,CAL_END)
    if len(seen_slots)!=len(series):
        raise ValueError("archive does not cover every declared calendar hour")
    data = {"series":series,"dev_end":dev,"calibration_end":cal,"period":24,
            "stride":6,"lower":0,"score_start":cal}
    with path.open("rb") as raw_archive:
        digest = hashlib.file_digest(raw_archive,"sha256").hexdigest()
    provenance = {"dataset":"Individual Household Electric Power Consumption",
                  "source":SOURCE,"archive":ARCHIVE,"doi":"10.24432/C58K54",
                  "license":"CC BY 4.0","creators":["Georges Hebrail","Alice Berard"],
                  "variable":"Global_active_power, hourly mean kW, >=45 measured minutes",
                  "sampling_grid":"publisher calendar (timezone naive); every minute must strictly ascend",
                  "split_boundaries":[START.isoformat(),DEV_END.isoformat(),CAL_END.isoformat(),END.isoformat()],
                  "archive_sha256":digest,
                  "split_hours":[dev,cal-dev,len(series)-cal],
                  "observed_hours":[sum(s is not None for s in seg) for seg in (series[:dev],series[dev:cal],series[cal:])],
                  "valid_minute_counts":[sum(seg) for seg in (count[:dev],count[dev:cal],count[cal:])],
                  "exposure":"custodian must verify repository/history exposure before scoring; preprocessing contains no output labels publicly"}
    return data, provenance


def main():
    p=argparse.ArgumentParser()
    p.add_argument("archive",type=Path);p.add_argument("custody_input",type=Path);p.add_argument("provenance",type=Path)
    args=p.parse_args()
    data, provenance = prepare(args.archive)
    args.custody_input.write_text(json.dumps(data,allow_nan=False,separators=(",",":"))+"\n")
    provenance["custody_input_sha256"]=hashlib.sha256(args.custody_input.read_bytes()).hexdigest()
    args.provenance.write_text(json.dumps(provenance,indent=2)+"\n")

if __name__ == "__main__":
    main()
