"""Bounded external replay: fixed BGL training and policies, no Thunderbird tuning."""

import argparse
from collections import Counter, defaultdict
import gzip
import hashlib
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.evaluation.context_log_guard import (
    fit_context_certificates,
    guarded_decision,
)
from backend.telemetry_intelligence import sanitize_log_line
from scripts.run_omega_xiii_full_bgl import counts, digest, incumbent, line_channels

SHARD = "data/train-00000-of-00074.parquet"
REV = "6b4a6401591e85a534c401a49355553631133bd0"
MAX_ROWS = 1000000


def aggregate(parquet_path, manifest, out):
    from functools import lru_cache
    import pyarrow.parquet as pq

    source = json.loads(manifest.read_text())
    if (source["revision"], source["path"], source["bytes"]) != (REV, SHARD, 42704132):
        raise ValueError("not the preregistered external shard")
    with parquet_path.open("rb") as inp:
        if hashlib.file_digest(inp, "sha256").hexdigest() != source["sha256"]:
            raise ValueError("unexpected shard digest")
    inp = pq.ParquetFile(parquet_path)
    cols = inp.schema.names
    required = {"timestamp", "content", "label", "anomaly"}
    if not required.issubset(cols):
        raise ValueError("insufficient source annotations")
    wanted = [
        k
        for k in ("timestamp", "component", "content", "label", "anomaly")
        if k in cols
    ]
    windows = defaultdict(
        lambda: {
            "n": 0,
            "positive": False,
            "templates": Counter(),
            "components": Counter(),
        }
    )

    # Severe/normal level is not declared on this source: never infer a favorable level.
    @lru_cache(maxsize=32768)
    def normalize(comp, msg):
        return f" {comp[:64]} {sanitize_log_line(msg[:4096])}"

    seen = 0
    for batch in inp.iter_batches(columns=wanted, batch_size=16384, use_threads=False):
        batch = batch.slice(0, min(MAX_ROWS - seen, batch.num_rows))
        fields = {k: batch.column(i).to_pylist() for i, k in enumerate(wanted)}
        comps = fields.get("component", [None] * batch.num_rows)
        for stamp, comp, msg, ann, truth in zip(
            fields["timestamp"],
            comps,
            fields["content"],
            fields["label"],
            fields["anomaly"],
            strict=True,
        ):
            if truth not in (0, 1) or bool(truth) != (ann != "-"):
                raise ValueError("conflicting benchmark annotations")
            r = windows[int(stamp) // 300]
            r["n"] += 1
            r["positive"] |= bool(truth)
            c = str(comp or "")
            if c:
                r["components"][c] += 1
            r["templates"][normalize(c, str(msg or ""))] += 1
        seen += batch.num_rows
        if seen == MAX_ROWS:
            break
    if seen != min(MAX_ROWS, inp.metadata.num_rows):
        raise ValueError("incomplete row prefix")
    keys = sorted(windows)[1:-1]
    rows = [
        {
            "id": k,
            "label_is_anomaly": windows[k]["positive"],
            "lines": windows[k]["n"],
            "templates": windows[k]["templates"].most_common(),
            "distinct_templates": len(windows[k]["templates"]),
            "distinct_nodes_capped": 0,
            "components": windows[k]["components"],
            "levels": {},
            "subsystems": {},
        }
        for k in keys
    ]
    with gzip.open(out, "wt", compresslevel=1) as f:
        json.dump(
            {"source": source, "n_rows": seen, "schema": cols, "buckets": rows}, f
        )


def score(bgl, external, report_dir):
    with gzip.open(bgl, "rt") as f:
        doc = json.load(f)
    with gzip.open(external, "rt") as f:
        ex = json.load(f)
    rows = doc["buckets"]
    n = len(rows)
    train, val = rows[: n // 2], rows[n // 2 : int(0.7 * n)]
    test = ex["buckets"]
    for r in train + val + test:
        r["top_templates"] = dict(r["templates"][:12])
    baseline = json.loads(
        (report_dir / "TITAN_OMEGA_XIII_BGL_FULL_ARCHIVE_PAIRED.json").read_text()
    )
    guard = json.loads(
        (report_dir / "TITAN_OMEGA_XIII_BGL_CONTEXT_GUARD.json").read_text()
    )
    name, rr, (_, ts) = incumbent(train, val, test)
    if name != baseline["incumbent"]["selected"]:
        raise ValueError("BGL incumbent selection did not reproduce")
    icut = baseline["incumbent"]["candidates"][name]["threshold"]
    if not np.isclose(rr[name]["threshold"], icut, rtol=1e-10):
        raise ValueError("BGL calibration mismatch")
    base = ts >= icut
    texts = sorted({t for r in test for t, _ in r["templates"]})
    ls, _ = line_channels(doc["dev_line_counts"], texts)
    channels = np.column_stack(
        ([np.max([ls[t] for t, _ in r["templates"]], axis=0) for r in test], ts)
    )
    selection = baseline["candidate"]["selected"]
    w = selection["weights"]
    line = channels @ w / sum(w) >= selection["threshold"]
    table = fit_context_certificates(doc["dev_line_counts"], train)
    policy = guard["selected"]["policy"]
    cp = (
        np.array(
            [
                guarded_decision(b, (s for s, _ in r["templates"]), table, **policy)
                for b, r in zip(base, test)
            ],
            dtype=bool,
        )
        if policy
        else base
    )
    truth = np.array([r["label_is_anomaly"] for r in test], dtype=int)

    def evaluated(pred):
        result = counts(truth, pred)
        if not truth.any():
            result["recall"] = None
        if not pred.any():
            result["precision"] = None
        if not (truth == 0).any():
            result["fpr"] = None
        return result

    return {
        "schema": "opsblaze/external-thunderbird-fixed-bgl-transfer-v1",
        "upstream": "https://huggingface.co/datasets/logfit-project/Thunderbird/tree/"
        + REV,
        "source": ex["source"],
        "dataset_license": "HF other; original LogHub academic/research use. No raw records redistributed.",
        "test_protocol": "First 1,000,000 rows or whole first shard if smaller; nonempty UTC five-minute buckets, excluding two boundary buckets. Selection fixed before looking at source outcomes. Models and operating points frozen on BGL only. No external retraining, threshold selection or row filtering by label.",
        "raw_rows_read": ex["n_rows"],
        "evaluated_windows": len(test),
        "evaluated_rows": sum(r["lines"] for r in test),
        "positive_windows": int(truth.sum()),
        "id_sha256": digest([r["id"] for r in test]),
        "schema_columns": ex["schema"],
        "incumbent": evaluated(base),
        "historical_line_candidate": evaluated(line),
        "historical_context_guard": evaluated(cp),
        "limitations": [
            "Only a prefix of one of 74 shards, not all Thunderbird, not production monitoring. Missing BGL severity, subsystem and node-diversity channels are explicitly unavailable rather than guessed; baseline numeric delegates its normal zero/default behavior.",
            "Origin is a different HPC system under the same publicly curated collection, not a blinded organizational incident study. Undefined class-conditional rates are null, never called zero-error guarantees.",
        ],
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    s = p.add_subparsers(dest="stage", required=True)
    a = s.add_parser("aggregate")
    a.add_argument("parquet", type=Path)
    a.add_argument("manifest", type=Path)
    a.add_argument("out", type=Path)
    f = s.add_parser("score")
    f.add_argument("bgl", type=Path)
    f.add_argument("external", type=Path)
    f.add_argument("reports", type=Path)
    f.add_argument("out", type=Path)
    args = p.parse_args()
    if args.stage == "aggregate":
        aggregate(args.parquet, args.manifest, args.out)
    else:
        res = score(args.bgl, args.external, args.reports)
        args.out.write_text(json.dumps(res, indent=2, allow_nan=False) + "\n")
        print(
            res["evaluated_windows"],
            res["positive_windows"],
            res["incumbent"],
            res["historical_line_candidate"],
            res["historical_context_guard"],
        )
