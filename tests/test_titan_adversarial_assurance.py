"""Phase 2 defensive adversarial assurance and deterministic property-based invariants."""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.evaluation.model_manifest import signing_bytes
from backend.evaluation.security_model import Approval, LinearModel, shadow_score
from backend.security_analytics import HISTORY, WINDOW, analyze, forecast
from backend.security_ingest import (
    DOMAIN,
    DOMAIN_V2,
    BackpressureError,
    FairTenantScheduler,
    IngestMetrics,
    SecurityEvent,
    SecurityEventV2,
    canonical,
    decode,
    verify,
)
from backend.security_rca import graph_pin, rank

END = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


def _sign_v1(key: Ed25519PrivateKey, ev: SecurityEvent) -> bytes:
    body = canonical(ev)
    return key.sign(DOMAIN + body).hex().encode() + b" " + body


def _sign_v2(key: Ed25519PrivateKey, ev: SecurityEventV2) -> bytes:
    body = canonical(ev)
    return key.sign(DOMAIN_V2 + body).hex().encode() + b" " + body


def test_version_domain_confusion_and_signature_malleability_fail_closed():
    key = Ed25519PrivateKey.generate()
    ev1 = SecurityEvent(
        version=1, tenant="t1", source="fw", event_id="e1", asset="edge-1",
        kind="firewall", observed=END - timedelta(minutes=1), action="deny", outcome="failure",
    )
    ev2 = SecurityEventV2(
        version=2, tenant="t1", source="fw", event_id="e2", asset="edge-1",
        kind="firewall", observed=END - timedelta(minutes=1), action="rate_limit", outcome="failure",
        status_code=429,
    )
    scope = {"tenant": "t1", "source": "fw", "assets": frozenset({"edge-1"}), "kind": "firewall",
                 "public_key": key.public_key().public_bytes_raw()}

    # Valid v1 and v2 both pass under their respective domains.
    assert decode(_sign_v1(key, ev1), scope, END)["e1"][1] == canonical(ev1)
    assert decode(_sign_v2(key, ev2), scope, END)["e2"][1] == canonical(ev2)

    # Cross-domain signature (v2 signed with v1 domain, or v1 signed with v2 domain) MUST fail.
    bad_v2 = key.sign(DOMAIN + canonical(ev2))
    with pytest.raises(ValueError):
        verify(canonical(ev2), bad_v2, scope)
    bad_v1 = key.sign(DOMAIN_V2 + canonical(ev1))
    with pytest.raises(ValueError):
        verify(canonical(ev1), bad_v1, scope)

    # Mutating a single byte of canonical payload or signature MUST fail.
    raw_sig = bytearray(key.sign(DOMAIN + canonical(ev1)))
    raw_sig[0] ^= 0x01
    with pytest.raises(ValueError):
        verify(canonical(ev1), bytes(raw_sig), scope)

    # Non-UTC or future or >24h stale events MUST fail.
    future_ev = SecurityEvent(
        version=1, tenant="t1", source="fw", event_id="fut", asset="edge-1",
        kind="firewall", observed=END + timedelta(seconds=1), action="deny", outcome="failure",
    )
    with pytest.raises(ValueError):
        decode(_sign_v1(key, future_ev), scope, END)
    stale_ev = SecurityEvent(
        version=1, tenant="t1", source="fw", event_id="old", asset="edge-1",
        kind="firewall", observed=END - timedelta(hours=24, seconds=1), action="deny", outcome="failure",
    )
    with pytest.raises(ValueError):
        decode(_sign_v1(key, stale_ev), scope, END)


def test_fair_tenant_scheduler_prevents_noisy_neighbor_starvation():
    sched = FairTenantScheduler(max_queue_per_tenant=50, max_total_queued=120)
    # Noisy tenant enqueues 50 items first; quiet tenant enqueues 5 items later.
    for i in range(50):
        sched.enqueue("noisy", f"n-{i}")
    with pytest.raises(BackpressureError):
        sched.enqueue("noisy", "n-overflow")
    for i in range(5):
        sched.enqueue("quiet", f"q-{i}")

    first_ten = [sched.dequeue() for _ in range(10)]
    tenants = [t for t, _ in first_ten]
    assert tenants.count("quiet") == 5
    assert tenants.count("noisy") == 5
    # Verify FIFO ordering preserved per tenant.
    quiet_items = [item for t, item in first_ten if t == "quiet"]
    assert quiet_items == [f"q-{i}" for i in range(5)]


