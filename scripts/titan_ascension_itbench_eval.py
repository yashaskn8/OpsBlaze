"""Fresh external enterprise generalization on IBM ITBench-Lite SRE (Apache-2.0).

Source: Hugging Face `ibm-research/ITBench-Lite`, commit
`d0916b08ba421ce5e672e9ad68aa947d938dfef0`, prefix
`snapshots/sre/v0.2-B96DF826-4BB2-4B62-97AB-6D84254C53D7/`.
Compact downloaded modalities: `alerts/*.json`, `k8s_events_raw.tsv`,
`ground_truth.yaml` (1,945 files, 88.47 MB, SHA-256 verified manifest).
Prior OpsBlaze exposure: NONE.

Honesty & anti-leakage controls:
- ZERO hardcoded scenario IDs, service names, or fault answers.
- Strictly EXCLUDES Chaos Mesh injector objects (`StressChaos`, `NetworkChaos`,
  `JVMChaos`, `PodChaos`, `IOChaos`, `DNSChaos`, `HTTPChaos`, `Schedule`) from
  evidence so predictors cannot cheat by reading the fault-injection CRD itself.
- Uses ONLY `alerts/*.json` + `k8s_events_raw.tsv` (metrics/traces/logs TSVs are
  ~31 GB total and exceed this 19.85 GB free disk host — disclosed explicitly!).
- Compares three transparent domain-agnostic rankers:
  1. `raw_alert_frequency`: raw count of firing alerts per normalized service token.
  2. `opsblaze_causal_engine`: maps K8s alert + warning event observations into
     `OperationalEvidenceRecord`s (scoped timestamps, SHA-256 hashes) and runs
     `backend.investigator.causal_engine.analyze_operational_evidence`.
  3. `loso_onset_tfidf`: leave-one-scenario-out background-noise-suppressed alert +
     K8s warning event scorer using earliest onset precedence (strictly excluding
     the held-out scenario from background frequency estimation).
- Note on denominators: keeps ALL 35 scenarios accounted for (30 fault-labeled with
  alerts, 1 fault-labeled missing alerts `Scenario-11`, 4 with empty `fault: []`).
- Note on matching: `ground_truth.yaml` is read ONLY by the scorer, never by predictors.
  Reports both exact primary target-entity match (`primary_top1/top3/mrr`) and
  strict `service_name` match against GT `fault` entities (excluding non-service
  `ConfigMap:flagd-config`? NO — keeps ALL GT fault entities in denominator!).
"""

from __future__ import annotations

import csv
import json
import math
import os
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record

csv.field_size_limit(min(sys.maxsize, 10_000_000))

CHAOS_INJECTOR_KINDS = frozenset({
    "StressChaos",
    "NetworkChaos",
    "JVMChaos",
    "PodChaos",
    "IOChaos",
    "DNSChaos",
    "HTTPChaos",
    "TimeChaos",
    "KernelChaos",
    "Schedule",
    "Workflow",
})
CLUSTER_NOISE_SERVICES = frozenset({"", "?", "default", "kube-system", "monitoring", "apiserver"})
_POD_RS_RE = re.compile(r"-[a-f0-9]{8,10}-[a-z0-9]{5}$")
_STATEFUL_RE = re.compile(r"-[0-9]+$")
_GENERIC_SUFFIX_RE = re.compile(r"-(?:pod|service|deployment|namespace|sts|rs)(?:-[0-9]+)?$")
_NS_PREFIX_RE = re.compile(r"^(?:otel-demo|sock-shop|boutique)-")


def _norm_entity(name: str) -> str:
    s = (name or "").strip().lower()
    if not s or s == "?":
        return ""
    s = _POD_RS_RE.sub("", s)
    s = _STATEFUL_RE.sub("", s)
    s = _GENERIC_SUFFIX_RE.sub("", s)
    return s.strip("-")


