"""Hardening stress & contract tests for Operation Titan Enterprise Hardening.

Verifies:
- P0 Tiered runtime: OS-level process termination on timeout (zero leaked
  threads or child PIDs), shared pool fail-fast overload rejection, cheap
  pre-admission validation (dtypes, byte budget, DAG cycles, unknown keys,
  duplicate variables), cross-tenant evidence rejection, Tier 3 grounded
  attestation gate, and opt-in read-only `build_runtime_enrichment_summary` hook.
- P0 CollectorState.remember() / has_seen() O(1) index parity under external
  list replacement, mutation, duplicates, and eviction overflow.
- P1 18-scenario failure-boundary simulator recovery & resilience lab.
"""

from __future__ import annotations

import asyncio
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

import numpy as np
import pytest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record
from backend.investigator.runtime_causal import build_runtime_enrichment_summary
from backend.investigator.tiered_runtime import (
    MAX_SHADOW_BYTES,
    Tier2ShadowPool,
    evaluate_tiered_investigation,
    run_tier2_shadow_only,
)
from backend.live_collector import CollectorState
from scripts.titan_hardening_recovery_lab import run_hardening_recovery_lab


def _hang_worker(conn: Any) -> None:
    """Spawned test worker that intentionally hangs on every request."""
    while True:
        try:
            msg = conn.recv()
        except (EOFError, OSError):
            break
        if msg is None:
            break
        time.sleep(5.0)


def _rec(eid: str, svc: str = "api", *, tenant: str | None = None):
    md = {"tenant_id": tenant} if tenant is not None else {}
    return build_evidence_record(
        evidence_id=eid,
        source_kind="service_health",
        target_service=svc,
        source_id="ops.health",
        payload={"service": svc, "status": "DEGRADED"},
        observed_at=datetime(2027, 1, 1, 0, 0, 0, tzinfo=UTC),
        metadata=md,
    )


def _scm(seed: int = 3, n: int = 48, m: int = 20, w: int = 5, d: int = 3) -> dict[str, Any]:
    rng = np.random.default_rng(seed)
    fit = rng.normal(size=(n, d))
    fit[:, 1] += 0.8 * fit[:, 0]
    cal = rng.normal(size=(m, w, d))
    cal[:, :, 1] += 0.8 * cal[:, :, 0]
    obs = rng.normal(size=(w, d))
    obs[:, 0] += 4.5
    obs[:, 1] += 0.8 * obs[:, 0]
    return {"fit": fit, "calibration": cal, "observed": obs, "edges": [(0, 1)], "alpha": 0.025}


def test_tier2_pool_kills_hung_workers_with_zero_leaked_threads_or_pids():
    base_threads = threading.active_count()
    pool = Tier2ShadowPool(max_workers=2, worker_target=_hang_worker)
    try:
        for _ in range(3):
            res = pool.run({"scm": None}, timeout_s=0.08)
            assert res["status"] == "FALLBACK_TIMEOUT"
            assert res["authoritative"] is False
            assert res["overrode_tier1"] is False
        st = pool.stats()
        assert st["alive_workers"] == 0
        assert st["busy_workers"] == 0
        assert st["timed_out"] == 3
        assert st["terminated"] == 3
        assert threading.active_count() <= base_threads
    finally:
        pool.shutdown()


def test_tier2_pool_fail_fast_overload_under_concurrency():
    pool = Tier2ShadowPool(max_workers=2, worker_target=_hang_worker)
    try:
        with ThreadPoolExecutor(max_workers=6) as ex:
            futs = [ex.submit(pool.run, {"scm": None}, timeout_s=0.15) for _ in range(6)]
            results = [f.result() for f in futs]
        statuses = [r["status"] for r in results]
        assert statuses.count("FALLBACK_TIMEOUT") == 2
        assert statuses.count("FALLBACK_OVERLOADED") == 4
        assert pool.stats()["alive_workers"] == 0
        assert pool.stats()["overloaded"] == 4
    finally:
        pool.shutdown()


def test_tier2_pre_admission_validation_rejects_malformed_inputs():
    # Unknown keys
    bad_keys = _scm()
    bad_keys["extra"] = 1
    assert run_tier2_shadow_only(scm_inputs=bad_keys)["status"] == "FALLBACK_INVALID_INPUT"

    # Non-numeric dtype
    bad_dtype = _scm()
    bad_dtype["fit"] = bad_dtype["fit"].astype(str)
    assert run_tier2_shadow_only(scm_inputs=bad_dtype)["status"] == "FALLBACK_INVALID_INPUT"

    # Cyclic DAG
    cyc = _scm()
    cyc["edges"] = [(0, 1), (1, 0)]
    r_cyc = run_tier2_shadow_only(scm_inputs=cyc)
    assert r_cyc["status"] == "FALLBACK_INVALID_INPUT"
    assert r_cyc["reason"] == "cyclic_dag_edges"

    # Duplicate / out-of-range / self edges
    dup = _scm()
    dup["edges"] = [(0, 1), (0, 1)]
    assert run_tier2_shadow_only(scm_inputs=dup)["status"] == "FALLBACK_INVALID_INPUT"
    self_e = _scm()
    self_e["edges"] = [(0, 0)]
    assert run_tier2_shadow_only(scm_inputs=self_e)["status"] == "FALLBACK_INVALID_INPUT"

    # Byte budget exceeded
    big = {
        "fit": np.zeros((512, 20), dtype=np.float64),
        "calibration": np.zeros((256, 32, 20), dtype=np.float64),  # 1.25 MiB > 1 MiB
        "observed": np.zeros((32, 20), dtype=np.float64),
        "edges": [],
        "alpha": 0.05,
    }
    assert big["calibration"].nbytes > MAX_SHADOW_BYTES
    r_big = run_tier2_shadow_only(scm_inputs=big)
    assert r_big["status"] == "FALLBACK_BOUNDED_COST"
    assert r_big["reason"] == "byte_budget_exceeded"

    # Duplicate PAG variables
    pag_bad = {"data": np.zeros((30, 3)), "variables": ("a", "a", "b")}
    assert run_tier2_shadow_only(pag_inputs=pag_bad)["status"] == "FALLBACK_INVALID_INPUT"

    # Non-finite
    nf = _scm()
    nf["observed"][0, 0] = math.nan
    assert run_tier2_shadow_only(scm_inputs=nf)["status"] == "FALLBACK_NON_FINITE"