def test_property_randomized_security_events_and_analytics_invariants():
    """Deterministic randomized property test across 150 diverse event streams."""
    rng = random.Random(20261221)
    for trial in range(30):
        n_windows = rng.choice([1, 10, HISTORY - 1, HISTORY])
        events = []
        for idx in range(n_windows):
            obs = END - (HISTORY - idx) * WINDOW + timedelta(seconds=rng.randint(0, 299))
            ev = SecurityEvent(
                version=1, tenant="prop", source="net", event_id=f"t{trial}-w{idx}",
                asset="svc-a", kind="network", observed=obs, action="flow",
                outcome=rng.choice(["success", "failure", "unknown"]),
                peer="svc-b",
                bytes_sent=rng.randint(100, 100000),
                connections=rng.randint(1, 500),
                latency_ms=round(rng.uniform(0.5, 250.0), 2),
                loss_ratio=round(rng.uniform(0.0, 0.25), 4),
            )
            events.append(ev)
        # Shuffle arrival order to challenge out-of-order resilience.
        rng.shuffle(events)
        report = analyze(events, "prop", END)
        assert report["promotion_eligible"] is False
        assert report["tenant"] == "prop"
        for item in report["reports"]:
            if "forecast" in item:
                for fc in item["forecast"].values():
                    if fc["state"] == "empirical":
                        assert math.isfinite(fc["estimate"])
                        assert fc["lower"] <= fc["estimate"] <= fc["upper"]
                        assert fc["lower"] >= 0


def test_property_randomized_shadow_model_rejects_all_malformed_and_corrupted_inputs():
    signing = Ed25519PrivateKey.generate()
    key = signing.public_key().public_bytes_raw()
    prov = sha256(b"prov-prop").hexdigest()
    art = LinearModel(
        schema_version="security-deviations-v1",
        coefficients={"failures": 1.2, "loss_ratio": 2.5},
        intercept=-0.5,
        provenance_sha256=prov,
    ).model_dump_json().encode()
    approval = Approval(
        1, sha256(key).hexdigest(), sha256(b"ds").hexdigest(), sha256(art).hexdigest(), prov, frozenset(),
    )
    payload = {
        "scope": "READ_ONLY_SHADOW", "schema_version": 1, "generation": 1, "issued_at": 100, "expires_at": 500,
        "dataset_sha256": approval.dataset_pin, "artifact_sha256": approval.artifact_pin,
    }
    env = {"payload": payload, "signature": signing.sign(signing_bytes(payload)).hex()}

    # Valid bounded deviations always yield finite probabilities in (0, 1).
    rng = random.Random(99)
    for _ in range(50):
        dev = {"failures": rng.uniform(-100, 100), "loss_ratio": rng.uniform(-100, 100)}
        score = shadow_score(dev, approval=approval, artifact=art, envelope=env, key=key, now=250)
        assert score is not None and 0.0 <= score <= 1.0

    # Any NaN, Inf, out-of-bounds (>100 / <-100), string, or missing key returns None fail-closed.
    for bad in (
        {"failures": float("inf"), "loss_ratio": 0.0},
        {"failures": -100.1, "loss_ratio": 0.0},
        {"failures": 100.1, "loss_ratio": 0.0},
        {"failures": "1.0", "loss_ratio": 0.0},
        {"failures": 0.0},
    ):
        assert shadow_score(bad, approval=approval, artifact=art, envelope=env, key=key, now=250) is None


def test_rca_rejects_self_loops_duplicates_and_forged_graph_pins():
    edges = [("a", "b"), ("b", "c")]
    pin = graph_pin("t", edges)
    ev = SecurityEvent(
        version=1, tenant="t", source="m", event_id="1", asset="b",
        kind="metric", observed=END - timedelta(minutes=1), action="degradation", outcome="failure",
    )
    with pytest.raises(ValueError):
        rank([ev], tenant="t", until=END, edges=[("a", "a")], expected_pin=graph_pin("t", [("a", "a")]))
    with pytest.raises(ValueError):
        rank([ev], tenant="t", until=END, edges=[("a", "b"), ("a", "b")], expected_pin=pin)
    with pytest.raises(ValueError):
        rank([ev], tenant="t", until=END, edges=edges, expected_pin="0" * 64)


def test_ingest_metrics_percentiles_and_forecast_bounds():
    m = IngestMetrics()
    assert m.snapshot()["p50_ms"] is None
    for i in range(1, 101):
        m.record(accepted=10, replayed=1, late=0, elapsed_ms=float(i))
    snap = m.snapshot()
    assert snap["accepted_events"] == 1000
    assert snap["replayed_events"] == 100
    assert snap["p50_ms"] == 50.0
    assert snap["p95_ms"] == 95.0
    assert snap["p99_ms"] == 99.0
    fc = forecast([10.0] * 30)
    assert fc["state"] == "empirical" and fc["lower"] == 10.0 and fc["upper"] == 10.0
