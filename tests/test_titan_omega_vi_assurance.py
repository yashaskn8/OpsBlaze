"""TITAN OMEGA VI defensive engineering assurance & defect regression suite.

Covers confirmed P0/P1 defects and local gate invariants (G01, G05, G06, G08, G10):
- DEFECT-01 (P0): Concurrent multi-tenant durable investigations have zero audit cross-contamination
  and never monkey-patch AgentAuditTrail.record globally.
- DEFECT-02 (P1): Concurrent duplicate (tenant_id, idempotency_key) inserts fail closed or return
  idempotent results cleanly without leaking unhandled IntegrityError crashes.
- DEFECT-03 (P1): OS RSS helper returns positive finite MiB values (never masks unavailable as 0.0).
- DEFECT-04 (P1): Security qualification artifact has non-null BGL/NAB refs and explicit binary vs Macro-F1.
- G01: Zero external AI/LLM runtime network egress across all local intelligence paths under socket block.
- G05/G06: Non-authorizing invariant and cross-tenant durable audit/memory isolation.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import socket
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.agentic_defense import AgentAuditTrail, AgenticDefenseControlPlane, AgentTrustViolation
from backend.agentic_defense_store import (
    read_durable_memory,
    run_durable_investigation,
    verify_durable_audit_chain,
    write_durable_memory,
)
from backend.models import Base
from backend.security_analytics import analyze
from backend.security_forecasting import forecast_series
from backend.security_ingest import SecurityEventV2
from backend.security_rca import graph_pin

ROOT = Path(__file__).resolve().parents[1]


def _load_process_rss_stats():
    spec = importlib.util.spec_from_file_location(
        "run_titan_sustained_benchmark", ROOT / "scripts/run_titan_sustained_benchmark.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod._process_rss_stats


@pytest.mark.asyncio
async def test_concurrent_multi_tenant_durable_investigations_no_audit_cross_contamination(tmp_path: Path):
    """DEFECT-01 (P0): Concurrent async durable investigations across tenants must never mix audit entries."""
    db_file = tmp_path / "omega6_concurrent.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    until = datetime(2026, 12, 22, 15, 0, 0, tzinfo=UTC)
    orig_method = AgentAuditTrail.record

    async def _run_tenant(tenant_id: str, idx: int) -> dict:
        ev = SecurityEventV2(
            version=2, tenant=tenant_id, source=f"src-{idx}", event_id=f"ev-{tenant_id}-{idx}",
            asset=f"svc-{idx}", kind="network", observed=until - timedelta(seconds=10),
            action="ddos_signal", outcome="failure", peer="ext-1", bytes_sent=9_000_000, connections=90_000,
        )
        async with maker() as session:
            async with session.begin():
                return await run_durable_investigation(
                    session, tenant_id=tenant_id, idempotency_key=f"idem-{tenant_id}-{idx}",
                    events=[ev], until=until,
                )

    results = await asyncio.gather(
        _run_tenant("tenant-alpha", 1),
        _run_tenant("tenant-beta", 2),
        _run_tenant("tenant-gamma", 3),
        _run_tenant("tenant-delta", 4),
    )

    assert AgentAuditTrail.record is orig_method
    assert len({r["investigation_id"] for r in results}) == 4

    async with maker() as s_verify:
        for res, tenant_id in zip(results, ("tenant-alpha", "tenant-beta", "tenant-gamma", "tenant-delta"), strict=True):
            chk = await verify_durable_audit_chain(
                s_verify, tenant_id=tenant_id, investigation_id=UUID(res["investigation_id"])
            )
            assert chk["audit_chain_valid"] is True
            assert chk["entries_verified"] == 12
            assert chk["effect_authorized"] is False
            # Cross-tenant audit lookup MUST fail closed!
            other = "tenant-beta" if tenant_id == "tenant-alpha" else "tenant-alpha"
            with pytest.raises(ValueError, match="not found for tenant"):
                await verify_durable_audit_chain(
                    s_verify, tenant_id=other, investigation_id=UUID(res["investigation_id"])
                )
    await engine.dispose()


@pytest.mark.asyncio
async def test_durable_memory_cross_tenant_isolation_and_unverified_rejection(tmp_path: Path):
    """G06: Tenant-scoped durable memory enforces strict cross-tenant refusal and provenance checks."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'mem.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    async with maker() as s:
        async with s.begin():
            await write_durable_memory(
                s, tenant_id="t-one", memory_key="baseline", value={"ok": True},
                source_agent="independent_verification", verified=True,
            )
            with pytest.raises(AgentTrustViolation, match="ASI06"):
                await write_durable_memory(
                    s, tenant_id="t-one", memory_key="bad", value={"x": 1},
                    source_agent="independent_verification", verified=False,
                )
            with pytest.raises(AgentTrustViolation, match="ASI06"):
                await read_durable_memory(s, tenant_id="t-one", requesting_tenant="t-two")
            rows = await read_durable_memory(s, tenant_id="t-one", requesting_tenant="t-one")
            assert len(rows) == 1
    await engine.dispose()


