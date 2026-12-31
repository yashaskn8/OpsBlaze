"""Bounded local evidence analysis. Never authorizes response or changes a model."""

from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import math
import os
import sys
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

import asyncpg

from backend.evaluation.security_model import load_release, shadow_score
from backend.identity_evidence import credential_pattern_assets
from backend.outcome_counts import OutcomeCounts, count_outcomes
from backend.security_correlation import correlate_incidents
from backend.security_forecasting import forecast_series
from backend.security_ingest import AnySecurityEvent, connect, read_events
from backend.security_rca import approved_edges, rank
from backend.security_review import confirmed

WINDOW = timedelta(minutes=5)
HISTORY = 48
FEATURES = ("records", "failures", "denials", "peers", "connections", "bytes_sent",
            "latency_ms", "loss_ratio", "severity")
FLOORS = (1, 1, 1, 1, 1, 1024, 1, .01, 1)
_FLOOR_BY_FIELD = dict(zip(FEATURES, FLOORS, strict=True))


def _fast_median(vals: list[float]) -> float:
    n = len(vals)
    s = sorted(vals)
    m = n >> 1
    return s[m] if (n & 1) else 0.5 * (s[m - 1] + s[m])

_SECURITY_SIGNALS = frozenset({
    "endpoint_alert",
    "suspicious_endpoint",
    "ransomware_ioa",
    "privilege_change",
    "authentication_anomaly",
    "credential_compromise_pattern",
    "ddos_indication",
    "short_swarm_ddos_pattern",
    "dns_amplification_signal",
    "abnormal_data_movement",
    "unapproved_peer_fanout",
    "unexpected_service_communication",
    "unusual_config_change",
    "cloud_security_anomaly",
    "dns_tunnel_signal",
    "denials",
    "joint_anomaly",
})
_OPERATIONAL_SIGNALS = frozenset({
    "packet_loss",
    "network_degradation",
    "abnormal_traffic_volume",
    "monitoring_gap",
    "resource_saturation",
    "service_degradation",
    "latency_ms",
    "loss_ratio",
    "bytes_sent",
    "connections",
    "records",
    "failures",
    "peers",
    "severity",
})


def features(rows):
    """Absent windows are unknown. Incomplete measurements stay absent."""
    return _features(rows, count_outcomes(rows))


def _features(rows, counts: OutcomeCounts, *, lower_bounds=None):
    if not rows:
        return {}
    result = {"records": counts.records}
    if counts.complete_failures is not None:
        result["failures"] = counts.complete_failures
    result["denials"] = sum(e.action in ("deny", "rate_limit") for e in rows)
    if all(e.peer is not None for e in rows):
        result["peers"] = len({e.peer for e in rows})
    for field in FEATURES[4:]:
        values = [getattr(e, field, None) for e in rows]
        aggregate = sum if field in ("connections", "bytes_sent") else max
        if None not in values:
            result[field] = aggregate(values)
        elif lower_bounds is not None:
            # Counts are nonnegative. Extra measurements can only increase a
            # sum or maximum. A wholly missing channel supplies no bound.
            known = [v for v in values if v is not None]
            if known:
                lower_bounds[field] = aggregate(known)
    return result


def forecast(values):
    """One-step persistence forecast with empirical absolute backtest error."""
    if len(values) < 24:
        return {"state": "insufficient_data"}
    errors = sorted(abs(b - a) for a, b in itertools.pairwise(values))
    radius = errors[math.ceil(.9 * len(errors)) - 1]
    return {"state": "empirical", "horizon_seconds": 300, "estimate": values[-1],
            "lower": max(0, values[-1] - radius), "upper": values[-1] + radius,
            "backtest_mae": sum(errors) / len(errors), "errors": len(errors)}


def novelty(history, current):
    """Robust marginal deviations and three-nearest-neighbor joint distance."""
    fields = [k for k in FEATURES if k in current and all(k in row for row in history)]
    scales, deviations, drift = {}, {}, []
    col_values: dict[str, list[float]] = {}
    for field in fields:
        values = [row[field] for row in history]
        col_values[field] = values
        center = _fast_median(values)
        scale = max(_FLOOR_BY_FIELD[field], 1.4826 * _fast_median([abs(x - center) for x in values]))
        scales[field] = scale
        deviations[field] = (current[field] - center) / scale
        if abs(_fast_median(values[-8:]) - _fast_median(values[:-8])) >= 3 * scale:
            drift.append(field)
    inv_scales = {k: 1.0 / scales[k] for k in fields}
    distances = sorted(math.sqrt(sum(((row[k] - current[k]) * inv_scales[k]) ** 2 for k in fields))
                       for row in history)
    return {"deviation": deviations, "neighbor_distance": distances[2], "drift": drift,
            "forecast": {k: forecast(col_values[k] + [current[k]]) for k in fields},
            "validated_forecast": {
                k: forecast_series(
                    col_values[k] + [current[k]],
                    horizons=(1, 3, 6),
                    upper_bound=1.0 if k == "loss_ratio" else (10.0 if k == "severity" else (3600000.0 if k == "latency_ms" else None)),
                )
                for k in fields
            }}