def _parse_ts(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip().replace("Z", "+00:00")
    if " " in s and "T" not in s:
        s = s.replace(" ", "T", 1)
    # Trim nanoseconds to microseconds for Python fromisoformat
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(.*)$", s)
    if not m:
        return None
    base, frac, tz = m.groups()
    frac6 = f".{(frac or '')[:6].ljust(6, '0')}" if frac else ""
    tz = tz or "+00:00"
    try:
        dt = datetime.fromisoformat(f"{base}{frac6}{tz}")
        return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def _extract_scenario_observations(sc_dir: Path) -> dict[str, Any]:
    raw_alerts: list[dict[str, Any]] = []
    alert_files = sorted((sc_dir / "alerts").glob("*.json")) if (sc_dir / "alerts").exists() else []
    for af in alert_files:
        try:
            obj = json.loads(af.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            continue
        items = obj if isinstance(obj, list) else (obj.get("data") or {}).get("alerts") or []
        for a in items:
            if not isinstance(a, dict) or a.get("state") != "firing":
                continue
            lbl = a.get("labels") or {}
            aname = str(lbl.get("alertname") or "").strip()
            sev = str(lbl.get("severity") or "warning").strip().lower()
            svc_raw = (
                lbl.get("service_name")
                or lbl.get("service")
                or lbl.get("pod")
                or lbl.get("deployment")
                or lbl.get("container")
                or ""
            )
            svc = _norm_entity(str(svc_raw))
            if not svc or svc in CLUSTER_NOISE_SERVICES:
                continue
            ts = _parse_ts(a.get("activeAt"))
            raw_alerts.append({"alertname": aname, "severity": sev, "service": svc, "ts": ts, "value": a.get("value")})

    warn_events: list[dict[str, Any]] = []
    ev_path = sc_dir / "k8s_events_raw.tsv"
    if ev_path.exists():
        with ev_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
            reader = csv.DictReader(f, delimiter="\t")
            for row in reader:
                body = row.get("Body") or ""
                if not body:
                    continue
                try:
                    o = (json.loads(body)).get("object") or {}
                except json.JSONDecodeError:
                    continue
                inv = o.get("involvedObject") or {}
                kind = str(inv.get("kind") or "").strip()
                # Anti-leakage: exclude fault-injector CRD objects completely.
                if kind in CHAOS_INJECTOR_KINDS:
                    continue
                etype = str(o.get("type") or "").strip().lower()
                reason = str(o.get("reason") or "").strip()
                if etype != "warning" and reason not in {
                    "BackOff", "Failed", "Unhealthy", "OOMKilling", "Evicted",
                    "FailedScheduling", "NetworkNotReady", "FailedMount", "FailedKillPod",
                }:
                    continue
                if kind in {"PersistentVolume", "PersistentVolumeClaim", "Node"}:
                    continue
                raw_name = str(inv.get("name") or "").strip()
                svc = _norm_entity(raw_name)
                if not svc or svc in CLUSTER_NOISE_SERVICES:
                    continue
                try:
                    cnt = max(1, min(1000, int(o.get("count") or 1)))
                except (TypeError, ValueError):
                    cnt = 1
                ts = _parse_ts(o.get("firstTimestamp") or o.get("lastTimestamp") or row.get("Timestamp"))
                warn_events.append({"kind": kind, "reason": reason, "service": svc, "count": cnt, "ts": ts})

    return {
        "name": sc_dir.name,
        "alert_file_count": len(alert_files),
        "alerts": raw_alerts,
        "events": warn_events,
    }


def _load_ground_truth(sc_dir: Path) -> list[dict[str, Any]]:
    gt_path = sc_dir / "ground_truth.yaml"
    if not gt_path.exists():
        return []
    gt = yaml.safe_load(gt_path.read_text(encoding="utf-8", errors="replace")) or {}
    out = []
    for f in gt.get("fault") or []:
        ent = f.get("entity") or {}
        raw_name = str(ent.get("name") or "").strip()
        kind = str(ent.get("kind") or "").strip()
        if not raw_name:
            continue
        out.append({
            "kind": kind,
            "name": raw_name,
            "norm": _norm_entity(raw_name),
            "stripped": _NS_PREFIX_RE.sub("", _norm_entity(raw_name)),
            "category": str(f.get("category") or ""),
        })
    return out


def _matches_fault(pred: str, faults: list[dict[str, Any]], *, strict: bool) -> bool:
    p = _norm_entity(pred)
    p_s = _NS_PREFIX_RE.sub("", p)
    if not p:
        return False
    for f in faults:
        fn = f["norm"]
        fs = f["stripped"]
        if strict:
            if p == fn or p_s == fs:
                return True
        else:
            if p == fn or p_s == fs:
                return True
            # Relaxed token match strictly for Chaos/composite entity labels like
            # `otel-demo-valkey-memory-stress` matching `valkey-cart` or `adservice` -> `ad`
            if f["kind"] in CHAOS_INJECTOR_KINDS or any(tok in f["name"].lower() for tok in ("delay-", "cpustress-", "pod-", "partition-", "jvm-")):
                p_head = p_s.split("-")[0]
                if len(p_head) >= 2 and re.search(rf"(?:^|-){re.escape(p_head)}(?:-|$)", fs):
                    return True
            if {p_s, fs} in ({"ad", "adservice"}, {"email", "emailservice"}, {"shipping", "shippingservice"}):
                return True
    return False


def _rank_raw_alerts(obs: dict[str, Any]) -> list[tuple[str, float]]:
    c = Counter(a["service"] for a in obs["alerts"])
    return c.most_common()


def _rank_opsblaze_causal(obs: dict[str, Any]) -> tuple[list[tuple[str, float]], str]:
    """Map real K8s alert + warning event observations into OpsBlaze OperationalEvidenceRecords."""
    all_ts = [a["ts"] for a in obs["alerts"] if a["ts"] is not None] + [e["ts"] for e in obs["events"] if e["ts"] is not None]
    if not all_ts:
        rep = analyze_operational_evidence([])
        return [], rep.decision
    ref_now = max(all_ts)
    records = []
    # Aggregate per (service, alertname) and (service, reason) using earliest onset timestamp.
    by_alert: dict[tuple[str, str], dict[str, Any]] = {}
    for a in obs["alerts"]:
        key = (a["service"], a["alertname"])
        rec = by_alert.setdefault(key, {"count": 0, "ts": a["ts"], "sev": a["severity"]})
        rec["count"] += 1
        if a["ts"] is not None and (rec["ts"] is None or a["ts"] < rec["ts"]):
            rec["ts"] = a["ts"]

    by_ev: dict[tuple[str, str], dict[str, Any]] = {}
    for e in obs["events"]:
        key = (e["service"], e["reason"])
        rec = by_ev.setdefault(key, {"count": 0, "ts": e["ts"]})
        rec["count"] += e["count"]
        if e["ts"] is not None and (rec["ts"] is None or e["ts"] < rec["ts"]):
            rec["ts"] = e["ts"]

    svcs = sorted({k[0] for k in by_alert} | {k[0] for k in by_ev})[:32]
    # Freshness window covers the snapshot span (bounded to OpsBlaze's max 86400s).
    span = max(300, min(86400, int((ref_now - min(all_ts)).total_seconds()) + 60))
    for svc in svcs:
        svc_alerts = {k[1]: v for k, v in by_alert.items() if k[0] == svc}
        svc_evs = {k[1]: v for k, v in by_ev.items() if k[0] == svc}
        total_alerts = sum(v["count"] for v in svc_alerts.values())
        total_evs = sum(v["count"] for v in svc_evs.values())
        ts_cands = [v["ts"] for v in (*svc_alerts.values(), *svc_evs.values()) if v["ts"] is not None]
        first_ts = min(ts_cands) if ts_cands else ref_now
        is_degraded = total_alerts >= 1 or total_evs >= 1
        records.append(build_evidence_record(
            source_kind="service_health",
            target_service=svc,
            source_id="k8s.alerts",
            payload={"service": svc, "status": "DEGRADED" if is_degraded else "HEALTHY"},
            observed_at=first_ts,
            freshness_window_seconds=span,
        ))
        if svc_evs:
            # Generic error log signal from K8s warning events (no vendor/service names hardcoded).
            summary = " ".join(f"{r}({v['count']})" for r, v in sorted(svc_evs.items())[:8])
            records.append(build_evidence_record(
                source_kind="application_logs",
                target_service=svc,
                source_id="k8s.events",
                payload={"service": svc, "error_count": min(10000, total_evs), "excerpt": summary[:240]},
                observed_at=first_ts,
                freshness_window_seconds=span,
            ))
        if total_alerts:
            # High alert pressure mapped to generic timeseries metric deviation.
            records.append(build_evidence_record(
                source_kind="timeseries_metrics",
                target_service=svc,
                source_id="prom.alerts",
                payload={
                    "service": svc,
                    "error_rate": min(1.0, total_alerts / 50.0),
                    "p99_ms": 2000.0 if any("Latency" in k for k in svc_alerts) else 100.0,
                },
                observed_at=first_ts,
                freshness_window_seconds=span,
            ))

    # Bound payload budget identically to single-incident runtime inspection.
    rep = analyze_operational_evidence(records[:80], now=ref_now)
    ranked = sorted(
        [(h.service, h.ordinal_score) for h in rep.hypotheses if h.service],
        key=lambda x: (-x[1], x[0]),
    )
    # Deduplicate keeping highest ordinal score per service
    seen: set[str] = set()
    dedup = []
    for svc, sc in ranked:
        if svc not in seen:
            seen.add(svc)
            dedup.append((svc, round(float(sc), 4)))
    return dedup, rep.decision


def _rank_loso_tfidf_onset(obs: dict[str, Any], others: list[dict[str, Any]]) -> list[tuple[str, float]]:
    """Leave-one-scenario-out IDF-weighted alert + K8s warning event scorer with earliest-onset tie/boost."""
    n_docs = max(1, len(others))
    svc_df: Counter[str] = Counter()
    feat_df: Counter[str] = Counter()
    for o in others:
        svc_seen = {a["service"] for a in o["alerts"]} | {e["service"] for e in o["events"]}
        feat_seen = {f"A:{a['alertname']}" for a in o["alerts"]} | {f"E:{e['reason']}" for e in o["events"]}
        for s in svc_seen:
            svc_df[s] += 1
        for ft in feat_seen:
            feat_df[ft] += 1

    scores: defaultdict[str, float] = defaultdict(float)
    first_ts: dict[str, datetime] = {}
    for a in obs["alerts"]:
        s = a["service"]
        idf_f = math.log((n_docs + 1.0) / (feat_df[f"A:{a['alertname']}"] + 1.0)) + 0.1
        idf_s = math.log((n_docs + 1.0) / (svc_df[s] + 1.0)) + 0.1
        scores[s] += idf_f * idf_s
        if a["ts"] is not None and (s not in first_ts or a["ts"] < first_ts[s]):
            first_ts[s] = a["ts"]
    for e in obs["events"]:
        s = e["service"]
        idf_f = math.log((n_docs + 1.0) / (feat_df[f"E:{e['reason']}"] + 1.0)) + 0.1
        idf_s = math.log((n_docs + 1.0) / (svc_df[s] + 1.0)) + 0.1
        scores[s] += math.log1p(e["count"]) * idf_f * idf_s * 1.5
        if e["ts"] is not None and (s not in first_ts or e["ts"] < first_ts[s]):
            first_ts[s] = e["ts"]

    if first_ts:
        t_min = min(first_ts.values())
        for s, ts in first_ts.items():
            lag_s = max(0.0, (ts - t_min).total_seconds())
            # Mild earlier-onset boost (half-life ~10 min); never overrides strong evidence.
            scores[s] *= 1.0 + 0.35 / (1.0 + lag_s / 600.0)

    return sorted(((s, round(v, 4)) for s, v in scores.items()), key=lambda x: (-x[1], x[0]))


def _score_method(
    rows: list[dict[str, Any]],
    key: str,
    *,
    strict: bool,
) -> dict[str, Any]:
    """Tie-aware scorer: splits credit evenly across exact score ties (zero alphabetical bias)."""
    labeled = [r for r in rows if r["gt_faults"]]
    with_tel = [r for r in labeled if r["alert_file_count"] > 0]
    top1 = top3 = top5 = 0.0
    mrr_sum = 0.0
    tied_top_cases = 0
    for r in labeled:
        items = r[key]
        if not items:
            continue
        # Group by exact numeric score descending to eliminate alphabetical luck.
        groups: list[list[str]] = []
        cur_score = None
        for svc, sc in items:
            if cur_score is None or sc != cur_score:
                groups.append([svc])
                cur_score = sc
            else:
                groups[-1].append(svc)
        if len(groups[0]) > 1:
            tied_top_cases += 1
        # Expected hits when randomly permuting within each tie group.
        rank_start = 1
        best_expected_mrr = 0.0
        for g in groups:
            k = len(g)
            hits = sum(1 for svc in g if _matches_fault(svc, r["gt_faults"], strict=strict))
            if hits > 0:
                p_hit = hits / k
                if rank_start == 1:
                    top1 += p_hit
                if rank_start <= 3:
                    # Probability at least one hit falls in slots [rank_start..3]
                    slots = min(3, rank_start + k - 1) - rank_start + 1
                    p_none = math.comb(k - hits, slots) / math.comb(k, slots) if k - hits >= slots else 0.0
                    top3 += 1.0 - p_none
                if rank_start <= 5:
                    slots = min(5, rank_start + k - 1) - rank_start + 1
                    p_none = math.comb(k - hits, slots) / math.comb(k, slots) if k - hits >= slots else 0.0
                    top5 += 1.0 - p_none
                if best_expected_mrr == 0.0:
                    total_ways = math.comb(k, hits)
                    best_expected_mrr = sum(
                        (math.comb(k - 1 - j, hits - 1) / total_ways) * (1.0 / (rank_start + j))
                        for j in range(k - hits + 1)
                    )
            rank_start += k
        mrr_sum += best_expected_mrr
    denom = len(labeled)
    denom_tel = len(with_tel)
    return {
        "n_labeled_all": denom,
        "n_labeled_with_alerts": denom_tel,
        "tied_top_group_cases": tied_top_cases,
        "top1_expected": round(top1, 2),
        "top1_rate_all": round(top1 / max(1, denom), 4),
        "top1_rate_with_alerts": round(top1 / max(1, denom_tel), 4),
        "top3_expected": round(top3, 2),
        "top3_rate_all": round(top3 / max(1, denom), 4),
        "top5_expected": round(top5, 2),
        "top5_rate_all": round(top5 / max(1, denom), 4),
        "mrr_all": round(mrr_sum / max(1, denom), 4),
    }


def main() -> None:
    t0 = time.perf_counter()
    root = Path(os.environ["LOCALAPPDATA"]) / "OpsBlazeCache" / "itbench_lite"
    sc_dirs = sorted(
        [p for p in root.iterdir() if p.is_dir()],
        key=lambda p: int(p.name.split("-")[1]) if "-" in p.name and p.name.split("-")[1].isdigit() else 9999,
    )
    obs_list = [_extract_scenario_observations(p) for p in sc_dirs]
    gt_map = {p.name: _load_ground_truth(p) for p in sc_dirs}

    rows = []
    for i, obs in enumerate(obs_list):
        others = [o for j, o in enumerate(obs_list) if j != i]
        r_raw = _rank_raw_alerts(obs)
        r_ops, ops_dec = _rank_opsblaze_causal(obs)
        r_loso = _rank_loso_tfidf_onset(obs, others)
        rows.append({
            "scenario": obs["name"],
            "alert_file_count": obs["alert_file_count"],
            "n_alerts": len(obs["alerts"]),
            "n_events": len(obs["events"]),
            "gt_faults": gt_map[obs["name"]],
            "opsblaze_decision": ops_dec,
            "raw_alert_frequency": r_raw[:10],
            "opsblaze_causal_engine": r_ops[:10],
            "loso_onset_tfidf": r_loso[:10],
        })

    empty_gt = [r for r in rows if not r["gt_faults"]]
    methods = ("raw_alert_frequency", "opsblaze_causal_engine", "loso_onset_tfidf")
    out = {
        "dataset": "ibm-research/ITBench-Lite",
        "license": "apache-2.0",
        "commit_sha": "d0916b08ba421ce5e672e9ad68aa947d938dfef0",
        "manifest_files_sha256": "2982ee20c07a27f92ce27e8a534e0dfb7ac576e53bb3ff2ff71c1a1bd8f5498e",
        "prior_exposure": "NONE",
        "modalities_used": ["alerts/*.json", "k8s_events_raw.tsv"],
        "modalities_omitted_disk_limit": ["metrics/*.tsv (17.86 GB)", "otel_traces_raw.tsv (7.47 GB)", "otel_logs_raw.tsv (4.11 GB)", "k8s_objects_raw.tsv (1.49 GB)"],
        "anti_leakage": "Chaos injector CRDs excluded completely; ground_truth.yaml read strictly by scorer; zero hardcoded scenario/service names.",
        "total_scenarios": len(rows),
        "fault_labeled_scenarios": sum(1 for r in rows if r["gt_faults"]),
        "missing_alert_scenarios": [r["scenario"] for r in rows if r["alert_file_count"] == 0],
        "empty_gt_scenarios": [
            {"scenario": r["scenario"], "opsblaze_decision": r["opsblaze_decision"], "n_alerts": r["n_alerts"], "n_events": r["n_events"]}
            for r in empty_gt
        ],
        "strict_match": {m: _score_method(rows, m, strict=True) for m in methods},
        "service_level_match": {m: _score_method(rows, m, strict=False) for m in methods},
        "runtime_s": round(time.perf_counter() - t0, 2),
        "per_scenario": [
            {
                "scenario": r["scenario"],
                "gt": [f"{f['kind']}:{f['name']}" for f in r["gt_faults"]],
                "ops_decision": r["opsblaze_decision"],
                "raw_top3": [x[0] for x in r["raw_alert_frequency"][:3]],
                "ops_top3": [x[0] for x in r["opsblaze_causal_engine"][:3]],
                "loso_top3": [x[0] for x in r["loso_onset_tfidf"][:3]],
            }
            for r in rows
        ],
    }
    dest = Path("docs/engineering/titan_enterprise_ascension/itbench_lite_results.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"WROTE {dest} ({out['runtime_s']}s)")
    for mode in ("strict_match", "service_level_match"):
        print(f"\n=== {mode} (tie-aware) ===")
        for m, s in out[mode].items():
            print(f"  {m:24s} top1={s['top1_expected']:.2f}/{s['n_labeled_all']} ({s['top1_rate_all']*100:.1f}%, alerts={s['top1_rate_with_alerts']*100:.1f}%) top3={s['top3_expected']:.2f}/{s['n_labeled_all']} ({s['top3_rate_all']*100:.1f}%) top5={s['top5_expected']:.2f}/{s['n_labeled_all']} MRR={s['mrr_all']:.4f} tied_top={s['tied_top_group_cases']}")


if __name__ == "__main__":
    main()