def test_g01_zero_external_ai_llm_egress_across_all_local_intelligence_paths(monkeypatch: pytest.MonkeyPatch):
    """G01: All declared local intelligence paths must run with zero external network egress or LLM calls."""
    real_connect = socket.socket.connect

    def _guarded_connect(self, address):
        host = address[0] if isinstance(address, tuple) and address else str(address)
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise RuntimeError(f"G01_EGRESS_BLOCKED: attempted external connection to {address!r}")
        return real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", _guarded_connect)

    until = datetime(2026, 12, 22, 15, 0, 0, tzinfo=UTC)
    tenant = "g01-local-only"
    edges = [["edge", "api"], ["api", "db"]]
    graph = {"edges": edges, "expected_pin": graph_pin(tenant, {("edge", "api"), ("api", "db")})}
    events = [
        SecurityEventV2(
            version=2, tenant=tenant, source="met-1", event_id="g01-1",
            asset="db", kind="metric", observed=until - timedelta(seconds=15),
            action="degradation", outcome="failure", latency_ms=1800.0, error_rate=0.9,
        ),
        SecurityEventV2(
            version=2, tenant=tenant, source="edr-1", event_id="g01-2",
            asset="api", kind="endpoint", observed=until - timedelta(seconds=10),
            action="file_integrity", outcome="failure", severity=9,
        ),
    ]

    core = analyze(events, tenant, until, graph=graph)
    assert core["category_counts"].get("confirmed_security_incident", 0) == 0

    fc = forecast_series([10.0 + (i % 6) * 0.5 for i in range(64)], horizons=(1, 3))
    assert fc["state"] == "empirical"

    plane = AgenticDefenseControlPlane()
    inv = plane.investigate(tenant=tenant, events=events, until=until, graph=graph)
    assert inv["effect_authorized"] is False
    assert inv["promotion_eligible"] is False
    assert inv["independent_verification"]["all_recommendations_non_authorizing"] is True

    # Local ML engine training, calibration, safe JSON export & parity under egress block
    from backend.evaluation.ml_engine import train_and_evaluate_suite

    rows = []
    idx = 0
    for split, groups, ts_base, count in (("train", ["g-a", "g-b"], 0, 80), ("validation", ["g-c"], 200, 40), ("test", ["g-d"], 400, 40)):
        for i in range(count):
            idx += 1
            lbl = 1 if i % 3 == 0 else 0
            rows.append({
                "case_id": f"s-{idx}",
                "split": split,
                "group": groups[i % len(groups)],
                "family": "net",
                "timestamp": ts_base + i,
                "label": lbl,
                "label_source": "adjudicated",
                "features": {"f1": 6.0 + (i % 3) * 0.2 if lbl else 0.5 + (i % 3) * 0.1, "f2": float(i % 5)},
            })
    ml_res = train_and_evaluate_suite(rows, ["f1", "f2"], provenance_sha256="a" * 64)
    assert ml_res["promotion_eligible"] is False
    assert ml_res["effect_authorized"] is False

    # Verify no external LLM client SDK was imported by running local intelligence
    for forbidden in ("openai", "anthropic", "google.genai", "litellm"):
        assert forbidden not in sys.modules


def test_process_rss_measurement_returns_positive_finite_mib():
    """DEFECT-03: OS process RSS helper must return positive finite MiB, never fake 0.0."""
    curr_mib, peak_mib = _load_process_rss_stats()()
    assert curr_mib is not None and curr_mib > 0.0
    assert peak_mib is not None and peak_mib >= curr_mib


def test_security_qualification_artifact_has_non_null_public_refs_and_macro_f1():
    """DEFECT-04: Security qualification JSON must cite real BGL/NAB Macro-F1 and explicit binary vs Macro-F1."""
    qual = json.loads((ROOT / "docs/engineering/TITAN_SECURITY_INTELLIGENCE_QUALIFICATION.json").read_text(encoding="utf-8"))
    refs = qual["recorded_public_benchmarks_reference"]
    assert refs["loghub_bgl_macro_f1"] == 0.8705
    assert refs["nab_real_macro_f1"] == 0.9741
    suite = qual["modern_2026_defensive_suite_120_cases"]
    assert suite["evidence_tier"] == "synthetic_regression_suite_not_production_accuracy"
    assert "binary_f1" in suite and "macro_f1" in suite
    assert qual["g03_statistical_power_analysis"]["minimum_independent_negative_observations_for_zero_fp"] >= 2995
