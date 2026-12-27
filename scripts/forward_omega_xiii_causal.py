"""Forecast-style metric RCA check on preregistered later public dates. No protected claim.

Training labels from earlier dates only. Ranking and adjudication are distinct calls.
Raw inputs stay outside Git; the checked-in protocol supplies exact source checksums.
"""

from __future__ import annotations
import argparse
import hashlib
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.evaluation.capacity_witness import (
    apply_capacity_witness,
    capacity_witnesses,
)
from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case
from backend.evaluation.rca_research_baselines import baro_repro
from backend.evaluation.relative_causal_ranker import (
    SIGNALS,
    candidate_features,
    fit_ranker,
)
from backend.evaluation.shortlist_policy import guarded_shortlist
from scripts.qualify_omega_xiii_causal import XII, digest, paired, summarize
from scripts.replay_omega_xiii_causal import read_metrics
from scripts.run_titan_omega_xi_openrca import _load_records_for_date, PRE_S, POST_S
from scripts.run_titan_omega_xii_openrca import _record_ranking

PROTOCOL = ROOT / "docs/engineering/omega_xiii_rca/later_public_date_protocol.json"


def verified_held_sha(path: Path, receipt: dict[str, Any]) -> str:
    """Compare an immutable upstream LFS digest or a native Git-blob ID and size, then report SHA-256."""
    size = path.stat().st_size
    if not 0 < size <= 140_000_000 or receipt["bytes"] != size:
        raise ValueError("invalid held object length")
    strong = hashlib.sha256()
    obj = hashlib.sha1(
        b"blob " + str(size).encode() + b"\0", usedforsecurity=False
    )  # Git's content identity, not a signature.
    with path.open("rb") as stream:
        while chunk := stream.read(1 << 20):
            strong.update(chunk)
            obj.update(chunk)
    actual = strong.hexdigest()
    if receipt.get("sha256"):
        if receipt["sha256"] != actual:
            raise ValueError("held LFS digest mismatch")
    elif receipt["git_blob_oid"] != obj.hexdigest():
        raise ValueError("held Git object mismatch")
    return actual


def prepare(
    data: Path, system: str, date: str, spec: dict[str, str], record_sha: str
) -> list[dict[str, Any]]:
    path = data / system / "record.csv"
    if digest(path) != record_sha:
        raise ValueError("record checksum mismatch")
    names = sorted(spec)
    if not names or any(
        Path(n).name != n or not n.startswith("metric_") for n in names
    ):
        raise ValueError("invalid metric receipts")
    src = [data / (system + "_" + date) / n for n in names]
    for n, p in zip(names, src):
        if digest(p) != spec[n]:
            raise ValueError("metric checksum mismatch: " + n)
    with tempfile.TemporaryDirectory(prefix="omega13-forward-") as tmp:
        local = Path(tmp)
        (local / (system + "_record.csv")).symlink_to(path.resolve())
        cases, sha = _load_records_for_date(system, date, local)
    if sha != record_sha or not cases:
        raise ValueError("empty or inconsistent frozen records")
    # Labels and case IDs are retained only for scoring/split enforcement, not numeric feature inputs.
    return read_metrics(system, cases, src)


