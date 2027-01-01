"""Private memory-bounded shared projection of four older historical panels.

Maintains identical dictionary and row ordering to enriched loader, while
reading a day at a time. Contains no newer evaluation-source logic.
"""

from __future__ import annotations
import argparse
from datetime import date, timedelta
import json
from pathlib import Path
import gc
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pyarrow.compute as pc
from scripts import genesis18_backblaze_fit as old
from scripts import genesis29_enriched_survival as enriched

NORMAL_COLS = (
    "smart_5_normalized",
    "smart_187_normalized",
    "smart_197_normalized",
    "smart_198_normalized",
)
FIELDS = ("sn", "model", "day", "failure", "cap", "raw", "normalized_precursor")


def project(cache: Path, dest: Path, name: str):
    if name not in enriched.TRAIN:
        raise ValueError("only earlier training blocks")
    first, num, q = enriched.TRAIN[name]
    start = date.fromisoformat(first)
    days = [(start + timedelta(i)).isoformat() for i in range(num)]
    url = f"https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data/data_Q{q}_{start.year}.zip"
    output = dest / name
    output.mkdir(parents=True, exist_ok=True)
    if (output / "complete.json").exists():
        return load(output)
    man = []
    for day in days:
        m = json.loads((cache / (day + ".json")).read_text())
        p = cache / (day + ".parquet")
        if (
            m["url"] != url
            or Path(m["member"]).name != day + ".csv"
            or old.sha(p) != m["parquet_sha256"]
        ):
            raise ValueError("historical source hash mismatch")
        man.append(m)
    n = sum(m["rows"] for m in man)
    values = dict(
        sn=np.empty(n, np.int32),
        model=np.empty(n, np.int32),
        day=np.empty(n, np.int16),
        failure=np.empty(n, np.int8),
        cap=np.empty(n, np.int64),
        raw=np.empty((n, len(old.SMART_COLS)), np.float32),
        normalized_precursor=np.empty((n, len(NORMAL_COLS)), np.float32),
    )
    names = {"serial_number": [], "model": []}
    ids = {k: {} for k in names}
    pos = 0
    columns = [
        "date",
        "serial_number",
        "model",
        "capacity_gb",
        "failure",
        *old.SMART_COLS,
        *NORMAL_COLS,
    ]
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    for i, (day, m) in enumerate(zip(days, man, strict=True)):
        t = pq.read_table(
            cache / (day + ".parquet"), columns=columns, use_threads=False
        )
        if (
            len(t) != m["rows"]
            or any(c.null_count for c in t.columns)
            or not pc.all(pc.equal(t["date"], day)).as_py()
            or pc.sum(t["failure"]).as_py() != m["failures"]
        ):
            raise ValueError("source day content mismatch")
        sl = slice(pos, pos + len(t))
        for col, out in (("serial_number", "sn"), ("model", "model")):
            a = pc.dictionary_encode(t[col]).combine_chunks()
            lookup = []
            for key in a.dictionary.to_pylist():
                if key not in ids[col]:
                    ids[col][key] = len(names[col])
                    names[col].append(key)
                lookup.append(ids[col][key])
            values[out][sl] = np.asarray(lookup, np.int32)[a.indices.to_numpy()]
        values["day"][sl] = i
        values["failure"][sl] = t["failure"].to_numpy()
        values["cap"][sl] = t["capacity_gb"].to_numpy()
        for k, col in enumerate(old.SMART_COLS):
            values["raw"][sl, k] = t[col].to_numpy()
        for k, col in enumerate(NORMAL_COLS):
            values["normalized_precursor"][sl, k] = t[col].to_numpy()
        pos += len(t)
        del t
    if pos != n:
        raise ValueError("historical row census mismatch")
    order = np.lexsort((values["day"], values["sn"]))
    for key in FIELDS:
        v = values.pop(key)
        out = np.lib.format.open_memmap(
            output / (key + ".npy"), mode="w+", dtype=v.dtype, shape=v.shape
        )
        for i in range(0, n, 65536):
            out[i : i + 65536] = v[order[i : i + 65536]]
        out.flush()
        del out, v
    index = {
        "serials": names["serial_number"],
        "models": names["model"],
        "days": num,
        "manifest": man,
    }
    (output / "metadata.json").write_text(json.dumps(index, separators=(",", ":")))
    (output / "complete.json").write_text(
        json.dumps(
            {
                "rows": n,
                "name": name,
                "field_hashes": {k: old.sha(output / (k + ".npy")) for k in FIELDS},
                "metadata_sha": old.sha(output / "metadata.json"),
            }
        )
    )
    del order, values, ids, names
    gc.collect()
    pa.default_memory_pool().release_unused()
    return load(output)


def load(output: Path):
    m = json.loads((output / "complete.json").read_text())
    meta = json.loads((output / "metadata.json").read_text())
    if old.sha(output / "metadata.json") != m["metadata_sha"]:
        raise ValueError("compact metadata integrity")
    d = {k: np.load(output / (k + ".npy"), mmap_mode="r") for k in FIELDS}
    if any(len(v) != m["rows"] for v in d.values()):
        raise ValueError("compact row census")
    return d | meta


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("cache", type=Path)
    p.add_argument("dest", type=Path)
    p.add_argument("--panel", choices=tuple(enriched.TRAIN), required=True)
    a = p.parse_args()
    d = project(a.cache, a.dest, a.panel)
    print(a.panel, len(d["day"]), len(d["models"]), int(d["failure"].sum()), flush=True)
