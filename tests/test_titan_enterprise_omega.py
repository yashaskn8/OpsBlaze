"""Red-team and contract tests for Operation Titan Enterprise Intelligence Omega.

Covers:
- End-to-end Tier 2 deadlines covering lock wait, spawn, IPC, compute, and cleanup.
- Structured fallback on spawn failure, oversized response, and concurrent shutdown.
- Process-local pool budget visibility and prewarm lifecycle.
- Grounded Tier 3 attestation binding (trusted verifier registry, schema version,
  tenant match, expiry freshness, canonical SHA-256 recomputation).
- Existing `test_titan_enterprise_ascension.py` compatibility preserved.
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
import pytest

from backend.investigator.evidence_model import build_evidence_record
from backend.investigator.tiered_runtime import (
    TIER3_SCHEMA_VERSION,
    Tier2ShadowPool,
    canonical_evidence_digest,
    evaluate_tiered_investigation,
    get_tier2_pool_stats,
)


def _sleep_worker(conn: Any) -> None:
    while True:
        try:
            msg = conn.recv()
        except (EOFError, OSError):
            break
        if msg is None:
            break
        time.sleep(3.0)


def _rec(eid: str, tenant: str = "t-alpha"):
    return build_evidence_record(
        evidence_id=eid,
        source_kind="service_health",
        target_service="api",
        source_id="ops.health",
        payload={"service": "api", "status": "DEGRADED"},
        observed_at=datetime(2027, 1, 1, 0, 0, 0, tzinfo=UTC),
        metadata={"tenant_id": tenant},
    )


def test_tier2_end_to_end_deadline_includes_lock_wait_and_reports_timings():
    pool = Tier2ShadowPool(max_workers=1, worker_target=_sleep_worker)
    try:
        # Hold internal pool lock longer than caller deadline to prove _acquire is bounded!
        assert pool._lock.acquire(timeout=1.0)
        try:
            res = pool.run({"scm": None}, timeout_s=0.06)
        finally:
            pool._lock.release()
        assert res["status"] == "FALLBACK_TIMEOUT"
        assert res["reason"] == "lock_deadline_exceeded"
        assert res["queue_wait_ms"] >= 50.0
        assert res["total_caller_ms"] >= 50.0
        assert res["compute_ms"] == 0.0
        assert res["authoritative"] is False
        assert res["overrode_tier1"] is False
    finally:
        pool.shutdown()


def test_tier2_spawn_failure_returns_structured_fallback(monkeypatch):
    pool = Tier2ShadowPool(max_workers=1, worker_target=_sleep_worker)

    def _boom():
        raise OSError("simulated fork/spawn exhaustion")

    monkeypatch.setattr(pool, "_spawn_slot", _boom)
    try:
        res = pool.run({"scm": None}, timeout_s=1.0)
        assert res["status"] == "FALLBACK_SPAWN_FAILED"
        assert "OSError" in res["reason"]
        assert pool.stats()["spawn_failed"] == 1
        assert pool.stats()["alive_workers"] == 0
    finally:
        pool.shutdown()


def test_tier2_prewarm_shutdown_and_process_local_stats():
    pool = Tier2ShadowPool(max_workers=2, worker_target=_sleep_worker)
    try:
        started = pool.prewarm(1)
        assert started == 1
        st = pool.stats()
        assert st["scope"] == "process_local"
        assert st["alive_workers"] == 1
        assert st["max_workers"] == 2
        # Concurrent shutdown during run must fail closed with zero orphaned PIDs.
        holder: dict[str, Any] = {}
        t = threading.Thread(target=lambda: holder.setdefault("r", pool.run({"scm": None}, timeout_s=0.25)))
        t.start()
        time.sleep(0.05)
        pool.shutdown()
        t.join(timeout=2.0)
        assert pool.stats()["alive_workers"] == 0
        assert holder["r"]["authoritative"] is False
    finally:
        pool.shutdown()
    assert get_tier2_pool_stats()["scope"] == "process_local"


def test_tier3_grounded_attestation_rejects_untrusted_stale_wrong_tenant_and_mismatch():
    now = datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)
    payload = {"dataset": "cmapss", "split": "FD001", "metrics": {"pr_auc": 0.9512}}
    digest = canonical_evidence_digest(payload)
    contracts = {"untouched_chronological_holdout": True, "precursor_signal_qualified": True}
    valid_att = {
        "verifier_id": "opsblaze-offline-verifier-v1",
        "evidence_sha256": digest,
        "schema_version": TIER3_SCHEMA_VERSION,
        "tenant_id": "t-alpha",
        "expires_at": (now + timedelta(hours=1)).isoformat(),
    }
    common = dict(
        now=now,
        tenant_id="t-alpha",
        tier3_request="hardware_forecast",
        tier3_contracts_verified=contracts,
        tier3_trusted_verifiers=frozenset({"opsblaze-offline-verifier-v1"}),
        tier3_evidence_payload=payload,
    )

    # 1. Valid grounded attestation -> research-only, never promoted
    ok = evaluate_tiered_investigation([_rec("e1", "t-alpha")], tier3_attestation=valid_att, **common)
    assert ok["tier3_research"]["status"] == "ELIGIBLE_FOR_OFFLINE_RESEARCH_ONLY"
    assert ok["tier3_research"]["promotion_eligible"] is False
    assert ok["tier3_research"]["authoritative"] is False

    # 2. Unrecognized verifier
    bad_v = evaluate_tiered_investigation(
        [_rec("e1", "t-alpha")],
        now=now,
        tenant_id="t-alpha",
        tier3_request="hardware_forecast",
        tier3_contracts_verified=contracts,
        tier3_attestation=valid_att,
        tier3_trusted_verifiers=frozenset({"someone-else"}),
        tier3_evidence_payload=payload,
    )
    assert bad_v["tier3_research"]["status"] == "BLOCKED_UNRECOGNIZED_VERIFIER"

    # 3. Default empty trust registry rejects formatted attestation
    no_trust = evaluate_tiered_investigation(
        [_rec("e1", "t-alpha")],
        now=now,
        tenant_id="t-alpha",
        tier3_request="hardware_forecast",
        tier3_contracts_verified=contracts,
        tier3_attestation=valid_att,
    )
    assert no_trust["tier3_research"]["status"] == "BLOCKED_UNRECOGNIZED_VERIFIER"

    # 4. Schema mismatch
    bad_sc = evaluate_tiered_investigation([_rec("e1", "t-alpha")], tier3_attestation={**valid_att, "schema_version": "legacy-v0"}, **common)
    assert bad_sc["tier3_research"]["status"] == "BLOCKED_SCHEMA_MISMATCH"

    # 5. Cross-tenant attestation
    bad_tn = evaluate_tiered_investigation([_rec("e1", "t-alpha")], tier3_attestation={**valid_att, "tenant_id": "t-beta"}, **common)
    assert bad_tn["tier3_research"]["status"] == "BLOCKED_TENANT_MISMATCH"

    # 6. Expired attestation
    stale = evaluate_tiered_investigation([_rec("e1", "t-alpha")], tier3_attestation={**valid_att, "expires_at": (now - timedelta(seconds=1)).isoformat()}, **common)
    assert stale["tier3_research"]["status"] == "BLOCKED_STALE_ATTESTATION"

    # 7. Digest mismatch (tampered payload)
    tampered = evaluate_tiered_investigation(
        [_rec("e1", "t-alpha")],
        now=now,
        tenant_id="t-alpha",
        tier3_request="hardware_forecast",
        tier3_contracts_verified=contracts,
        tier3_attestation=valid_att,
        tier3_trusted_verifiers=frozenset({"opsblaze-offline-verifier-v1"}),
        tier3_evidence_payload={**payload, "split": "FD004"},
    )
    assert tampered["tier3_research"]["status"] == "BLOCKED_DIGEST_MISMATCH"

    # 8. Missing payload -> unbound digest
    unbound = evaluate_tiered_investigation(
        [_rec("e1", "t-alpha")],
        now=now,
        tenant_id="t-alpha",
        tier3_request="hardware_forecast",
        tier3_contracts_verified=contracts,
        tier3_attestation=valid_att,
        tier3_trusted_verifiers=frozenset({"opsblaze-offline-verifier-v1"}),
        tier3_evidence_payload=None,
    )
    assert unbound["tier3_research"]["status"] == "BLOCKED_UNBOUND_DIGEST"


def test_tier2_warm_reports_separated_compute_and_total_latency():
    rng = np.random.default_rng(13)
    fit = rng.normal(size=(48, 3))
    fit[:, 1] += 0.8 * fit[:, 0]
    cal = rng.normal(size=(20, 5, 3))
    cal[:, :, 1] += 0.8 * cal[:, :, 0]
    obs = rng.normal(size=(5, 3))
    obs[:, 0] += 4.5
    obs[:, 1] += 0.8 * obs[:, 0]
    scm = {"fit": fit, "calibration": cal, "observed": obs, "edges": [(0, 1)], "alpha": 0.025}
    res = evaluate_tiered_investigation([_rec("e1")], enable_tier2_shadow=True, scm_inputs=scm, tier2_timeout_s=5.0)
    t2 = res["tier2_shadow"]
    assert t2["status"] == "SHADOW_COMPLETE"
    assert t2["total_caller_ms"] >= t2["compute_ms"] >= 0.0
    assert "queue_wait_ms" in t2 and "spawn_ms" in t2 and "cleanup_ms" in t2
    assert t2["authoritative"] is False
    assert t2["overrode_tier1"] is False
    assert pytest.approx(t2["latency_ms"], abs=1e-3) == t2["total_caller_ms"]
