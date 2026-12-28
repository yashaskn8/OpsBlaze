"""Custodian-only source projection. Do not publish secret, input tables, or keys."""

import argparse
import hashlib
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

FIELDS = {
    "logs": ("level", "service_name", "trace_id", "span_id", "attr.template_id"),
    "metrics": ("service_name", "metric", "value"),
    "metrics_sum": ("service_name", "metric", "value"),
    "metrics_histogram": ("service_name", "metric", "count", "sum", "min", "max"),
    "traces": (
        "service_name",
        "trace_id",
        "span_id",
        "parent_span_id",
        "span_name",
        "duration",
        "attr.status_code",
        "attr.http.response.status_code",
        "attr.span_kind",
    ),
}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pseudonym(secret, scope, value):
    return (
        None
        if value is None
        else "s"
        + hashlib.blake2s(
            (scope + "\0" + str(value)).encode(), key=secret, digest_size=12
        ).hexdigest()
    )


def timestamp_ns(values):
    if not pa.types.is_timestamp(values.type) or values.type.tz != "UTC":
        raise ValueError("non-UTC or non-timestamp observation")
    return pc.cast(
        pc.cast(values, pa.timestamp("ns", tz="UTC"), safe=True), pa.int64(), safe=True
    )


def alias(values, key, scope):
    encoded = (
        pc.dictionary_encode(values).combine_chunks()
        if isinstance(values, pa.ChunkedArray)
        else pc.dictionary_encode(values)
    )
    new = pa.array(
        [pseudonym(key, scope, v) for v in encoded.dictionary.to_pylist()],
        type=pa.string(),
    )
    return pc.take(new, encoded.indices)


