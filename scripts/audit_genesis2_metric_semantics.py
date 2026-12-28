"""Data inventory, not attack/testing and not marker-based metric-type inference."""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path

import pyarrow.parquet as pq


def audit(dev_root):
    output={}
    for name in ("metrics","metrics_sum","metrics_histogram"):
        total=ambiguous=coords=0; descriptor_names=set(); schemas=set(); files=0
        for path in dev_root.glob("*/"+name+".parquet"):
            f=pq.ParquetFile(path);files+=1;schemas.add(str(f.schema_arrow))
            # Lossy projected schema has no instrument attributes/start time.
            # Same (service, metric, time) may represent heterogeneous streams.
            fields=["service_name","metric","time_ns"]+(["value"] if name!="metrics_histogram" else ["count","sum","min","max"])
            records=defaultdict(set)
            for batch in f.iter_batches(columns=fields,batch_size=4096,use_threads=False):
                for r in batch.to_pylist():
                    total+=1
                    key=(r["service_name"],r["metric"],r["time_ns"])
                    descriptor_names.add(r["metric"])
                    records[key].add(tuple(r[k] for k in fields[3:]))
            coords+=len(records);ambiguous+=sum(len(v)>1 for v in records.values())
        output[name]={"files":files,"raw_rows":total,"metric_name_count":len(descriptor_names),
                      "service_metric_time_coordinates":coords,"coordinates_with_different_values":ambiguous,
                      "schema":sorted(schemas),"verified_cumulative_rate_eligible_rows":0}
    return {"scope":"Prior exposed development windows only, input schema and time-coordinate audit",
            "source_contract":"https://opentelemetry.io/docs/specs/otel/metrics/data-model/",
            "interpretation":"Publisher-projected scalar rows lack instrument attributes, start_time, aggregation temporality, monotonicity and explicit unit. A sum/raw scalar value or metric name is not enough for a cumulative rate. Distinct observed values at same service/metric/time are a strong indication that series identities were merged. Unknown rates excluded; no imputed derivative. Histogram and trace-derived sums not new independent producer votes.",
            "data":output}


def main():
    p=argparse.ArgumentParser();p.add_argument("dev_root",type=Path);p.add_argument("out",type=Path)
    a=p.parse_args()
    if a.dev_root.name!="dev":
        raise ValueError("DEV-only inventory")
    a.out.write_text(json.dumps(audit(a.dev_root),indent=2,sort_keys=True)+"\n")
    print(hashlib.sha256(a.out.read_bytes()).hexdigest())


if __name__=="__main__":
    main()