def test_tiered_runtime_rejects_cross_tenant_and_bare_tier3_booleans():
    now = datetime(2027, 1, 1, 0, 0, 10, tzinfo=UTC)
    with pytest.raises(ValueError, match="cross-tenant"):
        evaluate_tiered_investigation([_rec("e1", tenant="tenant-b")], now=now, tenant_id="tenant-a")

    bare = evaluate_tiered_investigation(
        [],
        tier3_request="hardware_forecast",
        tier3_contracts_verified={"untouched_chronological_holdout": True, "precursor_signal_qualified": True},
    )
    assert bare["tier3_research"]["status"] == "BLOCKED_UNVERIFIED_ATTESTATION"
    assert bare["promotion_eligible"] is False

    from datetime import timedelta

    from backend.investigator.tiered_runtime import TIER3_SCHEMA_VERSION, canonical_evidence_digest

    payload = {"audit": "ok"}
    attested = evaluate_tiered_investigation(
        [],
        now=now,
        tier3_request="hardware_forecast",
        tier3_contracts_verified={"untouched_chronological_holdout": True, "precursor_signal_qualified": True},
        tier3_attestation={
            "verifier_id": "offline-auditor-v1",
            "evidence_sha256": canonical_evidence_digest(payload),
            "schema_version": TIER3_SCHEMA_VERSION,
            "expires_at": (now + timedelta(hours=1)).isoformat(),
        },
        tier3_trusted_verifiers=frozenset({"offline-auditor-v1"}),
        tier3_evidence_payload=payload,
    )
    assert attested["tier3_research"]["status"] == "ELIGIBLE_FOR_OFFLINE_RESEARCH_ONLY"
    assert attested["tier3_research"]["promotion_eligible"] is False
    assert attested["tier3_research"]["authoritative"] is False


def test_runtime_causal_tier2_opt_in_is_bounded_and_non_executing():
    rep = analyze_operational_evidence([_rec("e1", tenant="lab")], now=datetime(2027, 1, 1, 0, 0, 10, tzinfo=UTC))
    off = build_runtime_enrichment_summary(rep, tenant_id="lab", incident_id="i1")
    assert off == {"enabled": False, "auto_execute": False, "promotion_eligible": False}

    on = build_runtime_enrichment_summary(
        rep,
        tenant_id="lab",
        incident_id="i1",
        enable_tier2_shadow=True,
        scm_inputs=_scm(),
        tier2_timeout_s=5.0,
    )
    assert on["auto_execute"] is False
    assert on["promotion_eligible"] is False
    assert on["tier2_shadow"]["authoritative"] is False
    assert on["tier2_shadow"]["overrode_tier1"] is False
    assert on["tier2_shadow"]["status"] == "SHADOW_COMPLETE"


def test_collector_state_seen_index_parity_and_external_mutation():
    st = CollectorState(max_seen_cache=5)
    assert st.remember("a") is True
    assert st.remember("a") is False
    assert st.has_seen("a") is True
    for ch in ("b", "c", "d", "e", "f"):
        assert st.remember(ch) is True
    # Oldest 'a' evicted; order strictly preserved
    assert st.seen_event_ids == ["b", "c", "d", "e", "f"]
    assert st.has_seen("a") is False
    assert st.has_seen("f") is True

    # External list replacement must transparently re-sync O(1) index
    st.seen_event_ids = ["x", "y"]
    assert st.has_seen("x") is True
    assert st.has_seen("f") is False
    assert st.remember("x") is False
    assert st.remember("z") is True

    # External in-place mutation preserving length must also re-sync (head/tail guard)
    st.seen_event_ids[0] = "w"
    assert st.has_seen("w") is True
    assert st.has_seen("x") is False


def test_hardening_recovery_lab_18_scenarios():
    summary = asyncio.run(run_hardening_recovery_lab())
    assert summary["scope"] == "ISOLATED_LOCAL_SIMULATOR_ONLY_NOT_PRODUCTION_AUTHORIZATION"
    assert summary["auto_execute"] is False
    assert summary["promotion_eligible"] is False
    assert summary["real_world_effect_authorized"] is False
    assert summary["total_scenarios"] == 18
    assert summary["passed"] == 18
    assert summary["falsely_verified"] == 0
    assert summary["unintended_effects"] == 0
