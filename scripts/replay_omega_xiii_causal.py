"""Hash-pinned local OpenRCA replay. Never infer ground truth from a component name.

Input directory layout: <system>/record.csv, <system>_<date>/{metric_*,log_service,trace_span}.csv.
The metrics-only mode deliberately reports a separate ablation population; it must never
be substituted for full multimodal, injection-time-informed historical component ranking.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
import tempfile
import hashlib
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.evaluation.capacity_witness import (
    apply_capacity_witness,
    capacity_witnesses,
)
from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case
from backend.evaluation.rca_research_baselines import baro_repro
from backend.evaluation.relative_causal_ranker import (
    candidate_features,
    fit_ranker,
    SIGNALS,
    L2,
    EPOCHS,
)
from scripts.qualify_omega_xiii_causal import XII, digest, paired, summarize
from scripts.run_titan_omega_xi_openrca import (
    BIN_S,
    DEFAULT_DATES,
    POST_S,
    PRE_S,
    _extract_bank_date_cases,
    _extract_telecom_date_cases,
    _load_records_for_date,
)
from scripts.run_titan_omega_xii_openrca import _record_ranking


def read_metrics(
    system: str, cases: list[dict[str, Any]], sources: list[Path]
) -> list[dict[str, Any]]:
    """Reproduce the XI binning and local sensor grouping, retaining only metric-observed candidates."""
    # Sparse sums rather than retained raw values: memory proportional to case/sensor/bin count.
    bins: list[dict[str, dict[int, list[float]]]] = [defaultdict(dict) for _ in cases]
    actors: list[set[str]] = [set() for _ in cases]
    windows = [(r["inject_time"] - PRE_S, r["inject_time"] + POST_S) for r in cases]
    for path in sources:
        with path.open(encoding="utf-8-sig", newline="") as f:
            it = csv.reader(f)
            header = next(it)
            ix = {k: i for i, k in enumerate(header)}
            ix_s, ix_t, ix_v = ix["cmdb_id"], ix["timestamp"], ix["value"]
            ix_k = ix.get("name", ix.get("kpi_name"))
            ix_id = ix.get("itemid") if system == "Telecom" else None
            bucket = None
            active = []
            for row in it:
                try:
                    t = float(row[ix_t])
                    v = float(row[ix_v])
                    if t > 1e12:
                        t /= 1000
                    if not math.isfinite(t) or not math.isfinite(v):
                        continue
                    svc = row[ix_s].strip()
                    k = row[ix_k].strip() if ix_k is not None else "kpi"
                    if ix_id is not None and row[ix_id].strip():
                        k += "_" + row[ix_id].strip()
                except (ValueError, IndexError):
                    continue
                # Recompute on each new timestamp. Input order is not assumed globally monotone.
                if t != bucket:
                    active = [
                        (i, int((t - w0) // BIN_S))
                        for i, (w0, w1) in enumerate(windows)
                        if w0 <= t <= w1
                    ]
                    bucket = t
                col = svc + "_" + k
                for i, b in active:
                    p = bins[i][col].setdefault(b, [0.0, 0.0])
                    p[0] += v
                    p[1] += 1
                    actors[i].add(svc)
    result = []
    for i, c in enumerate(cases):
        series = {}
        for col, bmap in bins[i].items():
            pre = [bmap[b][0] / bmap[b][1] for b in range(PRE_S // BIN_S) if b in bmap]
            post = [
                bmap[b][0] / bmap[b][1]
                for b in range(PRE_S // BIN_S, (PRE_S + POST_S) // BIN_S)
                if b in bmap
            ]
            if len(pre) >= 5 and len(post) >= 5:
                series[col] = (pre, post)
        result.append(
            {
                **c,
                "series": series,
                "candidates": sorted(actors[i]),
                "log_v2": None,
                "trace_v2": None,
                "telemetry_counts": {
                    "metric_series": len(series),
                    "pre_logs": 0,
                    "post_logs": 0,
                    "pre_traces": 0,
                    "post_traces": 0,
                },
            }
        )
    return result


def crossfit(examples):
    """Leave one whole incident date out; fit no choices or calibrator on that date."""
    if len({e["case"]["case_id"] for e in examples}) != len(examples):
        raise ValueError("repeated case in crossfit")
    dates = sorted({e["case"]["date"] for e in examples})
    if len(dates) < 2:
        return [], []
    rows = []
    folds = []
    for date in dates:
        train = [e for e in examples if e["case"]["date"] != date]
        test = [e for e in examples if e["case"]["date"] == date]
        model = fit_ranker((e["features"], e["case"]["root"]) for e in train)
        for e in test:
            ranking, abstain, margin = model.rank(e["features"], e["incumbent"])
            r = _record_ranking(e["case"], ranking, confidence=0.0, abstain=abstain)
            if "candidate_set_sha256" in e["case"]:
                r["candidate_set_sha256"] = e["case"]["candidate_set_sha256"]
            r["rank_margin"] = margin
            r["confidence_kind"] = "UNCALIBRATED_MARGIN_ONLY"
            rows.append(r)
        folds.append(
            {
                "test_date": date,
                "train_dates": sorted(set(dates) - {date}),
                "train_case_ids": [e["case"]["case_id"] for e in train],
                "test_case_ids": [e["case"]["case_id"] for e in test],
                "weights": dict(zip(SIGNALS, model.weights)),
                "epochs": EPOCHS,
                "l2": L2,
            }
        )
    return rows, folds


def run(
    data: Path,
    dates: list[tuple[str, str]],
    scope: str,
    *,
    candidate: bool = True,
    wait_seconds: int = 0,
    checkpoint_dir: Path | None = None,
) -> dict[str, Any]:
    if type(wait_seconds) is not int or not 0 <= wait_seconds <= 7200:
        raise ValueError("invalid bounded input wait")
    if scope not in ("metrics", "full") or not dates or len(set(dates)) != len(dates):
        raise ValueError("invalid evaluation scope or repeated dates")
    deadline = time.monotonic() + wait_seconds
    ref = json.loads(XII.read_text())["dataset_file_sha256"]
    inputs = {}
    start = time.monotonic()
    configs = {
        "v4": CausalEngineConfig.omega_xi_v4(),
        "v5": CausalEngineConfig.omega_xii_v5(),
    }
    if candidate:
        configs["v6_directional_peers"] = CausalEngineConfig.omega_xiii_v6()
    rows: dict[str, list[dict[str, Any]]] = {
        key: [] for key in (*configs, "baro_style")
    }
    if candidate:
        rows["v8_capacity_witness"] = []
    examples = []
    folds = []
    for system, date in dates:
        if (system, date) not in DEFAULT_DATES:
            raise ValueError("unknown date in frozen contract")
        rec_path = data / system / "record.csv"
        expected = ref[system + "/record.csv"]
        if digest(rec_path) != expected:
            raise ValueError("record SHA mismatch")
        inputs[system + "/record.csv"] = expected
        date_key = system + "/" + date
        shas = ref[date_key]
        local = data / (system + "_" + date)
        needed = [k for k in shas if scope == "full" or k.startswith("metric_")]
        for name in needed:
            while (
                wait_seconds
                and not (local / name).is_file()
                and time.monotonic() < deadline
            ):
                time.sleep(min(2.0, max(0.01, deadline - time.monotonic())))
            if digest(local / name) != shas[name]:
                raise ValueError("telemetry SHA mismatch: " + name)
            inputs[date_key + "/" + name] = shas[name]
        # Only these preverified source files can be supplied to the original extraction code.
        with tempfile.TemporaryDirectory(prefix="omega13-rca-replay-") as td:
            dest = Path(td)
            (dest / (system + "_record.csv")).symlink_to(rec_path.resolve())
            cases, rec_sha = _load_records_for_date(system, date, dest)
            if rec_sha != expected or not cases:
                raise ValueError("record population empty or modified")
            if scope == "metrics":
                built = read_metrics(system, cases, [local / k for k in needed])
            else:

                def local_fetch(
                    url: str, destination: Path, *, shas=shas, local=local
                ) -> str:
                    name = destination.name
                    if name not in shas:
                        raise ValueError("file outside frozen manifest")
                    destination.symlink_to((local / name).resolve())
                    return shas[name]

                extract = (
                    _extract_bank_date_cases
                    if system == "Bank"
                    else _extract_telecom_date_cases
                )
                built, observed = extract(date, cases, dest, fetch=local_fetch)
                if observed != shas:
                    raise ValueError("partial multimodal input or changed source")
        for c in built:
            # Scoring metadata and labels never reach rank_causal_case/baro_repro.
            args = {
                "candidates": c["candidates"],
                "series_by_column": c["series"],
                "log_v2": c["log_v2"],
                "trace_v2": c["trace_v2"],
            }
            for key, cfg in configs.items():
                o = rank_causal_case(config=cfg, **args)
                if candidate and key == "v4":
                    cap_rank, proof = apply_capacity_witness(
                        o["ranking"], capacity_witnesses(c["candidates"], c["series"])
                    )
                    cap = _record_ranking(
                        c,
                        cap_rank,
                        confidence=o["confidence"] if proof is None else 0.0,
                        abstain=o["abstain"],
                    )
                    if proof is not None:
                        cap["capacity_witness"] = {
                            "entity": proof.entity,
                            "family": proof.family,
                            "pre_fraction": proof.pre_fraction,
                            "post_fraction": proof.post_fraction,
                        }
                        cap["confidence_kind"] = "UNCALIBRATED_MECHANISTIC_WITNESS"
                    rows["v8_capacity_witness"].append(cap)
                    v = candidate_features(c["candidates"], c["series"], o["ranking"])
                    # Keep only scoring metadata, never raw feature matrices in the report.
                    label = {
                        k: c[k]
                        for k in (
                            "case_id",
                            "system",
                            "date",
                            "fault",
                            "root",
                            "candidates",
                            "telemetry_counts",
                        )
                    }
                    examples.append(
                        {"case": label, "features": v, "incumbent": o["ranking"]}
                    )
                rows[key].append(
                    _record_ranking(
                        c,
                        o["ranking"],
                        confidence=o["confidence"],
                        abstain=o["abstain"],
                    )
                )
            ranking = baro_repro(c["candidates"], c["series"])
            rows["baro_style"].append(
                _record_ranking(c, ranking, confidence=0.0, abstain=False)
            )
        # Record a per-case cohort fingerprint even when two rosters have the same count.
        for incident in built:
            encoded = json.dumps(
                sorted(incident["candidates"]),
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode()
            fingerprint = hashlib.sha256(encoded).hexdigest()
            for vals in rows.values():
                for rec in reversed(vals):
                    if rec["case_id"] == incident["case_id"]:
                        rec["candidate_set_sha256"] = fingerprint
                        break
            for example in reversed(examples):
                if example["case"]["case_id"] == incident["case_id"]:
                    example["case"]["candidate_set_sha256"] = fingerprint
                    break
        if checkpoint_dir is not None:
            checkpoint_dir.mkdir(exist_ok=True, parents=True)
            path = checkpoint_dir / (system + "_" + date + ".json")
            tmp = path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(
                    {
                        "scope": scope,
                        "date": date_key,
                        "source_sha256": {
                            k: v
                            for k, v in inputs.items()
                            if k.startswith(date_key + "/")
                            or k == system + "/record.csv"
                        },
                        "per_case": {
                            k: [
                                r
                                for r in vals
                                if r["system"] == system and r["date"] == date
                            ]
                            for k, vals in rows.items()
                        },
                    },
                    allow_nan=False,
                )
            )
            tmp.replace(path)
        print(system, date, len(built), flush=True)
    learned, folds = crossfit(examples) if examples else ([], [])
    if learned:
        rows["v7_pairwise_date_crossfit"] = learned
    return {
        "pairwise_folds": folds,
        "scope": scope,
        "population": "EXPOSED, timestamp-informed component localization; no independent qualification",
        "computed_from": "fresh local scorer and checksum-verified historical observations",
        "raw_input_sha256": inputs,
        "origin_dataset": "https://github.com/microsoft/OpenRCA",
        "dates": [s + "/" + d for s, d in dates],
        "summaries": {k: summarize(v) for k, v in rows.items()},
        "comparisons": {
            k: paired(rows["v4"], rows[k])
            for k in rows
            if k not in ("v4", "baro_style")
        },
        "per_case": rows,
        "seconds": round(time.monotonic() - start, 2),
        "replay_script_sha256": digest(Path(__file__)),
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data-dir", required=True, type=Path)
    p.add_argument(
        "--dates", nargs="+", default=[s + ":" + d for s, d in DEFAULT_DATES]
    )
    p.add_argument("--scope", choices=["full", "metrics"], default="full")
    p.add_argument("--baseline-only", action="store_true")
    p.add_argument(
        "--wait-seconds",
        type=int,
        default=0,
        help="bounded total input-readiness wait; never waive SHA checks",
    )
    p.add_argument(
        "--checkpoint-dir",
        type=Path,
        help="save numeric predictions after each fully replayed date; not a CV result",
    )
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    dates = [tuple(s.split(":")) for s in a.dates]
    if len(set(dates)) != len(dates):
        raise ValueError("duplicate evaluation dates")
    report = run(
        a.data_dir.resolve(),
        dates,
        a.scope,
        candidate=not a.baseline_only,
        wait_seconds=a.wait_seconds,
        checkpoint_dir=a.checkpoint_dir,
    )
    a.out.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(json.dumps({k: v["combined"] for k, v in report["summaries"].items()}))


if __name__ == "__main__":
    main()