def _detect_defensive_signals(kind: str, latest: list[AnySecurityEvent], current: dict,
                              deviations: dict[str, float], approved_edges: set[tuple[str, str]] | None) -> list[str]:
    """Derive deterministic, evidence-backed defensive analytics signals."""
    signals: list[str] = []

    def add(sig: str) -> None:
        if sig not in signals:
            signals.append(sig)

    # 1. Endpoint alerts, suspicious endpoint observations & corroborated ransomware IOA
    if current.get("severity", 0) >= 8:
        add("endpoint_alert")
    if kind == "endpoint" and any(e.action in ("process_anomaly", "file_integrity") for e in latest):
        add("suspicious_endpoint")
        has_fim = any(e.action == "file_integrity" for e in latest)
        has_proc = any(e.action == "process_anomaly" for e in latest)
        if has_fim and has_proc:
            add("ransomware_ioa")

    # 2. Packet loss & network degradation
    if current.get("loss_ratio", 0) >= .1:
        add("packet_loss")
    if current.get("latency_ms", 0) >= 1000.0 or deviations.get("latency_ms", 0.0) >= 6.0:
        add("network_degradation")

    # 3. Abnormal traffic volume, short-swarm DDoS & abnormal data movement
    if deviations.get("bytes_sent", 0.0) >= 6.0 or deviations.get("connections", 0.0) >= 6.0:
        add("abnormal_traffic_volume")
    active_indication = any(
        e.action in ("ddos_signal", "rate_limit") and e.outcome == "failure" for e in latest
    )
    # Distinct measured peers are a lower bound even if some peers are absent.
    observed_peers = {e.peer for e in latest if e.peer is not None}
    known_denials = sum(e.action == "deny" or (e.action == "rate_limit" and e.outcome == "failure") for e in latest)
    if (active_indication
            or (deviations.get("connections", 0.0) >= 6.0 and deviations.get("bytes_sent", 0.0) >= 6.0)
            or (kind == "firewall" and known_denials >= 20 and len(observed_peers) >= 10)):
        add("ddos_indication")
        if len(observed_peers) >= 10:
            add("short_swarm_ddos_pattern")

    # 4. Authentication anomalies, privilege changes & credential compromise pattern
    if kind == "identity":
        has_priv = any(e.action == "privilege" and e.outcome == "success" for e in latest)
        if has_priv:
            add("privilege_change")
        auth_failures = sum(e.action in ("login", "mfa_challenge") and e.outcome == "failure" for e in latest)
        if auth_failures >= 5 or (len(latest) >= 4 and auth_failures / len(latest) >= 0.5):
            add("authentication_anomaly")
        if credential_pattern_assets(latest):
            add("credential_compromise_pattern")

    # 5. DNS tunneling, NXDOMAIN storm & DNS amplification
    if kind == "dns":
        if any(e.action == "tunnel_signal" for e in latest):
            add("dns_tunnel_signal")
        nx_count = sum(e.action == "nxdomain" for e in latest)
        if nx_count >= 10:
            add("abnormal_traffic_volume")
        if current.get("bytes_sent", 0) >= 10_000_000 or current.get("connections", 0) >= 5000:
            add("dns_amplification_signal")

    # 6. Unexpected service communication, topology-relative fan-out & abnormal data movement
    if approved_edges is not None and kind in ("network", "trace"):
        unapproved_peers = {
            ev.peer for ev in latest
            if ev.peer is not None and (ev.asset, ev.peer) not in approved_edges
        }
        if unapproved_peers:
            add("unexpected_service_communication")
            if len(unapproved_peers) >= 4:
                # Observable topology deviation is not evidence of AI use.
                add("unapproved_peer_fanout")
            if current.get("bytes_sent", 0) >= 50_000_000:
                add("abnormal_data_movement")
    if kind == "network" and deviations.get("bytes_sent", 0.0) >= 8.0:
        add("abnormal_data_movement")

    # 7. Unusual configuration / deployment changes
    if any(e.action in ("config_change", "deployment_change", "iam_change", "rbac_change")
           or getattr(e, "change_id", None) is not None for e in latest):
        add("unusual_config_change")

    # 8. Cloud & Kubernetes security anomalies
    if kind in ("cloud", "kubernetes") and any(
        e.action in ("policy_violation", "pod_exec")
        or (e.action in ("iam_change", "rbac_change") and e.outcome == "failure")
        for e in latest
    ):
        add("cloud_security_anomaly")

    # 9. Metric/resource saturation and service degradation / application errors
    if kind == "metric" and any(
        e.action == "saturation"
        or (getattr(e, "cpu_ratio", None) or 0.0) >= 0.85
        or (getattr(e, "memory_ratio", None) or 0.0) >= 0.85
        or (getattr(e, "disk_ratio", None) or 0.0) >= 0.85
        for e in latest
    ):
        add("resource_saturation")

    if (
        kind == "metric"
        and any(
            (e.action == "degradation" and e.outcome == "failure")
            or (getattr(e, "error_rate", None) or 0.0) >= 0.5
            for e in latest
        )
    ) or (
        kind == "log"
        and any(e.action == "error" and e.outcome == "failure" for e in latest)
    ):
        add("service_degradation")

    return signals


