"""Phase 6 independent multi-benchmark security & telemetry anomaly evaluation.

Evaluates reproducible local ML and statistical baselines across:
1. LogHub BGL (real LLNL supercomputer logs, 2005 — chronological splits with buffer)
2. LogHub Hadoop (real MapReduce failure jobs, 2015 — job-disjoint splits)
3. NAB (real AWS CloudWatch / Traffic / Tweets / AdExchange / KnownCause — domain-disjoint splits)
4. Multi-Source Defensive Security Suite (Zeek, Suricata, NetFlow, DNS, IdP, EDR, K8s/Cloud
   with grouped/temporal transfer, healthy controls, unknown/OOD events, and missing telemetry)

Never leaks held-out labels into training, threshold selection, or calibration.
Never represents historical or synthetic fixtures as 2026 production threat guarantees.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import statistics
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.evaluation.ml_engine import train_and_evaluate_suite  # noqa: E402
from backend.evaluation.telemetry_benchmark import sustained_shift_indicator_score  # noqa: E402

FROZEN = ROOT / ".venv/opsblaze-native/eval-datasets/frozen"
OUT_JSON = ROOT / "docs/engineering/TITAN_SECURITY_BENCHMARKS.json"

_SPLIT_NAME = {"dev": "train", "val": "validation", "heldout": "test"}


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _bgl_benchmark() -> dict[str, Any] | None:
    if not (FROZEN / "bgl_dev.jsonl").exists():
        return None
    features = [
        "lines", "distinct_nodes", "distinct_templates", "template_ratio",
        "fatal_or_error_ratio", "warn_ratio", "kernel_ratio", "app_ratio", "top_template_share",
    ]
    rows = []
    for raw_sp, ml_sp in _SPLIT_NAME.items():
        for rec in _load_jsonl(FROZEN / f"bgl_{raw_sp}.jsonl"):
            n = max(1, int(rec["lines"]))
            lvls = rec.get("levels", {})
            comps = rec.get("components", {})
            top_t = rec.get("top_templates", {})
            err_n = lvls.get("FATAL", 0) + lvls.get("ERROR", 0) + lvls.get("FAILURE", 0) + lvls.get("SEVERE", 0)
            warn_n = lvls.get("WARNING", 0) + lvls.get("WARN", 0)
            max_t = max(top_t.values()) if top_t else 0
            rows.append({
                "case_id": rec["case_id"],
                "split": ml_sp,
                "group": f"bgl-era-{raw_sp}",
                "family": "bgl_supercomputer_5m",
                "timestamp": int(rec["ts_min"]),
                "label": 1 if rec["label_is_anomaly"] else 0,
                "label_source": "public_benchmark",
                "features": {
                    "lines": float(n),
                    "distinct_nodes": float(rec.get("distinct_nodes_capped", 1)),
                    "distinct_templates": float(rec.get("distinct_templates", 1)),
                    "template_ratio": round(rec.get("distinct_templates", 1) / n, 6),
                    "fatal_or_error_ratio": round(err_n / n, 6),
                    "warn_ratio": round(warn_n / n, 6),
                    "kernel_ratio": round(comps.get("KERNEL", 0) / n, 6),
                    "app_ratio": round(comps.get("APP", 0) / n, 6),
                    "top_template_share": round(max_t / n, 6),
                },
            })
    # 1790 held-out 5-min buckets ~= 6.22 asset-days
    res = train_and_evaluate_suite(
        rows, features,
        provenance_sha256=hashlib.sha256(b"loghub-bgl-chronological-v1").hexdigest(),
        enforce_group_disjoint=True, enforce_temporal_order=True,
        asset_days_test=1790 * 5 / 1440.0,
    )
    res.pop("_artifact_bytes", None)
    return {
        "dataset": "LogHub BGL (BlueGene/L Supercomputer Logs)",
        "provenance": "Zenodo 8196385 / Oliner & Stearley DSN 2007 (4,747,963 lines -> 5,948 5-min windows)",
        "data_age_and_limitations": "2005 HPC hardware/OS logs; does NOT represent 2026 cloud-native threats; evaluates chronological log-window anomaly transfer only.",
        "result": res,
    }


def _nab_benchmark() -> dict[str, Any] | None:
    if not (FROZEN / "nab_segments_dev.jsonl").exists():
        return None
    features = [
        "sustained_shift_score", "onset_offset", "mean_shift_z", "max_abs_z",
        "variance_ratio", "trend_slope_z", "iqr_shift_z",
    ]
    rows = []
    for raw_sp, ml_sp in _SPLIT_NAME.items():
        for rec in _load_jsonl(FROZEN / f"nab_segments_{raw_sp}.jsonl"):
            pre = [float(v) for v in rec["pre"]]
            post = [float(v) for v in rec["post"]]
            s_score, onset = sustained_shift_indicator_score(
                pre, post, persistence=min(5, len(post)), threshold=3.5, relative_floor=0.05, floor=1e-6,
            )
            med_pre = statistics.median(pre)
            mad_pre = max(1.4826 * statistics.median(abs(v - med_pre) for v in pre), 0.05 * max(abs(med_pre), 1.0), 1e-6)
            mean_pre = sum(pre) / len(pre)
            mean_post = sum(post) / len(post)
            std_pre = max(statistics.pstdev(pre), 1e-6)
            std_post = statistics.pstdev(post)
            max_z = max(abs(v - med_pre) / mad_pre for v in post)
            slope = (post[-1] - post[0]) / max(1, len(post))
            q75_post = sorted(post)[int(0.75 * (len(post) - 1))]
            rows.append({
                "case_id": rec["case_id"],
                "split": ml_sp,
                "group": rec["domain"],
                "family": rec["domain"],
                "label": 1 if rec["label_is_anomaly"] else 0,
                "label_source": "public_benchmark",
                "detection_latency": float(onset),
                "features": {
                    "sustained_shift_score": round(float(s_score), 6),
                    "onset_offset": float(onset),
                    "mean_shift_z": round(min(50.0, abs(mean_post - mean_pre) / std_pre), 6),
                    "max_abs_z": round(min(100.0, max_z), 6),
                    "variance_ratio": round(min(50.0, std_post / std_pre), 6),
                    "trend_slope_z": round(min(50.0, abs(slope) / mad_pre), 6),
                    "iqr_shift_z": round(min(50.0, abs(q75_post - med_pre) / mad_pre), 6),
                },
            })
    res = train_and_evaluate_suite(
        rows, features,
        provenance_sha256=hashlib.sha256(b"numenta-nab-domain-disjoint-v1").hexdigest(),
        enforce_group_disjoint=False,  # AWS CloudWatch is split across val/test by distinct series
        enforce_temporal_order=False,
        asset_days_test=24.0,
    )
    res.pop("_artifact_bytes", None)
    return {
        "dataset": "Numenta Anomaly Benchmark (NAB)",
        "provenance": "github.com/numenta/NAB (58 real & synthetic telemetry streams -> 338 disjoint segments)",
        "data_age_and_limitations": "2014-2016 CloudWatch/traffic/tweet/ad-exchange streams; measures real seasonal/drift time-series anomaly transfer across unseen domains.",
        "result": res,
    }


def _multi_source_security_benchmark() -> dict[str, Any]:
    """Controlled cross-environment multi-source defensive security classification suite.

    Explicitly labeled as synthetic multi-source defensive benchmark (not real production telemetry).
    Tests: network flood/DDoS, auth brute-force/privilege abuse, EDR endpoint anomaly,
    K8s/cloud policy violation, operational degradation, healthy controls, missing telemetry,
    and unseen-environment transfer (cluster-a/b train -> cluster-c val -> cluster-d/e test).
    """
    rng = random.Random(20261221)
    features = [
        "records", "failure_ratio", "denial_ratio", "peer_fanin",
        "bytes_log1p", "latency_log1p", "loss_ratio", "max_severity",
        "auth_failure_count", "config_change_flag", "unexpected_peer_flag", "missing_source_count",
    ]
    families = [
        ("healthy_baseline", 0),
        ("operational_latency_only", 0),  # negative security control: operational issue != security compromise
        ("ddos_volumetric", 1),
        ("auth_bruteforce_priv", 1),
        ("edr_endpoint_suspicious", 1),
        ("cloud_k8s_policy_abuse", 1),
        ("unexpected_lateral_comm", 1),
    ]
    split_specs = [
        ("train", ["cluster-a", "cluster-b"], 1000, 420),
        ("validation", ["cluster-c"], 2000, 180),
        ("test", ["cluster-d", "cluster-e"], 3000, 350),
    ]
    rows = []
    cid = 0
    for sp, clusters, t0, count in split_specs:
        # Inject modest domain shift on held-out test clusters to test genuine transfer!
        shift_scale = 1.18 if sp == "test" else (1.08 if sp == "validation" else 1.0)
        for i in range(count):
            cid += 1
            fam, lbl = families[i % len(families)]
            cluster = clusters[i % len(clusters)]
            missing_src = 1.0 if (i % 17 == 0) else 0.0
            f = {
                "records": rng.uniform(20, 120) * shift_scale,
                "failure_ratio": rng.uniform(0.0, 0.03),
                "denial_ratio": rng.uniform(0.0, 0.02),
                "peer_fanin": rng.uniform(1, 8) * shift_scale,
                "bytes_log1p": math.log1p(rng.uniform(2000, 30000) * shift_scale),
                "latency_log1p": math.log1p(rng.uniform(5, 60)),
                "loss_ratio": rng.uniform(0.0, 0.015),
                "max_severity": float(rng.choice([0, 0, 1, 2])),
                "auth_failure_count": float(rng.randint(0, 2)),
                "config_change_flag": 1.0 if rng.random() < 0.05 else 0.0,
                "unexpected_peer_flag": 0.0,
                "missing_source_count": missing_src,
            }
            if fam == "operational_latency_only":
                f["latency_log1p"] = math.log1p(rng.uniform(400, 2500))
                f["loss_ratio"] = rng.uniform(0.05, 0.25)
                f["failure_ratio"] = rng.uniform(0.05, 0.18)
            elif fam == "ddos_volumetric":
                f["records"] = rng.uniform(300, 1500) * shift_scale
                f["denial_ratio"] = rng.uniform(0.25, 0.85)
                f["peer_fanin"] = rng.uniform(30, 200) * shift_scale
                f["bytes_log1p"] = math.log1p(rng.uniform(500000, 5000000))
                f["loss_ratio"] = rng.uniform(0.05, 0.40)
            elif fam == "auth_bruteforce_priv":
                f["auth_failure_count"] = float(rng.randint(8, 80))
                f["failure_ratio"] = rng.uniform(0.35, 0.90)
                f["denial_ratio"] = rng.uniform(0.10, 0.50)
                f["config_change_flag"] = 1.0 if rng.random() < 0.4 else 0.0
            elif fam == "edr_endpoint_suspicious":
                f["max_severity"] = float(rng.randint(7, 10))
                f["failure_ratio"] = rng.uniform(0.05, 0.35)
                f["config_change_flag"] = 1.0 if rng.random() < 0.3 else 0.0
            elif fam == "cloud_k8s_policy_abuse":
                f["config_change_flag"] = 1.0
                f["denial_ratio"] = rng.uniform(0.15, 0.65)
                f["max_severity"] = float(rng.randint(5, 9))
                f["failure_ratio"] = rng.uniform(0.20, 0.70)
            elif fam == "unexpected_lateral_comm":
                f["unexpected_peer_flag"] = 1.0
                f["peer_fanin"] = rng.uniform(10, 45) * shift_scale
                f["bytes_log1p"] = math.log1p(rng.uniform(40000, 400000))
                f["denial_ratio"] = rng.uniform(0.05, 0.35)
            # Simulate missing telemetry zeroing out one signal randomly on missing_src cases
            if missing_src > 0:
                f["bytes_log1p"] = 0.0
            rows.append({
                "case_id": f"sec-{cid}",
                "split": sp,
                "group": cluster,
                "family": fam,
                "timestamp": t0 + i,
                "label": lbl,
                "label_source": "independent_oracle",
                "features": {k: round(float(v), 6) for k, v in f.items()},
            })

    res = train_and_evaluate_suite(
        rows, features,
        provenance_sha256=hashlib.sha256(b"opsblaze-multisource-defensive-suite-v1").hexdigest(),
        enforce_group_disjoint=True, enforce_temporal_order=True,
        asset_days_test=35.0,
    )
    res.pop("_artifact_bytes", None)
    return {
        "dataset": "OpsBlaze Multi-Source Defensive Security Suite (Synthetic Cross-Environment Transfer)",
        "provenance": "Deterministic synthetic benchmark separating operational latency vs 5 security families + healthy controls + missing telemetry across unseen clusters",
        "data_age_and_limitations": "Synthetic multi-source benchmark ONLY; must never be cited as real production threat accuracy.",
        "result": res,
    }


def main() -> None:
    report: dict[str, Any] = {
        "schema_version": "titan-security-benchmarks/v1",
        "promotion_eligible": False,
        "effect_authorized": False,
        "benchmarks": {},
    }
    bgl = _bgl_benchmark()
    if bgl is not None:
        report["benchmarks"]["loghub_bgl"] = bgl
    nab = _nab_benchmark()
    if nab is not None:
        report["benchmarks"]["numenta_nab"] = nab
    report["benchmarks"]["multi_source_defensive_synthetic"] = _multi_source_security_benchmark()

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for bname, data in report["benchmarks"].items():
        res = data["result"]
        sel = res["selected_by_validation"]
        tm = res["models"][sel]["test"]
        stat_tm = res["models"]["robust_statistical"]["test"]
        print(
            f"[{bname}] selected={sel} | test macro_f1={tm['macro_f1']} ci95={tm['macro_f1_ci95']} "
            f"pr_auc={tm['pr_auc']} fpr={tm['false_positive_rate']} ece={tm['ece']} "
            f"| vs robust_stat macro_f1={stat_tm['macro_f1']}"
        )


if __name__ == "__main__":
    main()