def project_case(cache, item, key, *, w4_only=False, w1_only=False):
    if w1_only and w4_only:
        raise ValueError("conflicting projection targets")
    src = cache / "ops2-raw" / item["id"]
    if not (src / "READY").is_file():
        raise ValueError("incomplete source")
    w1 = cache / "ops2-w1" / item["split"] / item["id"]
    if not w4_only:
        w1.mkdir(parents=True, exist_ok=True)
    results = []
    for phase in ("normal", "abnormal"):
        minima = []
        ends = []
        tables = {}
        for modality, columns in FIELDS.items():
            f = src / f"{phase}_{modality}.parquet"
            schema = pq.ParquetFile(f).schema_arrow
            mandatory = ("time", "service_name")
            if not all(v in schema.names for v in mandatory):
                raise ValueError("missing time/entity")
            # Optional publisher fields may be absent. Keep explicit nulls.
            t = pq.read_table(
                f,
                columns=["time", *(v for v in columns if v in schema.names)],
                use_threads=False,
            )
            ns = timestamp_ns(t["time"])
            lim = pc.min_max(ns).as_py()
            if lim["min"] is not None:
                minima.append(lim["min"])
                ends.append(lim["max"])
            tables[modality] = (t, ns, str(t["time"].type))
        if not minima:
            raise ValueError("all source streams empty")
        origin = min(minima)
        if max(ends) - origin > 4096 * 5_000_000_000:
            raise ValueError("source phase too long for frozen evaluator budget")
        window_id = pseudonym(key, "w4_window:" + item["id"], phase)
        w4 = cache / "ops2-w4" / item["split"] / window_id
        if item["split"] != "exposed_dev" and not w1_only:
            w4.mkdir(parents=True, exist_ok=True)
        row = {
            "window_id": window_id,
            "split": item["split"],
            "system": item["system"],
            "system_group": item["system"],
        }
        receipt = {"case_id": item["id"], "phase": phase, "window": row, "files": []}
        for modality, (t, ns, time_type) in tables.items():
            time = pc.subtract(ns, pa.scalar(origin, type=pa.int64()))
            body = {
                c: t[c] if c in t.column_names else pa.nulls(len(t))
                for c in FIELDS[modality]
            }
            for target, directory, scope in (
                ("w1", w1, "w1:" + item["id"]),
                ("w4", w4, "w4:" + item["system"]),
            ):
                if (target == "w1" and w4_only) or (
                    target == "w4" and (w1_only or item["split"] == "exposed_dev")
                ):
                    continue
                data = {"time_ns": time}
                for c, v in body.items():
                    name = "operation_id" if c == "span_name" else c
                    if c in {
                        "service_name",
                        "trace_id",
                        "span_id",
                        "parent_span_id",
                        "span_name",
                        "attr.template_id",
                    }:
                        # Parent span and span ID must share namespace.
                        tag = "span" if c in {"span_id", "parent_span_id"} else c
                        if c == "parent_span_id" and not pa.types.is_null(v.type):
                            # The publisher uses literal empty string for explicit entry spans.
                            # Do not reinterpret nonempty unresolved parent IDs as roots.
                            v = pc.if_else(
                                pc.equal(v, ""), pa.scalar(None, type=v.type), v
                            )
                        data[name] = alias(v, key, scope + ":" + tag)
                    else:
                        data[name] = v
                if (
                    modality == "traces"
                    and not pa.types.is_integer(data["duration"].type)
                    and not pa.types.is_null(data["duration"].type)
                ):
                    raise ValueError("invalid trace duration representation")
                projected = pa.table(data)
                if target == "w4":
                    projected = projected.filter(
                        pc.and_kleene(
                            pc.greater_equal(projected["time_ns"], 0),
                            pc.less(projected["time_ns"], 60_000_000_000),
                        )
                    )
                dest = directory / (
                    f"{phase}_{modality}.parquet"
                    if target == "w1"
                    else f"{modality}.parquet"
                )
                pq.write_table(projected, dest, compression="zstd", use_dictionary=True)
                receipt["files"].append(
                    {
                        "modality": modality,
                        "target": target,
                        "raw_rows": len(t),
                        "projected_rows": len(projected),
                        "source_time_type": time_type,
                        "sha256": sha(dest),
                    }
                )
        results.append(receipt)
        if item["split"] != "exposed_dev" and not w1_only:
            (w4 / "READY").touch()
    if not w4_only:
        (w1 / "READY").touch()
    return results


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("cache", type=Path)
    targets = p.add_mutually_exclusive_group()
    targets.add_argument("--w4-only", action="store_true")
    targets.add_argument("--w1-only", action="store_true")
    a = p.parse_args()
    c = a.cache
    keyfile = c / "ops2_projection.secret"
    if not keyfile.exists():
        import secrets

        keyfile.write_bytes(secrets.token_bytes(32))
        keyfile.chmod(0o600)
    key = keyfile.read_bytes()
    roster = json.loads((c / "ops2_roster.json").read_text())
    out = c / (
        "ops2_w1_projection_receipts" if a.w1_only else "ops2_projection_receipts"
    )
    out.mkdir(exist_ok=True)
    for r in roster:
        dest = out / (r["id"] + ".json")
        if dest.exists() or not (c / "ops2-raw" / r["id"] / "READY").exists():
            continue
        try:
            rows = project_case(c, r, key, w4_only=a.w4_only, w1_only=a.w1_only)
            dest.write_text(json.dumps(rows, sort_keys=True))
            print("PROJECTED", r["split"], r["id"], flush=True)
        except (ValueError, pa.ArrowException) as e:
            print("BLOCKED", r["id"], str(e), flush=True)
    if a.w1_only:
        return
    complete = [json.loads(v.read_text()) for v in out.glob("*.json")]
    entries = [
        {**r["window"], "system_group": r["window"]["system"]}
        for case in complete
        for r in case
        if r["window"]["split"] != "exposed_dev"
    ]
    windows = c / "ops2-w4"
    windows.mkdir(exist_ok=True)
    (windows / "manifest.json").write_text(
        json.dumps(sorted(entries, key=lambda v: v["window_id"]))
    )
    dev = [
        {
            "window_id": r["window"]["window_id"],
            "dev_case_id": r["case_id"],
            "incident": r["phase"] == "abnormal",
            "system_group": r["window"]["system"],
        }
        for case in complete
        for r in case
        if r["window"]["split"] == "dev"
    ]
    (c / "ops2_w4_dev_labels.json").write_text(
        json.dumps(sorted(dev, key=lambda row: row["window_id"]))
    )


if __name__ == "__main__":
    main()
