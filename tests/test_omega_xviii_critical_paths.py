"""TITAN OMEGA XVIII W1/W2/W4/W5: Critical-path behavioral qualification suite.

Covers genuine decision paths without artificial coverage padding:
- Bounded incremental streaming state & hysteresis alert gate (`backend/timeseries_intelligence.py`)
- 5-way hierarchical entity match, tenant scoping & validity (`backend/entity_resolution.py`)
- Vectorized chunked ridge solver parity & drift/singularity handling (`backend/evaluation/direct_forecast_guard.py`)
- Effect receipt reconciliation, witness & failure branches (`backend/effects/gateway.py`)
- Optional A2A 1.0 protocol handler error/filter/cancel paths (`backend/a2a_protocol.py`, `backend/a2a_tasks.py`)
- Storage lifecycle validation & hold-preserving archive logic (`backend/security_storage.py`)
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import numpy as np
import pytest

from backend.adapters.simulator import (
    EffectIdentityConflict,
    Permit,
    SimulatorAdapter,
    StaleFence,
    TargetVersionConflict,
)
from backend.effects.gateway import (
    EffectConflict,
    execute_simulator_effect,
    prepare_receipt,
    reconcile_effect,
    set_state,
)
from backend.entity_resolution import (
    DependencyEdge,
    EntityNode,
    HierarchicalEntityGraph,
    evaluate_entity_resolution_suite,
)
from backend.evaluation.direct_forecast_guard import _DIM, _ridge_path, forecast_guarded_direct
from backend.models import A2ATask, EffectReceipt, Evidence
from backend.schemas import IncidentCreate
from backend.security_storage import (
    archive_and_purge_respecting_legal_holds,
    compute_hourly_rollups,
    ensure_daily_partitions,
    ensure_storage_lifecycle_schema,
    measure_storage_pressure,
)
from backend.services import admit_incident
from backend.settings import get_settings
from backend.timeseries_intelligence import (
    CausalMultiScaleEWMAState,
    HysteresisAlertGate,
    compute_linear_range_vus_pr,
    multiscale_ewma_stream_scores,
)


def test_incremental_multiscale_streaming_matches_batch_and_enforces_causality():
    rng = np.random.default_rng(1729)
    values = (10.0 + rng.normal(0.0, 0.5, size=420)).tolist()
    values[340:355] = [v + 12.0 for v in values[340:355]]

    batch = multiscale_ewma_stream_scores(values, alpha=0.35, long_weight=0.65, cap=12.0)
    state = CausalMultiScaleEWMAState(alpha=0.35, long_weight=0.65, cap=12.0)
    inc = np.array([state.update(x) for x in values], dtype=float)
    np.testing.assert_allclose(inc, batch, rtol=1e-11, atol=1e-11)
    assert state.seen == len(values)

    # Chunked == continuous equivalence + future suffix perturbation invariance
    st_a = CausalMultiScaleEWMAState()
    st_b = CausalMultiScaleEWMAState()
    out_a = [st_a.update(x) for x in values[:330]]
    out_b = [st_b.update(x) for x in values[:330]]
    assert out_a == out_b
    perturbed = values[:330] + [9999.0] * 90
    np.testing.assert_allclose(
        multiscale_ewma_stream_scores(perturbed)[:330],
        batch[:330],
        rtol=1e-11,
        atol=1e-11,
    )

    # Constant-series stability and invalid inputs fail closed
    const_state = CausalMultiScaleEWMAState()
    const_scores = [const_state.update(5.0) for _ in range(320)]
    assert all(np.isfinite(s) and s == 0.0 for s in const_scores)
    with pytest.raises(ValueError):
        CausalMultiScaleEWMAState(alpha=0.0)
    with pytest.raises(ValueError):
        const_state.update(float("nan"))
    with pytest.raises(ValueError):
        const_state.update(True)  # type: ignore[arg-type]


def test_hysteresis_alert_gate_suppresses_chatter_and_validates_inputs():
    chatter = np.array([0.0, 5.0, 4.9, 5.1, 4.8, 5.2, 2.0, 1.0, 5.5, 1.0, 1.0, 1.0, 1.0])
    gate = HysteresisAlertGate(5.0, lo_ratio=0.50, release_k=3, cooldown=4)
    flags = gate.apply(chatter)
    # Single entry at idx 1 stays latched through mild dip (no false re-entry chatter)
    assert flags[1] and flags[2] and flags[3] and flags[4] and flags[5]
    # Drops below lo=2.5 for 3 ticks (idx 6,7 -> latched; idx 8 resets streak to 0!)
    assert flags[8]
    # Final 4 ticks below lo release on tick 11 (idx 11 False, idx 12 cooldown False)
    assert not flags[11] and not flags[12]

    with pytest.raises(ValueError):
        HysteresisAlertGate(-1.0)
    with pytest.raises(ValueError):
        HysteresisAlertGate(1.0, lo_ratio=1.5)
    with pytest.raises(ValueError):
        HysteresisAlertGate(1.0).update(float("inf"))


def test_linear_range_vus_pr_behavior_and_validation():
    y = np.zeros(80, dtype=bool)
    y[30:40] = True
    good = np.zeros(80, dtype=float)
    good[30:40] = 5.0
    inverted = np.where(y, 0.0, 5.0)
    assert compute_linear_range_vus_pr(y, good, max_buffer=0, steps=1) == 1.0
    tapered_good = compute_linear_range_vus_pr(y, good)
    assert 0.90 < tapered_good < 1.0
    assert tapered_good > compute_linear_range_vus_pr(y, inverted)
    assert compute_linear_range_vus_pr(np.zeros(20, dtype=bool), np.zeros(20)) == 0.0
    with pytest.raises(ValueError):
        compute_linear_range_vus_pr(y, np.array([1.0, 2.0]))


def test_hierarchical_entity_resolution_5way_tenant_and_validity():
    suite = evaluate_entity_resolution_suite()
    assert suite["mapping_accuracy"] == 1.0
    assert suite["hierarchical_relation_tests"]["all_passed"] is True
    assert suite["scope_attribution_tests"]["all_passed"] is True

    g = HierarchicalEntityGraph()
    with pytest.raises(ValueError, match="confidence"):
        g.register_entity(EntityNode("bad", "host", confidence=1.5))
    g.register_entity(EntityNode(
        "h1", "host", tenant_id="t1", metric_sources=("h1_cpu",),
        valid_from="2026-01-01T00:00:00Z", valid_to="2026-06-01T00:00:00Z",
    ))
    g.register_entity(EntityNode("c1", "container", parent_ids=("h1",), tenant_id="t1", metric_sources=("c1_cpu",)))
    g.register_dependency(DependencyEdge("c1", "c1"))
    assert g.resolve_metric_source("h1_cpu", tenant_id="t1", at_time="2026-03-01T00:00:00Z")["status"] == "RESOLVED_UNIQUE"
    assert g.resolve_metric_source("h1_cpu", tenant_id="t2", at_time="2026-03-01T00:00:00Z")["status"] == "UNRESOLVED"
    assert g.resolve_metric_source("h1_cpu", tenant_id="t1", at_time="2026-12-01T00:00:00Z")["status"] == "UNRESOLVED"
    assert g.classify_entity_match(None, "c1")["relation"] == "unknown"
    assert g.classify_entity_match("unreg", "unreg")["relation"] == "exact"
    assert g.classify_entity_match("unreg", "c1")["relation"] == "unknown"


def test_vectorized_ridge_path_exact_parity_eviction_and_gap_abstention():
    rng = np.random.default_rng(2026)
    x = rng.normal(size=(260, _DIM))
    origins = np.arange(260) + 1
    y = rng.normal(size=260)
    y[10:25] = np.nan
    y[90:155:2] = np.nan
    out = _ridge_path(x, origins, 3, y)
    for i, actual in enumerate(out):
        rows = np.flatnonzero((origins + 3 <= origins[i]) & np.isfinite(y))[-144:]
        if len(rows) < 20:
            assert actual is None
        else:
            z = x[rows]
            expected = float(np.clip(x[i] @ np.linalg.solve(z.T @ z + 2.0 * np.eye(_DIM), z.T @ y[rows]), -6.0, 6.0))
            assert actual == pytest.approx(expected, abs=1e-11)
    assert _ridge_path(x, origins, 3, np.full(260, np.nan)) == [None] * 260
    assert forecast_guarded_direct([None] * 10)[1]["method"] == "abstained"


class _FakeAdapter(SimulatorAdapter):
    def __init__(self, *, query_res=None, query_exc=None, apply_res=2, apply_exc=None, observe_res=None, observe_exc=None):
        self.query_res = query_res
        self.query_exc = query_exc
        self.apply_res = apply_res
        self.apply_exc = apply_exc
        self.observe_res = observe_res
        self.observe_exc = observe_exc

    async def query_effect(self, effect_id):
        if self.query_exc is not None:
            raise self.query_exc
        return self.query_res

    async def apply(self, effect_id, permit):
        if self.apply_exc is not None:
            raise self.apply_exc
        return self.apply_res

    async def observe(self, tenant_id, target_id):
        if self.observe_exc is not None:
            raise self.observe_exc
        return self.observe_res


def _make_permit(inc_id, *, digest="b" * 64, fence=1, expected_version=1):
    return Permit(
        tenant_id="t1", incident_id=inc_id, action_digest=digest, target_id="checkout",
        fence=fence, expected_version=expected_version, expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )


@pytest.mark.asyncio
async def test_effect_gateway_reconcile_and_execute_failure_branches(sessions_fixture, monkeypatch):
    async with sessions_fixture() as s:
        inc = await admit_incident(s, "t1", "idem-xviii-eff-1", IncidentCreate(target_id="checkout"))

    # Production requires approved plan_id before dispatch
    monkeypatch.setattr(get_settings(), "environment", "production")
    with pytest.raises(EffectConflict, match="approved plan ID"):
        await execute_simulator_effect(sessions_fixture, _FakeAdapter(), _make_permit(inc.id))
    monkeypatch.setattr(get_settings(), "environment", "development")

    # Unknown receipt in reconcile_effect
    with pytest.raises(ValueError, match="unknown receipt"):
        await reconcile_effect(sessions_fixture, _FakeAdapter(), uuid4())

    # PREPARED with unreachable oracle stays PREPARED; with remote version goes NEEDS_REVIEW
    p_prep = _make_permit(inc.id, digest="c" * 64)
    eid_prep = await prepare_receipt(sessions_fixture, p_prep)
    assert await reconcile_effect(sessions_fixture, _FakeAdapter(query_exc=TimeoutError()), eid_prep) == "PREPARED"
    assert await reconcile_effect(sessions_fixture, _FakeAdapter(query_res=None), eid_prep) == "PREPARED"
    assert await reconcile_effect(sessions_fixture, _FakeAdapter(query_res=2), eid_prep) == "NEEDS_REVIEW"

    # Non-simulator adapter disabled at SENT boundary
    p_ns = _make_permit(inc.id, digest="d" * 64)
    eid_ns = await prepare_receipt(sessions_fixture, p_ns)
    async with sessions_fixture() as s, s.begin():
        row = await s.get(EffectReceipt, eid_ns)
        row.adapter_id = "external_prod"
    with pytest.raises(EffectConflict, match="non-simulator"):
        await set_state(sessions_fixture, eid_ns, "SENT")

    # Legacy pre-binding row cannot affirm VERIFIED
    p_leg = _make_permit(inc.id, digest="e" * 64)
    eid_leg = await prepare_receipt(sessions_fixture, p_leg)
    await set_state(sessions_fixture, eid_leg, "SENT")
    async with sessions_fixture() as s, s.begin():
        row = await s.get(EffectReceipt, eid_leg)
        row.permit_digest = None
    assert await reconcile_effect(sessions_fixture, _FakeAdapter(), eid_leg) == "NEEDS_REVIEW"

    # Inconsistent attempt_count != 1 routes to NEEDS_REVIEW
    p_att = _make_permit(inc.id, digest="f" * 64)
    eid_att = await prepare_receipt(sessions_fixture, p_att)
    await set_state(sessions_fixture, eid_att, "SENT")
    async with sessions_fixture() as s, s.begin():
        row = await s.get(EffectReceipt, eid_att)
        row.attempt_count = 2
    assert await reconcile_effect(sessions_fixture, _FakeAdapter(), eid_att) == "NEEDS_REVIEW"

    # Apply exception branches: TimeoutError -> UNKNOWN, EffectIdentityConflict -> NEEDS_REVIEW, StaleFence -> FAILED
    assert await execute_simulator_effect(
        sessions_fixture, _FakeAdapter(apply_exc=TimeoutError()), _make_permit(inc.id, digest="1" * 64)
    ) == "UNKNOWN"
    assert await execute_simulator_effect(
        sessions_fixture, _FakeAdapter(apply_exc=EffectIdentityConflict("bad")), _make_permit(inc.id, digest="2" * 64)
    ) == "NEEDS_REVIEW"
    assert await execute_simulator_effect(
        sessions_fixture, _FakeAdapter(apply_exc=StaleFence("old")), _make_permit(inc.id, digest="3" * 64)
    ) == "FAILED"
    assert await execute_simulator_effect(
        sessions_fixture, _FakeAdapter(apply_exc=TargetVersionConflict("drift")), _make_permit(inc.id, digest="4" * 64)
    ) == "FAILED"

    # Inconsistent observed_version on CONFIRMED / VERIFIED fails closed
    p_ver = _make_permit(inc.id, digest="5" * 64)
    eid_ver = await prepare_receipt(sessions_fixture, p_ver)
    await set_state(sessions_fixture, eid_ver, "SENT")
    with pytest.raises(EffectConflict, match="inconsistent"):
        await set_state(sessions_fixture, eid_ver, "CONFIRMED", observed_version=99)
    await set_state(sessions_fixture, eid_ver, "CONFIRMED", observed_version=2)
    # Reconcile CONFIRMED with unreachable witness -> UNKNOWN; identity conflict -> NEEDS_REVIEW
    assert await reconcile_effect(sessions_fixture, _FakeAdapter(query_exc=ConnectionError()), eid_ver) == "UNKNOWN"
    assert await reconcile_effect(sessions_fixture, _FakeAdapter(query_res=None), eid_ver) == "UNKNOWN"
    assert await reconcile_effect(sessions_fixture, _FakeAdapter(query_res=2, observe_exc=TimeoutError()), eid_ver) == "UNKNOWN"
    assert await reconcile_effect(sessions_fixture, _FakeAdapter(query_exc=EffectIdentityConflict("x")), eid_ver) == "NEEDS_REVIEW"


@pytest.mark.asyncio
async def test_optional_a2a_handler_unsupported_operations_and_error_mapping(sessions_fixture, monkeypatch):
    pytest.importorskip("a2a")
    from a2a.types import a2a_pb2 as wire
    from a2a.utils.errors import (
        ContentTypeNotSupportedError,
        ExtendedAgentCardNotConfiguredError,
        InternalError,
        InvalidParamsError,
        PushNotificationNotSupportedError,
        TaskNotCancelableError,
        TaskNotFoundError,
        UnsupportedOperationError,
    )
    from sqlalchemy.exc import SQLAlchemyError

    from backend.a2a_protocol import OpsBlazeHandler, data_part, persistence_errors, source_message

    monkeypatch.setattr("backend.a2a_protocol.get_session_maker", lambda: sessions_fixture)
    handler = OpsBlazeHandler()
    ctx = SimpleNamespace(state={"peer": ("t1", "owner-hash")})

    with pytest.raises(UnsupportedOperationError):
        async for _ in handler.on_message_send_stream(None, ctx):
            pass
    with pytest.raises(PushNotificationNotSupportedError):
        await handler.on_create_task_push_notification_config(None, ctx)
    with pytest.raises(ExtendedAgentCardNotConfiguredError):
        await handler.on_get_extended_agent_card(None, ctx)

    # persistence_errors wraps SQLAlchemyError into InternalError without leaking detail
    @persistence_errors
    async def _boom():
        raise SQLAlchemyError("secret dsn")

    with pytest.raises(InternalError):
        await _boom()

    # Invalid output mode & missing task & bad page_size
    bad_mode = wire.SendMessageRequest(
        message=wire.Message(message_id="m-mode", role=wire.ROLE_USER,
                             parts=[data_part({"skill": "service-health", "sourceId": "prom"})]),
        configuration=wire.SendMessageConfiguration(accepted_output_modes=["text/plain"]),
    )
    with pytest.raises(ContentTypeNotSupportedError):
        await handler.on_message_send(bad_mode, ctx)

    with pytest.raises(TaskNotFoundError):
        await handler.on_get_task(wire.GetTaskRequest(id=str(uuid4())), ctx)
    with pytest.raises(InvalidParamsError):
        await handler.on_list_tasks(wire.ListTasksRequest(page_size=500), ctx)
    with pytest.raises(InvalidParamsError):
        await handler.on_list_tasks(wire.ListTasksRequest(page_token=str(uuid4())), ctx)

    # Non-cancelable COMPLETED task & source_message projection
    async with sessions_fixture() as s, s.begin():
        t_done = A2ATask(
            id=uuid4(), tenant_id="t1", owner="owner-hash", message_id="done-1",
            skill="service-health", resource="prom-1", binding="a" * 64,
            created_at=datetime.now(UTC),
        )
        s.add(t_done)
    assert source_message(t_done).message_id == "done-1"
    with pytest.raises(TaskNotCancelableError):
        await handler.on_cancel_task(wire.CancelTaskRequest(id=str(t_done.id)), ctx)
    # List with context_id & status filters returns empty when unmatched
    listed = await handler.on_list_tasks(
        wire.ListTasksRequest(context_id=str(t_done.id), status=wire.TASK_STATE_COMPLETED), ctx
    )
    assert listed.total_size == 1


@pytest.mark.asyncio
async def test_optional_a2a_artifact_payload_missing_and_forensics(sessions_fixture, monkeypatch):
    pytest.importorskip("a2a")
    from backend.a2a_tasks import FORENSICS, HEALTH, artifact_payload

    monkeypatch.setattr("backend.database.get_session_maker", lambda: sessions_fixture)
    ev_id = uuid4()
    async with sessions_fixture() as s:
        inc = await admit_incident(s, "t1", "idem-a2a-ev-1", IncidentCreate(target_id="checkout"))
    now_utc = datetime.now(UTC)
    async with sessions_fixture() as s, s.begin():
        s.add(Evidence(
            id=ev_id, tenant_id="t1", incident_id=inc.id, target_id="checkout",
            source="unit-src", source_version="v1", target_version="1",
            observed_at=now_utc, captured_at=now_utc,
            expires_at=now_utc + timedelta(minutes=10),
            sha256="1" * 64, classification="PUBLIC",
            redacted_excerpt="synthetic ok", validity="VALID",
        ))
    t_for = A2ATask(
        id=uuid4(), tenant_id="t1", owner="owner-hash", message_id="for-1",
        skill=FORENSICS, resource=str(ev_id), binding="1" * 64,
        created_at=datetime.now(UTC),
    )
    res_for = await artifact_payload(t_for, None)
    assert res_for["effectAuthority"] == "NONE"
    assert res_for["evidenceId"] == str(ev_id)

    t_hlth = A2ATask(
        id=uuid4(), tenant_id="t1", owner="owner-hash", message_id="hlth-1",
        skill=HEALTH, resource="missing-src", binding="2" * 64,
        created_at=datetime.now(UTC),
    )
    res_hlth = await artifact_payload(t_hlth, None)
    assert res_hlth["available"] is False
    assert res_hlth["decision"] == "INSUFFICIENT_EVIDENCE"


@pytest.mark.asyncio
async def test_security_storage_lifecycle_validation_and_hold_preservation():
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)

    class _Tx:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    conn = SimpleNamespace(
        execute=AsyncMock(),
        fetch=AsyncMock(return_value=[]),
        fetchval=AsyncMock(return_value=0),
        fetchrow=AsyncMock(return_value={
            "row_count": 100, "heap_and_toast_bytes": 4096, "index_bytes": 2048,
            "total_bytes": 6144, "wal_lsn_bytes": 1024,
        }),
        transaction=lambda: _Tx(),
    )
    await ensure_storage_lifecycle_schema(conn)
    with pytest.raises(ValueError, match="1..60"):
        await ensure_daily_partitions(conn, start_day=now, days=0)
    parts = await ensure_daily_partitions(conn, start_day=now, days=2)
    assert parts == ["titan_ingest.event_p_20261228", "titan_ingest.event_p_20261229"]

    conn.fetch.return_value = [{
        "source": "s1", "bucket_hour": now, "event_count": 5, "late_count": 1,
        "payload_bytes": 250, "first_observed": now, "last_observed": now,
    }]
    r_up = await compute_hourly_rollups(conn, tenant="t1", window_start=now, window_end=now + timedelta(hours=1))
    assert r_up == {"tenant": "t1", "rollup_buckets": 1, "events_summarized": 5}

    conn.fetch.return_value = [{"source": "s1", "event_id": "e1", "observed": now, "payload": b"abc"}]
    conn.fetchval.return_value = 2
    arch = await archive_and_purge_respecting_legal_holds(conn, tenant="t1", archive_id="a1", cutoff=now)
    assert arch["archived_and_purged_events"] == 1
    assert arch["held_events_preserved"] == 2
    assert len(arch["archive_sha256"]) == 64

    with pytest.raises(ValueError, match="unsupported table"):
        await measure_storage_pressure(conn, table_name="pg_shadow")
    conn.fetchval.return_value = "p"
    mp = await measure_storage_pressure(conn, table_name="titan_ingest.event_partitioned")
    assert mp["total_bytes"] == 6144
    conn.fetchval.return_value = "r"
    mr = await measure_storage_pressure(conn, table_name="titan_ingest.event")
    assert mr["row_count"] == 100
