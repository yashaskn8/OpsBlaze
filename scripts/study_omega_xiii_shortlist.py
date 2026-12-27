"""Local-only paired topology/BARO study. No ranking function receives benchmark labels or case IDs."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case
from backend.evaluation.deployment_witness import reorder
from backend.evaluation.shortlist_policy import guarded_shortlist
from scripts.forward_omega_xiii_causal import prepare, verified_held_sha
from scripts.official_omega_xiii_baro import official, rank
from scripts.qualify_omega_xiii_causal import digest, paired, summarize
from scripts.run_titan_omega_xii_openrca import _record_ranking

PROOFS = ROOT / "docs/engineering/omega_xiii_rca"
NEW = PROOFS / "deployment_witness_protocol.json"
PREVIOUS = PROOFS / "later_public_date_protocol.json"


def supplied_ownership(path: Path, spec: dict) -> list[tuple[str, str]]:
    from openpyxl import load_workbook

    if (
        path.stat().st_size > 1 << 20
        or digest(path) != spec["deployment_workbook_sha256"]
    ):
        raise ValueError("unverified public deployment source")
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        rows = wb["Sheet1"].iter_rows(max_row=250, max_col=5, values_only=True)
        if tuple(next(rows)) != ("Type", "Number", "Host", "Name", "From (containers)"):
            raise ValueError("unknown ownership sheet schema")
        # Explicit cells only; do not infer undocumented database or service ownership.
        edges = [(r[2], r[3]) for r in rows if r[2] and r[3]]
    finally:
        wb.close()
    if len(edges) != 20 or len(set(edges)) != 20:
        raise ValueError("deployment workbook edge coverage changed")
    return edges


def _emit(c, ranking, incumbent, changed, scope):
    out = _record_ranking(
        c,
        ranking,
        confidence=0.0 if changed else incumbent["confidence"],
        abstain=incumbent["abstain"],
    )
    out["confidence_kind"] = (
        "UNCALIBRATED_SHORTLIST_REORDER" if changed else "INCUMBENT_UNCHANGED"
    )
    out["candidate_set_sha256"] = scope
    return out


def summarize_pairs(rows):
    base = rows["v4"]
    return {
        k: {"measures": summarize(v), "paired_vs_v4": paired(base, v)}
        for k, v in rows.items()
    }


def exposed_fusion():
    base = json.loads((PROOFS / "replay_metrics_all5.json").read_text())["per_case"][
        "v4"
    ]
    official_rows = json.loads((PROOFS / "official_rcaeval_baro.json").read_text())[
        "per_case"
    ]
    paired(base, official_rows)
    op = {r["case_id"]: r for r in official_rows}
    out = []
    for x in base:
        b = op[x["case_id"]]
        if (
            not x.get("candidate_set_sha256")
            or b["candidate_set_sha256"] != x["candidate_set_sha256"]
        ):
            raise ValueError("unmatched scored candidate roster")
        order = guarded_shortlist(x["top3"], b["top1"], proposer_abstains=b["abstain"])
        root = x["root"]
        out.append(
            {
                **x,
                "rank": order.index(root) + 1 if root in order else x["rank"],
                "top3": order,
                "top1": order[0],
                "confidence": x["confidence"] if order == x["top3"] else 0.0,
                "confidence_kind": "UNCALIBRATED_SHORTLIST_REORDER"
                if order != x["top3"]
                else "INCUMBENT_UNCHANGED",
            }
        )
    return {"v4": base, "official_baro": official_rows, "baro_guarded": out}


def study(data, workbook, source, mode):
    start = time.monotonic()
    spec = json.loads(NEW.read_text())
    inventory = supplied_ownership(workbook, spec)
    reg = NEW if mode == "next_telecom_3" else PREVIOUS
    blocks = json.loads(reg.read_text())["date_blocks"]
    method = official(source)
    rows = {
        k: [] for k in ("v4", "official_baro", "baro_guarded", "deployment_witness")
    }
    receipts = {}
    for b in blocks:
        sy, day = b["system"], b["held_date"]
        metric = {
            n: verified_held_sha(data / (sy + "_" + day) / n, pin)
            for n, pin in b["metric_sources"].items()
        }
        receipts[sy + "/" + day] = metric
        cases = prepare(data, sy, day, metric, b["record_sha256"])
        if sorted(c["case_id"] for c in cases) != sorted(b["held_case_ids"]):
            raise ValueError("incomplete date block")
        for c in cases:
            names, series = c["candidates"], c["series"]
            v = rank_causal_case(
                candidates=names,
                series_by_column=series,
                config=CausalEngineConfig.omega_xi_v4(),
            )
            inc = v["ranking"]
            order, abst, n_scored = rank(names, series, method)
            guarded = [
                *guarded_shortlist(
                    inc[:3], order[0] if order else None, proposer_abstains=abst
                ),
                *inc[3:],
            ]
            topo, witness = reorder(inc, series, inventory if sy == "Telecom" else [])
            cohort = hashlib.sha256(
                json.dumps(
                    sorted(names), ensure_ascii=False, separators=(",", ":")
                ).encode()
            ).hexdigest()
            rows["v4"].append(_emit(c, inc, v, False, cohort))
            rows["baro_guarded"].append(_emit(c, guarded, v, guarded != inc, cohort))
            record = _emit(c, topo, v, topo != inc, cohort)
            record["witness"] = asdict(witness) if witness is not None else None
            rows["deployment_witness"].append(record)
            bare = _record_ranking(c, order, confidence=0.0, abstain=abst)
            rows["official_baro"].append(
                {
                    **bare,
                    "candidate_set_sha256": cohort,
                    "scored_entities": n_scored,
                    "confidence_kind": "UNCALIBRATED_BASELINE",
                }
            )
        print(mode, sy, day, len(cases), flush=True)
    return {
        "scope": mode,
        "protocol_sha256": digest(reg),
        "source_revision": "0a41962 preregistered proposal; no weights or tuning",
        "workbook_sha256": spec["deployment_workbook_sha256"],
        "supplied_edges": len(inventory),
        "source_sha256": receipts,
        "method_sha256": digest(Path(__file__)),
        "per_case": rows,
        "results": summarize_pairs(rows),
        "seconds": round(time.monotonic() - start, 2),
        "serving_or_external_qualified": False,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data-dir", type=Path, required=True)
    p.add_argument("--workbook", type=Path, required=True)
    p.add_argument("--upstream-source", type=Path, required=True)
    p.add_argument(
        "--scope",
        choices=("next_telecom_3", "secondary_seen_19", "exposed_metric_43"),
        required=True,
    )
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    if a.scope == "exposed_metric_43":
        rows = exposed_fusion()
        result = {
            "scope": a.scope,
            "per_case": rows,
            "results": summarize_pairs(rows),
            "serving_or_external_qualified": False,
            "inputs": {
                f: digest(PROOFS / f)
                for f in ["replay_metrics_all5.json", "official_rcaeval_baro.json"]
            },
        }
    else:
        result = study(a.data_dir, a.workbook, a.upstream_source, a.scope)
    a.out.write_text(
        json.dumps(result, indent=2, sort_keys=True, allow_nan=False) + "\n"
    )
    print(
        {
            k: (
                v["measures"]["combined"]["forced_top1_hits"],
                v["measures"]["combined"]["forced_top3_hits"],
                v["measures"]["combined"]["n"],
            )
            for k, v in result["results"].items()
        },
        flush=True,
    )


if __name__ == "__main__":
    main()