def run(data: Path, protocol_path: Path = PROTOCOL) -> dict[str, Any]:
    started = time.monotonic()
    protocol = json.loads(protocol_path.read_text())
    ref = json.loads(XII.read_text())["dataset_file_sha256"]
    cfg = {
        "v4": CausalEngineConfig.omega_xi_v4(),
        "v5": CausalEngineConfig.omega_xii_v5(),
        "v6_directional_peers": CausalEngineConfig.omega_xiii_v6(),
    }
    train = {}
    for key in sorted(
        {
            k
            for block in protocol["date_blocks"]
            for k in block["eligible_training_dates"]
        }
    ):
        sy, day = key.split("/")
        metrics = {f: sha for f, sha in ref[key].items() if f.startswith("metric_")}
        rows = prepare(data, sy, day, metrics, ref[sy + "/record.csv"])
        samples = []
        for c in rows:
            v4 = rank_causal_case(
                candidates=c["candidates"],
                series_by_column=c["series"],
                config=cfg["v4"],
            )
            x = candidate_features(c["candidates"], c["series"], v4["ranking"])
            samples.append((c["case_id"], c["inject_time"], x, c["root"]))
        train[key] = samples
        print("train", key, len(samples), flush=True)
    held_receipts = {}
    all_rows: dict[str, list[dict[str, Any]]] = {}
    folds = []
    for block in protocol["date_blocks"]:
        sy, day = block["system"], block["held_date"]
        selected = [
            k for k in ref if isinstance(ref[k], dict) and k.split("/")[1] < day
        ]
        if sorted(selected) != sorted(block["eligible_training_dates"]):
            raise ValueError("changed chronological split")
        samples = [s for key in selected for s in train[key]]
        model = fit_ranker((v, root) for _, _, v, root in samples)
        specs = {
            name: verified_held_sha(data / (sy + "_" + day) / name, receipt)
            for name, receipt in block["metric_sources"].items()
        }
        held_receipts[sy + "/" + day] = specs
        cases = prepare(
            data,
            sy,
            day,
            specs,
            block["record_sha256"],
        )
        test_ids = {r["case_id"] for r in cases}
        if sorted(test_ids) != sorted(block["held_case_ids"]) or len(cases) != len(
            test_ids
        ):
            raise ValueError("different held cohort")
        train_latest = max(t + POST_S for _, t, _, _ in samples)
        held_earliest = min(c["inject_time"] - PRE_S for c in cases)
        if train_latest >= held_earliest or any(
            i in test_ids for i, _, _, _ in samples
        ):
            raise ValueError("future or overlapping observation in training")
        folds.append(
            {
                "system": sy,
                "held_date": day,
                "train_case_ids": [s[0] for s in samples],
                "held_case_ids": sorted(test_ids),
                "last_training_observation_epoch": train_latest,
                "first_held_observation_epoch": held_earliest,
                "weights": dict(zip(SIGNALS, model.weights)),
            }
        )
        for c in cases:
            candidates, series = c["candidates"], c["series"]
            # No root, fault, case ID, timestamp, name of corpus/system or model choice goes to rank functions.
            predictions = {
                k: rank_causal_case(
                    candidates=candidates, series_by_column=series, config=cc
                )
                for k, cc in cfg.items()
            }
            v4 = predictions["v4"]
            features = candidate_features(candidates, series, v4["ranking"])
            ord7, abst, margin = model.rank(features, v4["ranking"])
            guarded = guarded_shortlist(
                v4["ranking"][:3], ord7[0] if ord7 else None, proposer_abstains=abst
            )
            ordg = [*guarded, *v4["ranking"][3:]]
            ord8, witness = apply_capacity_witness(
                v4["ranking"], capacity_witnesses(candidates, series)
            )
            predictions.update(
                {
                    "v7_forward_fit": {
                        "ranking": ord7,
                        "abstain": abst,
                        "confidence": 0.0,
                        "confidence_kind": "UNCALIBRATED_MARGIN_ONLY",
                        "rank_margin": margin,
                    },
                    "v7_forward_guarded": {
                        "ranking": ordg,
                        "abstain": v4["abstain"],
                        "confidence": v4["confidence"]
                        if ordg == v4["ranking"]
                        else 0.0,
                        **(
                            {}
                            if ordg == v4["ranking"]
                            else {"confidence_kind": "UNCALIBRATED_SHORTLIST_REORDER"}
                        ),
                    },
                    "v8_capacity_witness": {
                        "ranking": ord8,
                        "abstain": v4["abstain"],
                        "confidence": v4["confidence"] if witness is None else 0.0,
                        **(
                            {}
                            if witness is None
                            else {"confidence_kind": "UNCALIBRATED_MECHANISTIC_WITNESS"}
                        ),
                    },
                    "baro_style": {
                        "ranking": baro_repro(candidates, series),
                        "confidence_kind": "UNCALIBRATED_BASELINE",
                        "abstain": False,
                        "confidence": 0.0,
                    },
                }
            )
            # Only after each method has fixed its visible answer, join adjudication labels.
            for name, o in predictions.items():
                r = _record_ranking(
                    c, o["ranking"], abstain=o["abstain"], confidence=o["confidence"]
                )
                r.update(
                    {k: o[k] for k in ("confidence_kind", "rank_margin") if k in o}
                )
                all_rows.setdefault(name, []).append(r)
        print("held", sy, day, len(cases), flush=True)
    return {
        "scope": protocol["scope"],
        "protocol_sha256": digest(protocol_path),
        "benchmark": "public, injection-time-informed component diagnosis, metrics only",
        "raw_input_receipts": protocol["date_blocks"],
        "verified_held_sha256": held_receipts,
        "folds": folds,
        "per_case": all_rows,
        "summaries": {k: summarize(v) for k, v in all_rows.items()},
        "paired_vs_v4": {
            k: {
                a: b
                for a, b in paired(all_rows["v4"], v).items()
                if a
                in (
                    "positive_transfer_ids",
                    "negative_transfer_ids",
                    "actionable_top1_positive_transfer_ids",
                    "actionable_top1_negative_transfer_ids",
                )
            }
            for k, v in all_rows.items()
        },
        "seconds": round(time.monotonic() - started, 2),
        "external_production_qualified": False,
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data-dir", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    output = run(args.data_dir)
    args.out.write_text(
        json.dumps(output, indent=2, sort_keys=True, allow_nan=False) + "\n"
    )
    print(
        {
            k: (
                v["combined"]["forced_top1_hits"],
                v["combined"]["forced_top3_hits"],
                v["combined"]["n"],
            )
            for k, v in output["summaries"].items()
        }
    )


if __name__ == "__main__":
    main()
