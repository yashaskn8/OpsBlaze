"""Tests for Phase 4 read-only defensive telemetry connectors and analytics."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.security_analytics import analyze
from backend.security_connectors import (
    CONNECTORS,
    normalize_batch,
    pseudonymize,
    sign_events_batch,
)
from backend.security_ingest import canonical, decode
from backend.security_rca import graph_pin
from backend.security_review import Confirmation

END = datetime(2026, 4, 1, 12, 0, tzinfo=UTC)
OBS = END - timedelta(seconds=60)
SALT = b"opsblaze-test-salt-key-32-bytes!"


def test_all_ten_defensive_connectors_normalize_pseudonymize_and_verify_roundtrip():
    ts_iso = OBS.isoformat()
    samples = {
        "zeek_conn": {
            "ts": OBS.timestamp(), "uid": "C123abc", "id.orig_h": "10.0.1.42", "id.resp_h": "198.51.100.7",
            "orig_bytes": 4096, "resp_bytes": 1024, "missed_bytes": 512, "duration": 0.25, "conn_state": "SF", "proto": "tcp",
        },
        "zeek_dns": {
            "ts": OBS.timestamp(), "uid": "D123abc", "id.orig_h": "10.0.1.42", "id.resp_h": "10.0.0.53",
            "query": "a" * 85 + ".example.internal", "rcode_name": "NOERROR", "rtt": 0.012, "proto": "udp",
        },
        "suricata_eve": {
            "timestamp": ts_iso, "event_type": "alert", "flow_id": "suri-99",
            "src_ip": "203.0.113.10", "dest_ip": "10.0.2.8", "proto": "TCP",
            "alert": {"severity": 1, "action": "blocked"},
        },
        "netflow": {
            "timestamp": ts_iso, "flow_id": "nf-1", "asset": "edge-gw", "peer_asset": "api",
            "bytes": 65536, "packets": 80, "dropped_packets": 20, "flows": 12, "rtt_ms": 42.5, "protocol": "tcp",
        },
        "dns": {
            "timestamp": ts_iso, "query_id": "q-1", "asset": "worker-1", "resolver": "coredns",
            "rcode": "NXDOMAIN", "latency_ms": 18.0,
        },
        "firewall": {
            "timestamp": ts_iso, "log_id": "fw-1", "gateway": "edge-fw", "client_ip": "198.51.100.88",
            "action": "rate_limit", "status_code": 429, "protocol": "tcp",
        },
        "prometheus": {
            "timestamp": ts_iso, "fingerprint": "prom-1", "service": "postgres", "state": "firing",
            "cpu_ratio": 0.94, "memory_ratio": 0.81, "disk_ratio": 0.72, "queue_depth": 120, "latency_ms": 420.0,
        },
        "otel_span": {
            "timestamp": int(OBS.timestamp() * 1e9), "span_id": "sp-1", "service_name": "api",
            "peer_service": "postgres", "status": "ERROR", "http_status_code": 503, "duration_ms": 950.0,
        },
        "idp_audit": {
            "timestamp": ts_iso, "audit_id": "idp-1", "service": "sso", "principal": "alice@corp.example",
            "event_type": "privilege", "outcome": "failure", "source_ip": "203.0.113.55",
        },
        "edr_alert": {
            "timestamp": ts_iso, "alert_id": "edr-1", "host": "node-7",
            "category": "process_anomaly", "severity": 9, "outcome": "unknown",
        },
        "k8s_cloud_audit": {
            "requestReceivedTimestamp": ts_iso, "auditID": "k8s-1", "platform": "kubernetes",
            "resource": "cluster-role", "verb": "rbac_change", "cluster": "prod-east",
            "namespace": "kube-system", "user": "svc-account-admin", "response_code": 403, "change_id": "chg-42",
        },
        "waf_event": {
            "timestamp": ts_iso, "ray_id": "waf-1", "service": "edge-api", "action": "rate_limit",
            "client_ip": "198.51.100.77", "requests": 320, "status_code": 429, "severity": 7,
        },
        "load_balancer": {
            "timestamp": ts_iso, "request_id": "lb-1", "backend": "checkout", "status_code": 503,
            "latency_ms": 1240.5, "connections": 410, "error_rate": 0.65,
        },
        "ddos_mitigation": {
            "timestamp": ts_iso, "mitigation_id": "ddos-1", "target_service": "edge-ingress",
            "attack_vector": "dns-amplification", "protocol": "udp", "packets_per_sec": 95000,
            "bytes_dropped": 12000000, "drop_ratio": 0.92, "state": "active",
        },
        "sbom_advisory": {
            "timestamp": ts_iso, "advisory_id": "CVE-2026-44123", "asset": "api-svc",
            "package_digest": "a" * 64, "severity": 9, "known_exploited": True,
        },
        "api_gateway_audit": {
            "timestamp": ts_iso, "request_id": "req-api-1", "service": "api-gateway",
            "status_code": 403, "authz_decision": "policy_violation",
            "principal": "bob@corp.example", "client_ip": "198.51.100.44", "latency_ms": 38.2,
        },
        "data_access_audit": {
            "timestamp": ts_iso, "audit_id": "data-1", "datastore": "core-ledger-db",
            "authorized": False, "principal": "analyst@corp.example", "bytes_transferred": 25000000,
        },
        "financial_txn_audit": {
            "timestamp": ts_iso, "txn_id": "txn-audit-1", "service": "txn-service",
            "status": "mismatch", "principal": "acct-synthetic-001",
        },
    }
    assert set(samples) == set(CONNECTORS)

    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes_raw()
    for name, rec in samples.items():
        events = normalize_batch(name, [rec], tenant="t-sec", source=f"src-{name}", salt=SALT)
        assert len(events) == 1
        ev = events[0]
        raw_json = canonical(ev).decode("utf-8")
        # Privacy check: raw IPs, emails, and long DNS queries must NEVER appear in canonical JSON.
        for sensitive in ("10.0.1.42", "198.51.100.7", "203.0.113.10", "alice@corp.example", "example.internal", "svc-account-admin"):
            assert sensitive not in raw_json, (name, sensitive, raw_json)
        signed = sign_events_batch(events, key)
        scope = {"tenant": "t-sec", "source": ev.source, "assets": frozenset({ev.asset}), "kind": ev.kind, "public_key": pub}
        decoded = decode(signed, scope, END)
        assert ev.event_id in decoded


def test_defensive_analytics_distinguishes_operational_suspicious_and_confirmed():
    ts_iso = OBS.isoformat()
    # 1. Pure operational failure: high packet loss & metric saturation
    net_ev = normalize_batch("netflow", [{
        "timestamp": ts_iso, "flow_id": "nf-op", "asset": "api", "peer_asset": "db",
        "bytes": 4096, "packets": 50, "dropped_packets": 50, "flows": 5, "rtt_ms": 1500.0,
    }], tenant="t", source="netflow", salt=SALT)
    prom_ev = normalize_batch("prometheus", [{
        "timestamp": ts_iso, "fingerprint": "p-sat", "service": "db", "state": "firing",
        "cpu_ratio": 0.95, "queue_depth": 150,
    }], tenant="t", source="prom", salt=SALT)

    # 2. Suspicious security observations: auth brute force, unexpected peer, cloud policy violation, EDR alert
    idp_evs = normalize_batch("idp_audit", [
        {"timestamp": ts_iso, "audit_id": f"id-{i}", "service": "auth", "principal": "bob@corp", "event_type": "login", "outcome": "failure", "source_ip": "198.51.100.2"}
        for i in range(6)
    ], tenant="t", source="idp", salt=SALT)
    unexp_ev = normalize_batch("netflow", [{
        "timestamp": ts_iso, "flow_id": "nf-unexp", "asset": "payments", "peer_asset": "unknown-ext",
        "bytes": 2048, "packets": 10, "dropped_packets": 0, "flows": 1,
    }], tenant="t", source="netflow2", salt=SALT)
    cloud_ev = normalize_batch("k8s_cloud_audit", [{
        "timestamp": ts_iso, "auditID": "cld-1", "platform": "cloud", "asset": "iam-root",
        "verb": "policy_violation", "response_code": 403, "change_id": "chg-bad",
    }], tenant="t", source="cloud", salt=SALT)
    edr_ev = normalize_batch("edr_alert", [{
        "timestamp": ts_iso, "alert_id": "edr-9", "host": "payments", "category": "file_integrity", "severity": 9,
    }], tenant="t", source="edr", salt=SALT)

    edges = [("api", "db")]
    graph = {"edges": edges, "expected_pin": graph_pin("t", edges)}
    all_events = net_ev + prom_ev + idp_evs + unexp_ev + cloud_ev + edr_ev

    res = analyze(all_events, "t", END, graph=graph)
    by_key = {(r["asset"], r["source"]): r for r in res["reports"]}

    assert by_key[("api", "netflow")]["category"] == "operational_failure"
    assert "packet_loss" in by_key[("api", "netflow")]["signals"]
    assert "network_degradation" in by_key[("api", "netflow")]["signals"]

    assert by_key[("db", "prom")]["category"] == "operational_failure"
    assert "resource_saturation" in by_key[("db", "prom")]["signals"]

    assert by_key[("auth", "idp")]["category"] == "suspicious_observation"
    assert "authentication_anomaly" in by_key[("auth", "idp")]["signals"]

    assert by_key[("payments", "netflow2")]["category"] == "suspicious_observation"
    assert "unexpected_service_communication" in by_key[("payments", "netflow2")]["signals"]

    assert by_key[("iam-root", "cloud")]["category"] == "suspicious_observation"
    assert "cloud_security_anomaly" in by_key[("iam-root", "cloud")]["signals"]
    assert "unusual_config_change" in by_key[("iam-root", "cloud")]["signals"]

    # Anomalous / suspicious observations NEVER become confirmed without independent review!
    assert res["category_counts"].get("confirmed_security_incident", 0) == 0

    # Adding an independent signed Confirmation promotes ONLY that exact event.
    reviewer_key = Ed25519PrivateKey.generate()
    pub = reviewer_key.public_key().public_bytes_raw()
    body = Confirmation(
        tenant="t", reviewer="sec-lead",
        issued=int(END.timestamp()) - 30, expires=int(END.timestamp()) + 300,
        observation_sha256=sha256(canonical(edr_ev[0])).hexdigest(),
    ).model_dump_json().encode()
    review = {"key": pub, "pin": sha256(pub).hexdigest(), "body": body,
                  "signature": reviewer_key.sign(b"opsblaze-confirmed-v1\x00" + body)}
    res_conf = analyze(all_events, "t", END, graph=graph, review=review)
    by_key_c = {(r["asset"], r["source"]): r for r in res_conf["reports"]}
    assert by_key_c[("payments", "edr")]["category"] == "confirmed_security_incident"
    assert res_conf["category_counts"]["confirmed_security_incident"] == 1


def test_connectors_fail_closed_on_malformed_inputs():
    with pytest.raises(ValueError):
        pseudonymize("", SALT)
    with pytest.raises(ValueError):
        normalize_batch("unknown_conn", [{}], tenant="t", source="s", salt=SALT)
    with pytest.raises(ValueError):
        normalize_batch("netflow", [{"timestamp": "not-a-date", "asset": "a", "peer_asset": "b"}], tenant="t", source="s", salt=SALT)
    with pytest.raises(ValueError):
        normalize_batch("otel_span", [{"timestamp": OBS.isoformat(), "service_name": "api", "peer_service": "api"}], tenant="t", source="s", salt=SALT)
    with pytest.raises(ValueError):
        normalize_batch("edr_alert", [{"timestamp": OBS.isoformat(), "host": "h1", "severity": 99}], tenant="t", source="s", salt=SALT)