def _classify_category(classification: str, signals: list[str]) -> str:
    """Explicitly separate operational failures, suspicious observations, and confirmed security incidents."""
    if classification == "confirmed":
        return "confirmed_security_incident"
    if classification == "benign":
        return "benign"
    if classification in ("insufficient_evidence", "unknown") and not signals:
        return classification
    if any(s in _SECURITY_SIGNALS for s in signals):
        return "suspicious_observation"
    if any(s in _OPERATIONAL_SIGNALS for s in signals):
        return "operational_failure"
    return "unknown"


def analyze(events: list[AnySecurityEvent], tenant: str, until: datetime, *, shadow=None, graph=None, review=None):
    """Analyze complete right-open windows per source and asset. No online fitting persists."""
    if until.tzinfo is None or until.timestamp() % 300 or len(events) > 10000:
        raise ValueError("require bounded input and aligned UTC end")
    approved = approved_edges(tenant, graph)
    buckets = defaultdict(lambda: defaultdict(list))
    seen = set()
    for e in events:
        key = (e.source, e.event_id)
        if e.tenant != tenant or key in seen or not until - HISTORY * WINDOW <= e.observed < until:
            raise ValueError("invalid evidence window")
        seen.add(key)
        index = (e.observed - (until - HISTORY * WINDOW)) // WINDOW
        buckets[e.asset, e.source, e.kind][index].append(e)
    decision = confirmed(events, tenant=tenant, until=until, **review) if review else None
    reports, correlated = [], defaultdict(list)
    for (asset, source, kind), series in sorted(buckets.items()):
        latest = series.get(HISTORY - 1, [])
        result = {"asset": asset, "source": source, "kind": kind, "windows": len(series),
                  "classification": "insufficient_evidence", "category": "insufficient_evidence", "signals": []}
        reports.append(result)
        if not latest:
            result["signals"].append("monitoring_gap")
            result["category"] = "operational_failure"
            continue
        current_counts = count_outcomes(latest)
        lower_bounds = {}
        current = _features(latest, current_counts, lower_bounds=lower_bounds)
        result["current"] = current
        if lower_bounds:
            result["measurement_lower_bounds"] = lower_bounds
        incomplete = int(bool(current_counts.unresolved))
        unresolved = current_counts.unresolved
        history = []
        # Avoid a second full tally roster. Complete clocks receive features
        # once; partial histories retain only the outcome-evidence counts.
        for i in sorted(series):
            if i == HISTORY - 1:
                continue
            tally = count_outcomes(series[i])
            if tally.unresolved:
                incomplete += 1
                unresolved += tally.unresolved
            if len(series) == HISTORY:
                history.append(_features(series[i], tally))
        if incomplete:
            result["failure_observation_coverage"] = {
                "outcome_incomplete_observed_windows": incomplete,
                "unresolved_outcome_receipts": unresolved,
                "current_unresolved_outcome_receipts": current_counts.unresolved,
                "current_known_failure_lower_bound": current_counts.known_failures,
                "current_failure_count_complete": current_counts.complete_failures is not None,
            }
        context = [{
            "event_id": ev.event_id, "outcome": ev.outcome,
            "packets_per_second": getattr(ev, "packets_per_second", None),
            "bytes_dropped": getattr(ev, "bytes_dropped", None),
        } for ev in latest if ev.action == "ddos_signal" and ev.outcome != "failure"]
        if context:
            result["mitigation_context"] = context
        deviations: dict[str, float] = {}
        if len(series) == HISTORY:
            result.update(novelty(history, current))
            deviations = result["deviation"]
            for key, cap in (("loss_ratio", 1), ("severity", 10), ("latency_ms", 3600000)):
                if key in result["forecast"]:
                    interval = result["forecast"][key]
                    interval["upper"] = min(interval["upper"], cap)
            if shadow is not None:
                result["shadow_score"] = shadow_score(result["deviation"], now=int(time.time()), **shadow)
            for field, value in result["deviation"].items():
                if value >= 6:
                    result["signals"].append(field)
            if result["neighbor_distance"] >= 8:
                result["signals"].append("joint_anomaly")
            if set(current) != set(result["deviation"]) or result["drift"]:
                result["classification"] = "unknown"
            elif all(e.outcome == "success" for e in latest) and not current["denials"]:
                result["classification"] = "benign"
            else:
                result["classification"] = "unknown"

        # Only the absolute, one-sided tests use partial measurements. Keep
        # relative deviations, forecasts and shadow features on exact data.
        for sig in _detect_defensive_signals(kind, latest, current | lower_bounds, deviations, approved):
            if sig not in result["signals"]:
                result["signals"].append(sig)

        if "unapproved_peer_fanout" in result["signals"]:
            result["ai_attribution"] = "not_established"
        if result["signals"]:
            result["classification"] = "suspicious"
            correlated[asset].append(source)
        if decision and decision[0] in latest:
            result.update(classification="confirmed", reviewer=decision[1], reviewed_event=decision[0].event_id)
            correlated[asset].append(source)
        result["category"] = _classify_category(result["classification"], result["signals"])

    window_events = [e for e in events if e.observed >= until - WINDOW]
    return {"tenant": tenant, "until": until.isoformat(), "reports": reports,
            "state": "observed" if reports else "insufficient_evidence",
            "correlations": [{"asset": k, "sources": sorted(set(v))} for k, v in correlated.items()
                             if len(set(v)) >= 2],
            "incident_correlation": correlate_incidents(window_events, tenant=tenant, graph=graph),
            "class_counts": dict(Counter(r["classification"] for r in reports)),
            "category_counts": dict(Counter(r["category"] for r in reports)),
            "rca": rank(window_events, tenant=tenant, until=until, **graph) if graph else None,
            "promotion_eligible": False}


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tenant")
    parser.add_argument("--graph", type=Path)
    parser.add_argument("--graph-pin")
    args = parser.parse_args()
    tenant = args.tenant
    graph = None
    if args.graph or args.graph_pin:
        if not (args.graph and args.graph_pin):
            parser.error("both graph and independent pin are required")
        with args.graph.open("rb") as stream:
            data = stream.read(1048577)
        if len(data) > 1048576:
            raise ValueError("oversized graph")
        graph = {"edges": json.loads(data), "expected_pin": args.graph_pin}
    end = datetime.fromtimestamp(int(datetime.now(UTC).timestamp()) // 300 * 300, UTC)
    conn = await connect()
    try:
        rows = await read_events(conn, tenant, end - HISTORY * WINDOW, end, limit=10000)
    finally:
        await conn.close(timeout=3)
    shadow = None
    if os.getenv("OPSBLAZE_SHADOW_DIRECTORY"):
        try:
            shadow = load_release(Path(os.environ["OPSBLAZE_SHADOW_DIRECTORY"]), tenant=tenant,
                                  authority_pin=os.environ["OPSBLAZE_SHADOW_AUTHORITY_PIN"],
                                  revision=int(os.environ["OPSBLAZE_SHADOW_REVISION"]), now=int(time.time()))
        except (ValueError, KeyError):
            shadow = None
    result = analyze(rows, tenant, end, graph=graph, shadow=shadow)
    result["shadow_scores"] = sum(row.get("shadow_score") is not None for row in result["reports"])
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (ValueError, PermissionError, KeyError, OverflowError, RecursionError, asyncpg.PostgresError, OSError):
        sys.exit("security analysis unavailable")
