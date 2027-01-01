"""Bounded public Backblaze day retrieval with explicit enriched SMART projection."""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import io
import json
import struct
import zipfile
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as csv
import pyarrow.parquet as pq

from scripts.genesis17_backblaze_ingest import KEEP_SMART
from scripts.genesis19_backblaze_acquire import _zipinfo, hashfile, http, members

RAW_IDS=(1,7,10,184,189,196,200,240,241,242)
NORMAL_IDS=(1,5,7,10,187,188,197,198)
EXTRA=tuple(f"smart_{i}_raw" for i in RAW_IDS)+tuple(f"smart_{i}_normalized" for i in NORMAL_IDS)
PRIOR="5b9ea799ad70dd60dfce903804931ca9c323977142ad8885d240a832dbe6e178"


def source_url(day):
    year,month=map(int,day.split("-")[:2]);q=(month-1)//3+1
    return f"https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data/data_Q{q}_{year}.zip"


def validate_member_rows(rows, day, *, capacity):
    """Validate identity/outcome fields before projection or event accounting.

    Optional SMART measurements may be absent and are explicitly represented
    by their existing sentinel. Required identity, calendar, capacity and
    binary event fields cannot use that missing-data convention. Capacity -1
    remains supported; source labels must be exact integers 0 or 1.
    """
    required = ("date", "serial_number", "model", capacity, "failure")
    if not len(rows) or any(k not in rows.schema.names for k in required):
        raise ValueError("empty member or missing required source field")
    for k in required:
        if rows[k].null_count:
            raise ValueError("null required source field: " + k)
    for k in required[:3]:
        col = rows[k]
        if not (pa.types.is_string(col.type) or pa.types.is_large_string(col.type)):
            raise ValueError("invalid source identity field: " + k)
        if not pc.all(pc.not_equal(pc.utf8_trim_whitespace(col), "")).as_py():
            raise ValueError("empty required source identity: " + k)
    if not pc.all(pc.equal(rows["date"], day)).as_py():
        raise ValueError("source date mismatch")
    if not pa.types.is_integer(rows[capacity].type):
        raise ValueError("invalid source capacity field")
    failure = rows["failure"]
    if not pa.types.is_integer(failure.type) or not pc.all(
        pc.is_in(failure, value_set=pa.array([0, 1], type=failure.type))
    ).as_py():
        raise ValueError("invalid nonbinary source failure field")


def project_day(args):
    cache,url,date,item,expected=args
    name,crc,cs,us,off=item
    out=cache/(date+".parquet"); mf=cache/(date+".json")
    if expected and (expected["member"]!=name or expected["zip_crc32"]!=crc):
        raise ValueError("declared historical member mismatch")
    if out.exists() and mf.exists():
        old=json.loads(mf.read_text())
        if (old["url"]==url and old["member"]==name and old["zip_crc32"]==crc
            and old["extra_schema"]==list(EXTRA) and old["parquet_sha256"]==hashfile(out)
            and (not expected or old["compressed_sha256"]==expected["compressed_sha256"] and old["rows"]==expected["rows"])):
            return
        raise ValueError("existing enriched cache mismatch; preserving prior artifact")
    if out.exists() or mf.exists():
        raise ValueError("partial existing committed cache; preserve and investigate")
    header,_=http(url,off,30)
    if header[:4]!=b"PK\x03\x04":raise ValueError("invalid local ZIP header")
    fl,xl=struct.unpack_from("<HH",header,26)
    comp,_=http(url,off+30+fl+xl,cs)
    digest=hashlib.sha256(comp).hexdigest()
    if expected and digest!=expected["compressed_sha256"]:
        raise ValueError("historical compressed member digest mismatch")
    reader=zipfile.ZipExtFile(io.BytesIO(comp),"r",_zipinfo(name,cs,us,crc))
    picks=["date","serial_number","model","capacity_bytes","failure",*KEEP_SMART,*EXTRA]
    cv=csv.ConvertOptions(include_columns=picks,include_missing_columns=True,
        column_types={k:pa.string() if k in picks[:3] else pa.float64() if k in EXTRA else pa.int64() for k in picks})
    batches=csv.open_csv(reader,read_options=csv.ReadOptions(use_threads=False,block_size=2<<20),convert_options=cv)
    tmp=out.with_suffix(".part")
    total=0; failures=0; missing={k:0 for k in EXTRA}
    w=None
    try:
        for b in batches:
            validate_member_rows(b, date, capacity="capacity_bytes")
            d={k:b.column(k) for k in picks[:3]}
            d["capacity_gb"]=pc.cast(pc.if_else(pc.greater(b.column("capacity_bytes"),0),
                    pc.divide(b.column("capacity_bytes"),10**9),-1),pa.int32())
            d["failure"]=pc.cast(b.column("failure"),pa.int8())
            for k in KEEP_SMART:d[k]=pc.fill_null(b.column(k),-1)
            for k in EXTRA:
                a=pc.fill_null(b.column(k),-1)
                admissible=pc.and_(pc.is_finite(a),pc.and_(pc.greater_equal(a,0),pc.less_equal(a,3.4028234663852886e38)))
                z=pc.cast(pc.if_else(admissible,a,-1),pa.float32())
                d[k]=z
                missing[k]+=int(pc.sum(pc.cast(pc.invert(admissible),pa.int64())).as_py())
            tbl=pa.table(d);total+=len(tbl);failures+=pc.sum(tbl["failure"]).as_py()
            if w is None:w=pq.ParquetWriter(tmp,tbl.schema,compression="zstd")
            w.write_table(tbl)
        # A complete ZIP read verifies member CRC.
        if reader.read(1):raise ValueError("CSV parser left unread archive bytes")
    finally:
        if w is not None:w.close()
        reader.close()
    if not total:
        raise ValueError("empty source member")
    if expected and total!=expected["rows"]:
        raise ValueError("historical row count mismatch")
    tmp.replace(out)
    mf.write_text(json.dumps({"url":url,"member":name,"compressed_sha256":digest,
          "zip_crc32":crc,"compressed_bytes":cs,"rows":total,"failures":failures,
          "parquet_sha256":hashfile(out),"extra_schema":list(EXTRA),"missing_extra":missing},sort_keys=True))
    print(date,total,flush=True)


def run(cache,dates,expected,workers=2):
    cache.mkdir(parents=True,exist_ok=True)
    jobs=[]
    archives={}
    for day in dates:
        url=source_url(day)
        if url not in archives:archives[url]=members(url)
        jobs.append((cache,url,day,archives[url][day+".csv"],expected.get(day)))
    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        for _ in pool.map(project_day,jobs):pass


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--cache",type=Path,required=True)
    ap.add_argument("--mode",choices=("historical","july"),required=True)
    ap.add_argument("--historical-freeze",type=Path)
    ap.add_argument("--workers",choices=(1,2,3),type=int,default=2)
    args=ap.parse_args();expected={}
    if args.mode=="historical":
        if not args.historical_freeze or hashfile(args.historical_freeze)!=PRIOR:raise ValueError("older source freeze missing")
        prior=json.loads(args.historical_freeze.read_text())
        for seq in prior["train_sources"].values():
            for rec in seq:
                expected[Path(rec["member"]).stem]=rec
        if len(expected)!=62:raise ValueError("training date count")
        dates=sorted(expected)
    else:
        dates=[f"2026-07-{d:02d}" for d in range(4,21)]
    run(args.cache,dates,expected,args.workers)

if __name__=="__main__":main()
