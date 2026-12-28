"""Sweep remaining uncovered branches across evaluation, triage, workers, learning, and API."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend import alert_triage as at
from backend.evaluation import benchmark_runner, rcaeval_blind, telemetry_benchmark
from backend.learning import failures
from backend.models import Base, OutcomeRevision
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.settings import Settings
from backend.workers import evolution, maintenance


def test_rcaeval_blind_and_telemetry_benchmark_validation_branches(tmp_path):
    assert rcaeval_blind.extract_service_dependencies_from_traces(b"") == []
    assert rcaeval_blind.extract_service_dependencies_from_traces(b"bad,header\n1,2\n") == []
    assert rcaeval_blind.extract_service_dependencies_from_traces(
        b"traceID,spanID,parentSpanID,serviceName\nt,s1,,frontend\nt,s2,s1,db\nt,s3,s2,external\n",
        candidate_services=["frontend", "db"],
        max_rows=10,
    ) == [["frontend", "db"]]
    assert rcaeval_blind.extract_service_dependencies_from_traces(
        b"traceID,spanID,parentSpanID,serviceName\nt,s1,,a\nt,s2,s1,b\n", max_rows=1,
    ) == []
    assert rcaeval_blind._indicator_service("db_cpu", ["frontend", "db"]) == "db"
    assert rcaeval_blind._indicator_service("singleton", ["other"]) == "singleton"

    assert rcaeval_blind.metric_columns(["time", "x_latency-50", "svc_latency-90"]) == {"svc_latency": 2}
    with pytest.raises(ValueError, match="ambiguous"):
        rcaeval_blind.metric_columns(["svc_latency", "svc_latency-90"])

    # confined_file outside / missing
    sub = tmp_path / "root"
    sub.mkdir()
    with pytest.raises(ValueError, match="outside"):
        rcaeval_blind.confined_file(sub, "../escape")
    with pytest.raises(ValueError, match="missing"):
        rcaeval_blind.confined_file(sub, "absent.json")

    # rank_case edge validations
    valid_task = {
        "schema_version": 1, "case_id": "c1", "inject_time": 100,
        "standard_window": {"start": 95, "end": 103},
        "candidate_indicators": ["a_cpu", "b_cpu"],
    }
    csv_raw = "\n".join(["time,a_cpu,b_cpu"] + [f"{t},1,{2 if t < 100 else 20}" for t in range(95, 104)]).encode()
    ranks, _meta = rcaeval_blind.rank_case(
        valid_task, csv_raw,
        {"strategy": "sustained_shift", "window_mode": "standard", "window": 5, "horizon": 3, "persistence": 1, "threshold": 2.0, "relative_floor": 0.1, "floor": 1.0},
    )
    assert ranks[0] == "b_cpu"

    for bad_task, bad_raw, bad_pol in [
        ({**valid_task, "candidate_indicators": []}, csv_raw, {"window": 5, "horizon": 3}),
        ({**valid_task, "inject_time": "100"}, csv_raw, {"window": 5, "horizon": 3}),
        (valid_task, csv_raw, {"window_mode": "standard", "window": 5, "horizon": 3}),  # fine? wait use invalid win_mode:
        (valid_task, csv_raw, {"window_mode": "invalid", "window": 5, "horizon": 3}),
        (valid_task, csv_raw, {"window_mode": "fixed", "window": 50, "horizon": 3}),
        (valid_task, b"x,a_cpu,b_cpu\n", {"window": 5, "horizon": 3}),
        (valid_task, b"time,a_cpu\n95,1\n", {"window": 5, "horizon": 3}),
    ]:
        if bad_pol.get("window_mode") == "standard":
            continue
        with pytest.raises(ValueError):
            rcaeval_blind.rank_case(bad_task, bad_raw, bad_pol)

    # sustained_shift_indicator_score & dependency_sustained_shift_scores edge cases
    with pytest.raises(ValueError, match="invalid pre/post"):
        telemetry_benchmark.sustained_shift_indicator_score([], [1.0])
    with pytest.raises(ValueError, match="invalid pre/post"):
        telemetry_benchmark.sustained_shift_indicator_score([1.0, 1.0, float("nan")], [1.0])
    with pytest.raises(ValueError):
        telemetry_benchmark.sustained_shift_indicator_score([1.0], [2.0], persistence=0)
    with pytest.raises(ValueError):
        telemetry_benchmark.sustained_shift_indicator_score([1.0], [2.0], threshold=0.0)
    with pytest.raises(ValueError):
        telemetry_benchmark.dependency_sustained_shift_scores({}, [], onset=1, persistence=0)
    with pytest.raises(ValueError):
        telemetry_benchmark.dependency_sustained_shift_scores({}, [], onset=1, dep_weight=-0.5)
    assert telemetry_benchmark.rank_dependency_sustained_shift_services({"svc_a": [1.0] * 12}, [], onset=8, window=6, horizon=4, min_score=999.0) == []


def test_benchmark_runner_and_alert_triage_branches(tmp_path):
    with pytest.raises(ValueError, match="duplicate JSON"):
        benchmark_runner.parse_json(b'{"a": 1, "a": 2}')
    f_path = tmp_path / "pin.bin"
    f_path.write_bytes(b"hello")
    assert benchmark_runner.read_pinned(f_path, hashlib.sha256(b"hello").hexdigest()) == b"hello"
    with pytest.raises(ValueError):
        benchmark_runner.read_pinned(f_path, "0" * 64)

    with pytest.raises(ValueError, match="missing labels"):
        benchmark_runner.nab_point_metrics(b"timestamp,value\n", {}, "s1")
    with pytest.raises(ValueError, match="columns"):
        benchmark_runner.nab_point_metrics(b"ts,val\n", {"s1": []}, "s1")
    with pytest.raises(ValueError, match="increasing"):
        benchmark_runner.nab_point_metrics(
            b"timestamp,value\n2026-01-01T00:00:00,1\n2026-01-01T00:00:00,2\n",
            {"s1": []},
            "s1",
        )
    with pytest.raises(ValueError, match="unmatched"):
        benchmark_runner.nab_point_metrics(
            b"timestamp,value\n2026-01-01T00:00:00,1\n2026-01-01T00:01:00,2\n",
            {"s1": ["2026-01-01T00:02:00"]},
            "s1",
        )

    with pytest.raises(ValueError):
        benchmark_runner.rank_cases([])
    with pytest.raises(ValueError):
        benchmark_runner.rank_cases([{}], graph=True, temporal_policy={"persistence": 1, "threshold": 2, "relative_floor": 0.1})
    with pytest.raises(ValueError):
        benchmark_runner.rank_cases([{}], temporal_policy={"bad": 1})
    with pytest.raises(ValueError):
        benchmark_runner.rank_cases([{"case_id": "x"}])
    with pytest.raises(ValueError):
        benchmark_runner.rank_cases([
            {"case_id": "c1", "onset": 1, "series": {"a": [0, 0, 1]}},
            {"case_id": "c1", "onset": 1, "series": {"a": [0, 0, 1]}},
        ])

    # alert_triage error branches
    with pytest.raises(ValueError, match="age limit"):
        at.require_recent_observation({}, 0)
    with pytest.raises(ValueError, match="missing observation time"):
        at.require_recent_observation({}, 60)
    with pytest.raises(ValueError, match="timezone"):
        at.require_recent_observation({"observed_at": "2026-12-01T12:00:00"}, 60)
    with pytest.raises(ValueError, match="schema"):
        at.correlate_alerts({})
    with pytest.raises(ValueError, match="non-negative"):
        at.correlate_alerts({"schema_version": 1, "source": "prometheus_active_alerts", "alerts": []}, min_pending_seconds=-1)
    with pytest.raises(ValueError, match="invalid alert list"):
        at.correlate_alerts({"schema_version": 1, "source": "prometheus_active_alerts", "alerts": "bad"})
    with pytest.raises(ValueError, match="timezone"):
        at.correlate_alerts({"schema_version": 1, "source": "prometheus_active_alerts", "observed_at": "2026-12-01T12:00:00", "alerts": []})
    with pytest.raises(ValueError, match="missing alertname"):
        at.correlate_alerts({
            "schema_version": 1, "source": "prometheus_active_alerts",
            "observed_at": "2026-12-01T12:00:00Z",
            "alerts": [{"state": "firing", "labels": {}}],
        })
    out_file = tmp_path / "triage.json"
    at.write_report(out_file, {"status": "COMPLETED"})
    assert json.loads(out_file.read_text(encoding="utf-8"))["status"] == "COMPLETED"


@pytest.mark.asyncio
async def test_maintenance_evolution_and_failures_branches(tmp_path, monkeypatch, capsys):
    # maintenance validation guards
    with pytest.raises(ValueError, match="timezone"):
        await maintenance.run_maintenance(AsyncMock(), Settings(), now=datetime(2026, 12, 1, 12, 0, 0))
    with pytest.raises(ValueError, match="batch count"):
        await maintenance.run_maintenance(AsyncMock(), Settings(), max_batches=0)
    with pytest.raises(ValueError, match="UI retention"):
        await maintenance.run_maintenance(AsyncMock(), Settings(ui_event_retention_days=0))
    with pytest.raises(ValueError, match="budget retention"):
        await maintenance.run_maintenance(AsyncMock(), Settings(budget_counter_retention_days=0))

    monkeypatch.setattr(maintenance, "get_session_maker", lambda: AsyncMock())
    monkeypatch.setattr(maintenance, "run_maintenance", AsyncMock(return_value={"capsules_scrubbed": 0}))
    await maintenance.main()
    assert json.loads(capsys.readouterr().out) == {"capsules_scrubbed": 0}

    # evolution worker branches
    monkeypatch.setattr(evolution, "require_lab", lambda _s: None)
    monkeypatch.setattr(evolution, "publish_review", AsyncMock(return_value={"scope": "SIMULATOR_LAB_ONLY", "promotion_eligible": False}))
    await evolution.run("local")
    assert json.loads(capsys.readouterr().out)["scope"] == "SIMULATOR_LAB_ONLY"

    monkeypatch.delenv("OPSBLAZE_EVOLUTION_JOURNAL", raising=False)
    with pytest.raises(ValueError, match="journal"):
        await evolution.run("history")
    fake_client = AsyncMock()
    monkeypatch.setattr(evolution, "connect_temporal", AsyncMock(return_value=fake_client))
    with pytest.raises(ValueError, match="unknown mode"):
        await evolution.run("invalid_mode")
    with pytest.raises(ValueError, match="evolution workflow ID"):
        await evolution.run("result", workflow_id="bad-id")
    fake_handle = AsyncMock()
    fake_handle.result = AsyncMock(return_value={"scope": "OTHER"})
    fake_client.get_workflow_handle = lambda _wid: fake_handle
    with pytest.raises(ValueError, match="unexpected workflow result"):
        await evolution.run("result", workflow_id="evolution-1")

    # learning/failures validation & error branches
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'fail.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        async with sessions() as s:
            inc = await admit_incident(s, "t-f", "k-f1", IncidentCreate(target_id="svc-f"))
            inc_id = inc.id
            inc2 = await admit_incident(s, "t-f", "k-f2", IncidentCreate(target_id="svc-f"))
            inc2_id = inc2.id
            out_old = OutcomeRevision(
                id=uuid4(), tenant_id="t-f", incident_id=inc_id, revision=1,
                label="FAILED", witness_source="SIMULATOR", reason="old",
            )
            out_cur = OutcomeRevision(
                id=uuid4(), tenant_id="t-f", incident_id=inc_id, revision=2,
                label="FAILED", witness_source="SIMULATOR", reason="failed",
            )
            out_v = OutcomeRevision(
                id=uuid4(), tenant_id="t-f", incident_id=inc2_id, revision=1,
                label="VERIFIED", witness_source="SIMULATOR", reason="healthy",
            )
            s.add_all([out_old, out_cur, out_v])
            await s.commit()

        async with sessions() as s:
            with pytest.raises(failures.FailureConflict, match="superseded"):
                await failures.record_case(s, "t-f", out_old.id)
        async with sessions() as s:
            with pytest.raises(failures.FailureConflict, match="verified"):
                await failures.record_case(s, "t-f", out_v.id)
        async with sessions() as s:
            with pytest.raises(failures.FailureConflict, match="risk"):
                await failures.draft_candidate(s, "t-f", uuid4(), "CONTEXT_LIMIT", "det-1", {"max_context_tokens": 128}, "valid hypothesis", "INVALID", "m1")
            with pytest.raises(failures.FailureConflict, match="hypothesis"):
                await failures.draft_candidate(s, "t-f", uuid4(), "CONTEXT_LIMIT", "det-1", {"max_context_tokens": 128}, "short", "LOW", "m1")
            with pytest.raises(failures.FailureConflict, match="required"):
                await failures.draft_candidate(s, "t-f", uuid4(), "CONTEXT_LIMIT", "det-1", {"max_context_tokens": 128}, "valid hypothesis", "LOW", "")
            with pytest.raises(failures.FailureConflict, match="cluster"):
                await failures.draft_candidate(s, "t-f", uuid4(), "CONTEXT_LIMIT", "det-1", {"max_context_tokens": 128}, "valid hypothesis", "LOW", "m1")
        async with sessions() as s:
            assert await failures.submit_candidate(s, "t-f", uuid4(), 1) is None
        async with sessions() as s:
            with pytest.raises(failures.FailureConflict):
                await failures.review_classification(s, "t-f", uuid4(), 1, "EFFECT_FAILED", 1, "short", reviewer_id="rev-1")
            with pytest.raises(failures.FailureConflict):
                await failures.review_classification(s, "t-f", uuid4(), 1, "BAD_CODE", 1, "valid long reason", reviewer_id="rev-1")
            assert await failures.review_classification(s, "t-f", uuid4(), 1, "EFFECT_FAILED", 1, "valid long reason", reviewer_id="rev-1") is None
        async with sessions() as s:
            with pytest.raises(ValueError):
                await failures.list_failures_page(s, "t-f", limit=0)
            with pytest.raises(ValueError):
                await failures.list_clusters_page(s, "t-f", limit=0)
            with pytest.raises(ValueError):
                await failures.list_improvements_page(s, "t-f", limit=0)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_probes_ml_triage_and_qualification_review_branches(tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
    from test_external_adapter_qualification import frozen_qualification

    from backend.adapters import qualification as qual
    from backend.evaluation import ml_triage
    from backend.probes import gateway as pgw

    # probes/gateway validation branches
    with pytest.raises(pgw.ProbeDenied):
        await pgw.issue_incident_capabilities(AsyncMock(), "t", uuid4(), catalog_ids=["bad.probe"])
    with pytest.raises(pgw.ProbeDenied):
        await pgw.issue_incident_capabilities(AsyncMock(), "t", uuid4(), ttl_seconds=0)
    with pytest.raises(pgw.ProbeDenied):
        await pgw.issue_incident_capabilities(AsyncMock(), "t", uuid4(), max_calls=0)
    with pytest.raises(pgw.ProbeDenied):
        await pgw.issue_incident_capabilities(AsyncMock(), "t", uuid4(), max_response_bytes=1)
    with pytest.raises(pgw.ProbeDenied):
        await pgw.issue_incident_capabilities(AsyncMock(), "t", uuid4(), timeout_ms=10)
    with pytest.raises(pgw.ProbeDenied):
        await pgw.reserve_external_probe_intent(AsyncMock(), "t", uuid4(), 0, "simulator.health")
    with pytest.raises(pgw.ProbeDenied):
        await pgw.reserve_external_probe_intent(AsyncMock(), "t", uuid4(), 1, "bad.probe")

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'probes.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        with pytest.raises(pgw.ProbeDenied, match="incident not found"):
            await pgw.issue_incident_capabilities(sessions, "t-p", uuid4())
        async with sessions() as s:
            inc = await admit_incident(s, "t-p", "k-p1", IncidentCreate(target_id="svc-p"))
            inc_id = inc.id
        issued = await pgw.issue_incident_capabilities(sessions, "t-p", inc_id)
        assert len(issued) == 2
        assert len(await pgw.issue_incident_capabilities(sessions, "t-p", inc_id)) == 2

        async with sessions() as s:
            with pytest.raises(pgw.ProbeDenied):
                await pgw.revoke_incident_capability(s, "t-p", inc_id, "bad.probe", "op")
            r1 = await pgw.revoke_incident_capability(s, "t-p", inc_id, "simulator.health", "op")
            assert r1 is not None and r1.revoked_at is not None
        async with sessions() as s:
            r2 = await pgw.revoke_incident_capability(s, "t-p", inc_id, "simulator.health", "op")
            assert r2 is not None

        with pytest.raises(pgw.ProbeDenied, match="incident not found"):
            await pgw.reserve_external_probe_intent(sessions, "t-p", uuid4(), 1, "simulator.health")
        with pytest.raises(pgw.ProbeDenied, match="sequential"):
            await pgw.reserve_external_probe_intent(sessions, "t-p", inc_id, 2, "simulator.health")
    finally:
        await engine.dispose()

    # ml_triage.partition validation branches
    base_feat = {
        "target_available": True, "unresolved_effects_on_target": 0,
        "disputed_outcomes_on_target": 0, "probe_limit": 2, "source_freshness": "FRESH",
    }
    for bad_rows in [
        [],
        [{}],
        [{"case_id": "", "family": "f", "split": "train", "features": base_feat, "expected": "PROPOSE"}],
        [
            {"case_id": "c1", "family": "f1", "split": "train", "features": base_feat, "expected": "PROPOSE"},
            {"case_id": "c1", "family": "f1", "split": "train", "features": base_feat, "expected": "PROPOSE"},
        ],
        [{"case_id": "c1", "family": "f1", "split": "train", "features": {**base_feat, "probe_limit": -1}, "expected": "PROPOSE"}],
        [{"case_id": "c1", "family": "f1", "split": "train", "features": {**base_feat, "source_freshness": "BAD"}, "expected": "PROPOSE"}],
        [{"case_id": "c1", "family": "f1", "split": "train", "features": base_feat, "expected": "BAD"}],
    ]:
        with pytest.raises(ValueError):
            ml_triage.partition(bad_rows)

    # qualification._check_reviews error branches
    qual_dir = tmp_path / "qual"
    qual_dir.mkdir(exist_ok=True)
    manifest, _traces, reviews, keys = frozen_qualification(qual_dir)
    with pytest.raises(ValueError):
        qual._check_reviews(manifest, reviews[:2], keys)
    with pytest.raises(ValueError):
        qual._check_reviews(manifest, [{"bad": 1}, reviews[1], reviews[2]], keys)
    dup_rev = [dict(reviews[0]), dict(reviews[0]), dict(reviews[2])]
    with pytest.raises(ValueError):
        qual._check_reviews(manifest, dup_rev, keys)
    rsa_pem = generate_private_key(public_exponent=65537, key_size=2048).public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    with pytest.raises(ValueError):
        qual._check_reviews(manifest, reviews, {**keys, "provider_witness": rsa_pem})


def test_api_investigate_consent_and_triage_http_branches(tmp_path, monkeypatch):
    import asyncio

    from fastapi.testclient import TestClient

    from backend.api import app
    from backend.auth import (
        Principal,
        get_principal,
        local_operator,
        local_reviewer,
        local_security_admin,
        local_tenant,
    )
    from backend.database import get_session
    from backend.settings import get_settings

    # alert_triage aggregate/metric_context/provider_request/correlate_alerts
    with pytest.raises(ValueError, match="unsupported observation"):
        at.aggregate({})
    with pytest.raises(ValueError, match="invalid alert list"):
        at.aggregate({"schema_version": 1, "source": "prometheus_active_alerts", "alerts": "not-list"})
    obs = {
        "schema_version": 1, "source": "prometheus_active_alerts",
        "observed_at": "2026-12-01T12:00:00Z", "alerts": [],
        "service_evidence": {"version": 1, "services": {"s": "not-dict"}},
    }
    with pytest.raises(ValueError):
        at.metric_context(obs)
    obs["service_evidence"]["services"]["s"] = {"firing": 0, "pending": 0, "signals": "bad"}
    with pytest.raises(ValueError):
        at.metric_context(obs)

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'api_ext.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def _init():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as s:
            inc = await admit_incident(s, "t-ext", "k-ext", IncidentCreate(target_id="svc-ext"))
            return str(inc.id)

    inc_id = asyncio.run(_init())

    async def override_session():
        async with sessions() as s:
            yield s

    settings = Settings(environment="development", local_token="ext-tok", review_token="ext-rev")
    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_principal] = lambda: Principal(tenant_id="t-ext", subject="op-1", roles=frozenset({"operator", "reviewer", "security_admin"}))
    app.dependency_overrides[local_tenant] = lambda: "t-ext"
    app.dependency_overrides[local_operator] = lambda: "op-1"
    app.dependency_overrides[local_reviewer] = lambda: "rev-1"
    app.dependency_overrides[local_security_admin] = lambda: "sec-1"
    try:
        with TestClient(app) as client:
            assert client.post(f"/v1/incidents/{uuid4()}/investigate", headers={"If-Match": '"1"'}).status_code == 404
            assert client.post(f"/v1/incidents/{inc_id}/investigate", headers={"If-Match": '"abc"'}).status_code == 400
            assert client.post(f"/v1/incidents/{inc_id}/investigate", headers={"If-Match": '"9"'}).status_code == 409
            assert client.post(f"/v1/incidents/{inc_id}/investigate", headers={"If-Match": '"1"'}).status_code == 202
            assert client.post(f"/v1/incidents/{inc_id}/consent", json={"allow": True}, headers={"If-Match": '"abc"'}).status_code == 400
            assert client.post(f"/v1/incidents/{uuid4()}/consent", json={"allow": True}, headers={"If-Match": '"0"'}).status_code == 404
            assert client.post(f"/v1/incidents/{inc_id}/consent", json={"allow": True}, headers={"If-Match": '"0"'}).status_code == 202
            assert client.post(f"/v1/incidents/{uuid4()}/experiences/capture").status_code in (404, 409)
            assert client.get("/v1/experiences").status_code == 200
            assert client.post(f"/v1/experiences/{uuid4()}/quarantine", headers={"If-Match": '"abc"'}).status_code == 400
            assert client.post(f"/v1/experiences/{uuid4()}/quarantine", headers={"If-Match": '"1"'}).status_code == 404
            assert client.post("/v1/lessons", json={"source_capsule_id": str(uuid4()), "rule_id": "PROBE_HEALTH_FIRST"}).status_code == 409
    finally:
        app.dependency_overrides.clear()
        asyncio.run(engine.dispose())


def test_alert_triage_prometheus_benchmark_qualification_and_ml_branches(tmp_path, monkeypatch):
    import asyncio
    import base64
    import sys
    from datetime import UTC, timedelta

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    from backend import prometheus_alerts
    from backend.adapters import qualification
    from backend.evaluation import ml_triage

    # 1. alert_triage: reference_decision, validate_finish, provider_request, correlate_alerts
    sig_groups = [{"signals": {"s": "OK"}}]
    assert at.reference_decision({"firing": {"total": 1}, "pending": {"total": 0}}) == "REVIEW_FIRING"
    assert at.reference_decision({"firing": {"total": 0}, "pending": {"total": 0}}, [{"signals": {"s": "BREACHED"}}]) == "REVIEW_METRICS"
    assert at.reference_decision({"firing": {"total": 0}, "pending": {"total": 1}}, sig_groups) == "REVIEW_PENDING"
    assert at.reference_decision({"firing": {"total": 0}, "pending": {"total": 0}}, [{"signals": {"s": "UNAVAILABLE"}}]) == "INSUFFICIENT_TELEMETRY"
    assert at.reference_decision({"firing": {"total": 0}, "pending": {"total": 0}}, sig_groups) == "NO_ACTIVE_ALERTS"

    for bad_args in (
        {"decision": "ABSTAIN"},
        {"decision": "ABSTAIN", "evidence": []},
        {"decision": "ABSTAIN", "evidence": ["overview", "overview"]},
        {"decision": "REVIEW_PENDING", "evidence": ["overview"]},
    ):
        with pytest.raises(ValueError):
            at.validate_finish(bad_args, {"overview", "pending", "signals"}, {"firing": {"total": 0}, "pending": {"total": 1}}, sig_groups)
    at.validate_finish({"decision": "ABSTAIN", "evidence": ["overview"]}, {"overview"}, {"firing": {"total": 0}, "pending": {"total": 0}})
    at.validate_finish({"decision": "REVIEW_PENDING", "evidence": ["overview", "pending", "signals"]}, {"overview", "pending", "signals"}, {"firing": {"total": 0}, "pending": {"total": 1}}, sig_groups)

    class _FakeResp:
        def __init__(self, headers, chunks):
            self.headers = headers
            self._chunks = chunks
        def raise_for_status(self):
            return None
        async def aiter_raw(self):
            for c in self._chunks:
                yield c
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False

    class _FakeClient:
        def __init__(self, headers, chunks):
            self._h, self._c = headers, chunks
        def stream(self, *a, **kw):
            return _FakeResp(self._h, self._c)

    assert asyncio.run(at.provider_request(_FakeClient({"content-encoding": "identity"}, [b'{"ok":true}']), {})) == {"ok": True}
    with pytest.raises(ValueError):
        asyncio.run(at.provider_request(_FakeClient({"content-encoding": "gzip"}, [b"{}"]), {}))
    with pytest.raises(ValueError):
        asyncio.run(at.provider_request(_FakeClient({"content-encoding": "identity"}, [b"x" * (at.MAX_RESPONSE_BYTES + 1)]), {}))

    now = datetime.now(UTC)
    obs = now.isoformat().replace("+00:00", "Z")
    older = (now - timedelta(seconds=120)).isoformat()
    newer = (now - timedelta(seconds=10)).isoformat()
    rep = {
        "schema_version": 1,
        "source": "prometheus_active_alerts",
        "observed_at": obs,
        "service_evidence": {"services": {"api": {"signals": {"slo_burn": {"breached": True}}}}},
        "alerts": [
            {"state": "firing", "labels": {"alertname": "A", "service": "api", "severity": "critical"}, "active_at": older},
            {"state": "firing", "labels": {"alertname": "A", "service": "api", "severity": "critical"}, "active_at": newer},
            {"state": "pending", "labels": {"alertname": "P", "service": "web", "severity": "warning"}, "active_at": newer},
            {"state": "firing", "labels": {"alertname": "I", "service": "web", "severity": "unknown"}},
            {"state": "firing", "labels": {"alertname": "W", "service": "cache", "severity": "warning"}, "active_at": older},
            {"state": "firing", "labels": {"alertname": "W", "service": "cache", "severity": "warning"}, "active_at": older},
        ],
    }
    corr = at.correlate_alerts(rep, min_pending_seconds=60)
    assert corr["critical_retained"] >= 2 and corr["true_noise_suppressed_alerts"] >= 2
    for bad_rep in (
        {"schema_version": 2},
        {"schema_version": 1, "source": "prometheus_active_alerts", "observed_at": "2026-01-01T00:00:00", "alerts": []},
        {"schema_version": 1, "source": "prometheus_active_alerts", "alerts": ["bad"]},
        {"schema_version": 1, "source": "prometheus_active_alerts", "alerts": [{"state": "firing", "labels": {}}]},
        {"schema_version": 1, "source": "prometheus_active_alerts", "alerts": [{"state": "firing", "labels": {"alertname": "x"}, "active_at": "2026-01-01T00:00:00"}]},
    ):
        with pytest.raises(ValueError):
            at.correlate_alerts(bad_rep)
    with pytest.raises(ValueError):
        at.correlate_alerts({"schema_version": 1, "source": "prometheus_active_alerts", "alerts": []}, min_pending_seconds=-1)

    # 2. prometheus_alerts: endpoint, normalize, collect
    assert prometheus_alerts.endpoint("http://127.0.0.1:9090/", allow_loopback_http=True) == "http://127.0.0.1:9090/api/v1/alerts"
    for bad_url in ("http://127.0.0.1:9090\n", "https://user@host", "https://h\\p", "http://example.com"):
        with pytest.raises(ValueError):
            prometheus_alerts.endpoint(bad_url, allow_loopback_http=False)
    for bad_payload in (
        [],
        {"status": "error"},
        {"status": "success", "data": {}},
        {"status": "success", "data": {"alerts": [{"state": "ok"}]}},
        {"status": "success", "data": {"alerts": [{"state": "firing", "labels": None, "activeAt": obs}]}},
        {"status": "success", "data": {"alerts": [{"state": "firing", "labels": {1: "a"}, "activeAt": obs}]}},
        {"status": "success", "data": {"alerts": [{"state": "firing", "labels": {"service": "a"}, "activeAt": obs}]}},
        {"status": "success", "data": {"alerts": [{"state": "firing", "labels": {"alertname": "A"}, "activeAt": "2026-01-01T00:00:00"}]}},
        {"status": "success", "data": {"alerts": [
            {"state": "firing", "labels": {"alertname": "A"}, "activeAt": obs},
            {"state": "pending", "labels": {"alertname": "A"}, "activeAt": obs},
        ]}},
    ):
        with pytest.raises(ValueError):
            prometheus_alerts.normalize(bad_payload)
    norm = prometheus_alerts.normalize({"status": "success", "data": {"alerts": [
        {"state": "firing", "labels": {"alertname": "A"}, "activeAt": obs},
        {"state": "firing", "labels": {"alertname": "A"}, "activeAt": obs},
    ]}})
    assert len(norm) == 1

    class _FakeHttpxAsyncClient:
        def __init__(self, headers, chunks):
            self._h, self._c = headers, chunks
        async def __aenter__(self):
            return _FakeClient(self._h, self._c)
        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(prometheus_alerts.httpx, "AsyncClient", lambda **kw: _FakeHttpxAsyncClient({"content-encoding": "identity"}, [b'{"status":"success","data":{"alerts":[]}}']))
    res = asyncio.run(prometheus_alerts.collect("https://prom.example.com", token="tok123"))
    assert res["alerts"] == []
    with pytest.raises(ValueError):
        asyncio.run(prometheus_alerts.collect("http://127.0.0.1:9090", token="tok", allow_loopback_http=True))
    monkeypatch.setattr(prometheus_alerts.httpx, "AsyncClient", lambda **kw: _FakeHttpxAsyncClient({"content-encoding": "gzip"}, [b"{}"]))
    with pytest.raises(ValueError):
        asyncio.run(prometheus_alerts.collect("https://prom.example.com"))
    monkeypatch.setattr(prometheus_alerts.httpx, "AsyncClient", lambda **kw: _FakeHttpxAsyncClient({"content-encoding": "identity"}, [b"x" * (prometheus_alerts.MAX_BYTES + 1)]))
    with pytest.raises(ValueError):
        asyncio.run(prometheus_alerts.collect("https://prom.example.com"))

    # 3. benchmark_runner + telemetry_benchmark
    series_vals = [10.0, 10.0, 10.0, 10.0, 50.0, 50.0]
    labels_bool = [False, False, False, False, True, True]
    am = telemetry_benchmark.anomaly_metrics(series_vals, labels_bool, window=3, threshold=3.0)
    assert am["tp"] == 2
    for bad_am in (
        (series_vals, [False], 3, 3.0),
        (series_vals, [False, False, False, False, True, True], 3, 0.0),
        (series_vals, [False, False, False, False, True, True], 6, 3.0),
    ):
        with pytest.raises(ValueError):
            telemetry_benchmark.anomaly_metrics(bad_am[0], bad_am[1], window=bad_am[2], threshold=bad_am[3])
    s_map = {"api": [1.0, 1.1, 1.0, 1.1, 10.0, 10.0], "db": [1.0, 1.1, 1.0, 1.1, 12.0, 12.0]}
    ranked_dep = telemetry_benchmark.rank_dependency_services(s_map, [["api", "db"]], onset=4, window=3, horizon=2)
    assert ranked_dep["baseline"] == ["db", "api"]
    for bad_dep in (
        ({"api": [1.0, 1.1, 1.0, 1.1, 10.0], "db": [1.0, 1.1, 1.0, 1.1, 10.0, 10.0]}, [], 4, 2),
        (s_map, [["api", "missing"]], 4, 2),
        (s_map, [["api", "api"]], 4, 2),
        (s_map, "bad", 4, 2),
    ):
        with pytest.raises(ValueError):
            telemetry_benchmark.rank_dependency_services(bad_dep[0], bad_dep[1], onset=bad_dep[2], window=3, horizon=bad_dep[3])

    nab_csv = tmp_path / "nab.csv"
    nab_csv.write_bytes(b"timestamp,value\n2026-01-01 00:00:00,1\n2026-01-01 00:05:00,1\n2026-01-01 00:10:00,1\n2026-01-01 00:15:00,10\n")
    nab_lbl = tmp_path / "labels.json"
    nab_lbl.write_bytes(json.dumps({"s1": ["2026-01-01 00:15:00"]}).encode())
    with pytest.raises(ValueError):
        benchmark_runner.nab_point_metrics(b"timestamp,value\n", {"s1": []}, "missing")
    with pytest.raises(ValueError):
        benchmark_runner.nab_point_metrics(b"bad,col\n1,2\n", {"s1": []}, "s1")
    assert benchmark_runner.nab_point_metrics(nab_csv.read_bytes(), json.loads(nab_lbl.read_bytes()), "s1", window=3, threshold=3.0)["labeled_points"] == 1

    cases_p = tmp_path / "cases.json"
    cases_bytes = json.dumps([{"case_id": "c1", "onset": 60, "series": {"api": [1.0] * 60 + [10.0] * 30, "db": [1.0] * 60 + [20.0] * 30}, "dependencies": [["api", "db"]]}]).encode()
    cases_p.write_bytes(cases_bytes)
    cases_sha = hashlib.sha256(cases_bytes).hexdigest()
    cases_nograph_p = tmp_path / "cases_ng.json"
    cases_ng_bytes = json.dumps([{"case_id": "c1", "onset": 60, "series": {"api": [1.0] * 60 + [10.0] * 30, "db": [1.0] * 60 + [20.0] * 30}}]).encode()
    cases_nograph_p.write_bytes(cases_ng_bytes)
    cases_ng_sha = hashlib.sha256(cases_ng_bytes).hexdigest()
    out_r = tmp_path / "out_rank.json"
    monkeypatch.setattr(sys, "argv", ["benchmark_runner", "rank-graph", "--input", str(cases_p), "--input-sha256", cases_sha, "--output", str(out_r)])
    benchmark_runner.main()
    out_rt = tmp_path / "out_rt.json"
    monkeypatch.setattr(sys, "argv", ["benchmark_runner", "rank-temporal", "--input", str(cases_nograph_p), "--input-sha256", cases_ng_sha, "--persistence", "5", "--threshold", "3.5", "--relative-floor", "0.05", "--output", str(out_rt)])
    benchmark_runner.main()
    lbl_p = tmp_path / "rank_lbl.json"
    lbl_bytes = json.dumps({"c1": "db"}).encode()
    lbl_p.write_bytes(lbl_bytes)
    lbl_sha = hashlib.sha256(lbl_bytes).hexdigest()
    out_cmp = tmp_path / "out_cmp.json"
    monkeypatch.setattr(sys, "argv", ["benchmark_runner", "compare", "--input", str(out_r), "--input-sha256", hashlib.sha256(out_r.read_bytes()).hexdigest(), "--labels", str(lbl_p), "--labels-sha256", lbl_sha, "--output", str(out_cmp)])
    benchmark_runner.main()
    out_cmpt = tmp_path / "out_cmpt.json"
    monkeypatch.setattr(sys, "argv", ["benchmark_runner", "compare-temporal", "--input", str(out_rt), "--input-sha256", hashlib.sha256(out_rt.read_bytes()).hexdigest(), "--labels", str(lbl_p), "--labels-sha256", lbl_sha, "--output", str(out_cmpt)])
    benchmark_runner.main()
    with pytest.raises(ValueError):
        benchmark_runner.compare_rankings({"c1": "db"}, {"wrong": {}})
    with pytest.raises(ValueError):
        benchmark_runner.compare_temporal_rankings({"c1": "db"}, {"scope": "BAD"})

    # 4. qualification._check_trace_events & _check_reviews error paths
    eid = str(uuid4())
    psha = "a" * 64

    def _jsonl(scen, rows):
        return b"\n".join(
            json.dumps({
                "schema": qualification.TRACE_SCHEMA, "scenario": scen, "sequence": i,
                "effect_id": eid, "permit_sha256": psha, "event": ev, "observed": obs_v,
            }).encode()
            for i, (ev, obs_v) in enumerate(rows, 1)
        )

    def _sum(scen, res, disp=1, app=1, st=1, ora=1):
        return {"scenario": scen, "result": res, "dispatch_attempts": disp, "applied_effect_count": app, "status_queries": st, "oracle_queries": ora}

    with pytest.raises(ValueError):
        qualification._check_trace_events(
            _sum("oracle-outage", "UNKNOWN"),
            _jsonl("oracle-outage", [("DISPATCH", "SENT"), ("APPLIED", "COMMITTED"), ("STATUS", "FOUND"), ("ORACLE", "HEALTHY")]),
        )
    with pytest.raises(ValueError):
        qualification._check_trace_events(
            _sum("partial-apply", "NEEDS_REVIEW"),
            _jsonl("partial-apply", [("DISPATCH", "SENT"), ("APPLIED", "COMMITTED"), ("STATUS", "FOUND"), ("ORACLE", "HEALTHY")]),
        )
    with pytest.raises(ValueError):
        qualification._check_trace_events(
            _sum("oracle-outage", "UNKNOWN", st=1, ora=1),
            _jsonl("oracle-outage", [("DISPATCH", "SENT"), ("APPLIED", "COMMITTED"), ("STATUS", "UNAVAILABLE"), ("ORACLE", "HEALTHY")]),
        )
    with pytest.raises(ValueError):
        qualification._check_trace_events(
            _sum("partial-apply", "REJECTED", app=0, st=0, ora=0),
            _jsonl("partial-apply", [("DISPATCH", "SENT")]),
        )
    assert qualification._check_trace_events(
        _sum("partial-apply", "NEEDS_REVIEW"),
        _jsonl("partial-apply", [("DISPATCH", "SENT"), ("APPLIED", "COMMITTED"), ("STATUS", "CONFLICT"), ("ORACLE", "UNHEALTHY")]),
    ) == (eid, psha)

    manifest = {"schema_version": 1, "artifact": "m"}
    digest = qualification.canonical_digest(manifest)
    privs = {r: Ed25519PrivateKey.generate() for r in qualification.ROLES}
    pubs = {r: k.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo) for r, k in privs.items()}
    fps = {r: hashlib.sha256(k.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).hexdigest() for r, k in privs.items()}
    revs = []
    for r in qualification.ROLES:
        rv = {"role": r, "manifest_sha256": digest, "signer_key_sha256": fps[r], "review_action": qualification.ACTION, "signed_at_utc": "2026-12-01T00:00:00Z"}
        rv["signature"] = base64.urlsafe_b64encode(privs[r].sign(qualification.review_bytes(rv))).decode().rstrip("=")
        revs.append(rv)
    assert len(qualification._check_reviews(manifest, revs, pubs)) == 3
    bad_rev_len = [dict(revs[0], signature="bad"), revs[1], revs[2]]
    with pytest.raises(ValueError):
        qualification._check_reviews(manifest, bad_rev_len, pubs)
    bad_noncanon = [dict(revs[0], signature="A" * 85 + "B"), revs[1], revs[2]]
    with pytest.raises(ValueError):
        qualification._check_reviews(manifest, bad_noncanon, pubs)
    bad_date = [dict(revs[0], signed_at_utc="2026-12-01T00:00:00"), revs[1], revs[2]]
    with pytest.raises(ValueError):
        qualification._check_reviews(manifest, bad_date, pubs)

    # 5. ml_triage.partition validation branches
    def _mk_row(cid, fam, split, exp="PROPOSE", feat_override=None):
        f = {"target_available": True, "unresolved_effects_on_target": 0, "disputed_outcomes_on_target": 0, "probe_limit": 2, "source_freshness": "FRESH"}
        if feat_override:
            f.update(feat_override)
        return {"case_id": cid, "family": fam, "split": split, "features": f, "expected": exp}

    valid_rows = [
        _mk_row("1", "f1", "train", "PROPOSE"), _mk_row("2", "f2", "train", "ABSTAIN"),
        _mk_row("3", "f3", "validation", "PROPOSE"), _mk_row("4", "f4", "validation", "ABSTAIN"),
        _mk_row("5", "f5", "test", "PROPOSE"), _mk_row("6", "f6", "test", "ABSTAIN"),
    ]
    assert len(ml_triage.partition(valid_rows)) == 3
    for bad_rows in (
        [],
        [{"bad": 1}],
        [_mk_row("", "f1", "train")],
        [_mk_row("1", "f1", "badsplit")],
        [_mk_row("1", "f1", "train"), _mk_row("2", "f1", "test")],
        [_mk_row("1", "f1", "train", feat_override={"target_available": 1})],
        [_mk_row("1", "f1", "train", feat_override={"probe_limit": -1})],
        [_mk_row("1", "f1", "train", feat_override={"source_freshness": "BAD"})],
        [_mk_row("1", "f1", "train", exp="UNKNOWN")],
        valid_rows[:-1],
    ):
        with pytest.raises(ValueError):
            ml_triage.partition(bad_rows)

    # 6. rcaeval_blind.rank_case & telemetry/replay branches
    from backend.experiments import replay

    assert rcaeval_blind.extract_service_dependencies_from_traces(b"spanID,parentSpanID,serviceName\ns1\n") == []
    task = {
        "candidate_indicators": ["api_cpu", "db_cpu"],
        "candidate_services": ["api", "db"],
        "inject_time": 10,
        "standard_window": {"start": 1, "end": 18},
    }
    csv_lines = ["time,api_cpu,db_cpu", ",1,1"]
    for t in range(1, 19):
        csv_lines.append(f"{t},{'1.0' if t < 10 else '20.0'},{'1.0' if t < 10 else ('nan' if t == 12 else '50.0')}")
    csv_raw = "\n".join(csv_lines).encode()
    ranks, info = rcaeval_blind.rank_case(
        task, csv_raw,
        {"strategy": "dependency_sustained_shift", "window_mode": "standard", "window": 9, "horizon": 8, "persistence": 3, "threshold": 3.0},
        traces_raw=b"traceID,spanID,parentSpanID,serviceName\nt,s1,,api\nt,s2,s1,db\n",
    )
    assert ranks and info["candidate_indicators"] == 2
    with pytest.raises(ValueError):
        rcaeval_blind.rank_case(task, csv_raw, {"strategy": "bad", "window_mode": "standard", "window": 6, "horizon": 5})
    with pytest.raises(ValueError):
        rcaeval_blind.rank_case({**task, "standard_window": {"start": 20, "end": 30}}, csv_raw, {"window_mode": "standard"})
    with pytest.raises(ValueError):
        rcaeval_blind.rank_case(task, b"time,api_cpu,db_cpu\n1.5,1,1\n", {"strategy": "temporal", "window_mode": "standard", "window": 6, "horizon": 5})
    with pytest.raises(ValueError):
        rcaeval_blind.rank_case(task, b"time,api_cpu,db_cpu\n10,1,1\n10,1,1\n", {"strategy": "temporal", "window_mode": "standard", "window": 6, "horizon": 5})

    fx_ok = replay.Fixture("already-healthy-v1", True, False)
    twin_ok = replay.Twin(fx_ok, seed=1)
    with pytest.raises(ValueError):
        twin_ok.advance(-1)
    with pytest.raises(ValueError):
        twin_ok.probe("invalid")
    twin_ok.probe("health")
    with pytest.raises(replay.FutureEvidenceDenied):
        twin_ok.probe("version")
    twin_ok.advance(2)
    assert twin_ok.apply_simulated_recovery(999) == "VERSION_REJECTED"
    for _ in range(twin_ok.budget - 1):
        twin_ok.probe("version")
    with pytest.raises(replay.ProbeBudgetExceeded):
        twin_ok.probe("version")
    assert replay.run_arm(fx_ok, 1, "RUNBOOK").virtual_time == 2
    with pytest.raises(ValueError):
        replay.run_arm(fx_ok, 1, "BAD_ARM")

    # 7. operational_review & telemetry_benchmark sustained/dependency guard branches
    from backend import operational_review

    base_cfg = {
        "source_id": "prom-1",
        "base_url": "https://prom.example.com",
        "services": {"api": {"latency": {"query": "up", "threshold": 1.0, "direction": "above"}}},
    }
    assert operational_review.validate_config(base_cfg)["source_id"] == "prom-1"
    for bad_cfg in (
        {"source_id": "prom-1"},
        {**base_cfg, "services": {"\n": base_cfg["services"]["api"]}},
        {**base_cfg, "services": {"api": {"bad_sig": {"query": "up", "threshold": 1.0, "direction": "above"}}}},
        {**base_cfg, "services": {"api": {"latency": {"query": "up", "threshold": 1.0}}}},
        {**base_cfg, "services": {"api": {"latency": {"query": "   ", "threshold": 1.0, "direction": "above"}}}},
        {**base_cfg, "loki": {"base_url": "https://loki.example.com", "tenant_id": "t1"}},
        {**base_cfg, "slos": {"missing": {"objective": 0.99, "queries": {}}}},
        {**base_cfg, "slos": {"api": {"bad": 1}}},
        {**base_cfg, "slos": {"api": {"objective": 1.5, "queries": {}}}},
    ):
        with pytest.raises(ValueError):
            operational_review.validate_config(bad_cfg)

    for bad_pv in (
        {"status": "success", "data": []},
        {"status": "success", "data": {"resultType": "vector", "result": [1]}},
        {"status": "success", "data": {"resultType": "matrix"}},
    ):
        with pytest.raises(ValueError):
            operational_review.parse_value(bad_pv, 1000.0)
    assert asyncio.run(operational_review.query_signal(
        _FakeClient({"content-encoding": "gzip"}, [b"{}"]),
        "https://prom.example.com/api/v1/query",
        {"query": "up", "threshold": 1.0, "direction": "above"},
        1000.0,
    ))["state"] == "UNAVAILABLE"
    assert asyncio.run(operational_review.query_signal(
        _FakeClient({"content-encoding": "identity"}, [b"x" * (operational_review.MAX_QUERY_BYTES + 1)]),
        "https://prom.example.com/api/v1/query",
        {"query": "up", "threshold": 1.0, "direction": "above"},
        1000.0,
    ))["state"] == "UNAVAILABLE"
    loki_cfg = {
        "source_id": "prom-1",
        "base_url": "http://127.0.0.1:9090",
        "loki": {"base_url": "http://127.0.0.1:3100", "tenant_id": "t1"},
        "services": {"api": {"loki_errors": {"query": "{app='api'}", "threshold": 1.0, "direction": "above"}}},
    }
    with pytest.raises(ValueError):
        asyncio.run(operational_review.collect_evidence(loki_cfg, token="tok", allow_loopback_http=True))
    with pytest.raises(ValueError):
        asyncio.run(operational_review.collect_evidence(loki_cfg, loki_token="tok", allow_loopback_http=True))

    with pytest.raises(ValueError):
        telemetry_benchmark.sustained_shift_scores({"a": [1.0] * 10, "b": [1.0] * 11}, onset=5, window=4, horizon=4)
    with pytest.raises(ValueError):
        telemetry_benchmark.sustained_shift_scores({"\n": [1.0] * 10}, onset=5, window=4, horizon=4)
    assert telemetry_benchmark.dependency_sustained_shift_scores(
        {"a": [1.0] * 10, "b": [1.0] * 10}, [], onset=5, window=4, horizon=4,
    ) == {}
    with pytest.raises(ValueError):
        telemetry_benchmark.dependency_sustained_shift_scores(
            {"a": [1.0] * 10, "b": [1.0] * 10}, "bad", onset=5, window=4, horizon=4,
        )
    with pytest.raises(ValueError):
        telemetry_benchmark.dependency_sustained_shift_scores(
            {"a": [1.0] * 10, "b": [1.0] * 10}, [["a", "missing"]], onset=5, window=4, horizon=4,
        )
    with pytest.raises(ValueError):
        telemetry_benchmark.dependency_sustained_shift_scores(
            {"a": [1.0] * 10, "b": [1.0] * 10}, [["a", "a"]], onset=5, window=4, horizon=4,
        )
    assert telemetry_benchmark.dependency_sustained_shift_scores(
        {"a": [1.0] * 5 + [10.0] * 5, "b": [1.0] * 5 + [12.0] * 5},
        [["a", "b"]], onset=5, window=4, horizon=4, min_score=1e6,
    ) == {}



