"""Replay fused metric anomaly proposals against the actual multimodal shortlist and cohort.

Provides date-level raw records and per-case source attribution. A comparator is never
matched across different rosters, even if their cardinalities happen to be identical.
"""

from __future__ import annotations
import argparse
import hashlib
import json
import sys
import tempfile
import time
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case
from backend.evaluation.deployment_witness import reorder
from backend.evaluation.shortlist_policy import guarded_shortlist
from scripts.official_omega_xiii_baro import official, rank
from scripts.qualify_omega_xiii_causal import XII, digest
from scripts.run_titan_omega_xi_openrca import (
    _load_records_for_date,
    _extract_telecom_date_cases,
)
from scripts.run_titan_omega_xii_openrca import _record_ranking
from scripts.study_omega_xiii_shortlist import (
    NEW,
    _emit,
    supplied_ownership,
    summarize_pairs,
)


def run(data, workbook, source, target):
    start = time.monotonic()
    ref = json.loads(XII.read_text())["dataset_file_sha256"]
    spec = json.loads(NEW.read_text())
    inventory = supplied_ownership(workbook, spec)
    method = official(source)
    dest = target
    dest.mkdir(exist_ok=True, parents=True)
    allrows = {
        k: []
        for k in (
            "v4",
            "v5",
            "published_baro_metric_only",
            "published_baro_guarded_multimodal",
            "deployment_witness_multimodal",
        )
    }
    records = {}
    for key in sorted(
        (k for k in ref if k.startswith("Telecom/") and isinstance(ref[k], dict)),
        reverse=True,
    ):
        _, date = key.split("/")
        local = data / ("Telecom_" + date)
        expected = ref[key]
        rec = data / "Telecom/record.csv"
        if digest(rec) != ref["Telecom/record.csv"]:
            raise ValueError("frozen case record changed")
        with tempfile.TemporaryDirectory(prefix="omega13-telecom-full-") as t:
            tmp = Path(t)
            (tmp / "Telecom_record.csv").symlink_to(rec.resolve())
            cases, rec_sha = _load_records_for_date("Telecom", date, tmp)

            def from_local(url, p, *, local=local, expected=expected):
                name = Path(urlsplit(url).path).name
                if name not in expected or p.name != name:
                    raise ValueError("unexpected raw source")
                actual = digest(local / name)
                if actual != expected[name]:
                    raise ValueError("input identity mismatch")
                p.symlink_to((local / name).resolve())
                return actual

            built, observed = _extract_telecom_date_cases(
                date, cases, tmp, fetch=from_local
            )
            if expected != observed or rec_sha != ref["Telecom/record.csv"]:
                raise ValueError("partial data")
        rows = {k: [] for k in allrows}
        for c in built:
            names, series = c["candidates"], c["series"]
            args = {
                "candidates": names,
                "series_by_column": series,
                "log_v2": c["log_v2"],
                "trace_v2": c["trace_v2"],
            }
            v4 = rank_causal_case(config=CausalEngineConfig.omega_xi_v4(), **args)
            v5 = rank_causal_case(config=CausalEngineConfig.omega_xii_v5(), **args)
            v = v4["ranking"]
            op, abst, n = rank(names, series, method)
            guarded = [
                *guarded_shortlist(
                    v[:3], op[0] if op else None, proposer_abstains=abst
                ),
                *v[3:],
            ]
            topo, w = reorder(v, series, inventory)
            cohort = hashlib.sha256(
                json.dumps(
                    sorted(names), ensure_ascii=False, separators=(",", ":")
                ).encode()
            ).hexdigest()
            rows["v4"].append(_emit(c, v, v4, False, cohort))
            rows["v5"].append(_emit(c, v5["ranking"], v5, False, cohort))
            rows["published_baro_metric_only"].append(
                {
                    **_record_ranking(c, op, confidence=0.0, abstain=abst),
                    "candidate_set_sha256": cohort,
                    "scored_entities": n,
                    "confidence_kind": "UNCALIBRATED_BASELINE",
                }
            )
            rows["published_baro_guarded_multimodal"].append(
                _emit(c, guarded, v4, guarded != v, cohort)
            )
            rows["deployment_witness_multimodal"].append(
                {
                    **_emit(c, topo, v4, topo != v, cohort),
                    "witness": asdict(w) if w else None,
                }
            )
        for k, vals in rows.items():
            allrows[k].extend(vals)
        records[key] = observed
        with (dest / (date + ".tmp")).open("w") as f:
            json.dump(
                {"date": key, "source_sha256": observed, "per_case": rows},
                f,
                allow_nan=False,
            )
        (dest / (date + ".tmp")).replace(dest / (date + ".json"))
        print(
            "date",
            date,
            len(built),
            {
                k: v["measures"]["combined"]["forced_top1_hits"]
                for k, v in summarize_pairs(rows).items()
            },
            flush=True,
        )
    out = {
        "scope": "exposed_telecom_full_16",
        "source_sha256": records | {"Telecom/record.csv": ref["Telecom/record.csv"]},
        "per_case": allrows,
        "results": summarize_pairs(allrows),
        "seconds": round(time.monotonic() - start, 2),
        "serving_or_external_qualified": False,
    }
    (dest / "all16.json").write_text(
        json.dumps(out, indent=2, sort_keys=True, allow_nan=False) + "\n"
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for k in ("data-dir", "workbook", "upstream-source", "output-dir"):
        p.add_argument("--" + k, required=True, type=Path)
    a = p.parse_args()
    run(a.data_dir, a.workbook, a.upstream_source, a.output_dir)
