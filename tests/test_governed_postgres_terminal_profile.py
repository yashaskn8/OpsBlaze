"""Native owned PostgreSQL transaction outcomes through the existing read-only source."""
import asyncio
import json
import os
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import asyncpg
import pytest
from sqlalchemy import select

from backend.investigator.runtime_causal import (
    _evidence_rows_to_records,
    inspect_operational_incident,
)
from backend.models import (
    DecisionAssessment,
    Evidence,
    HypothesisStep,
    IncidentPlan,
    ProbeCall,
)
from backend.probes.operational_targets import (
    clear_operational_target_cache,
    get_operational_target,
)
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.settings import get_settings
from backend.workbench import read_investigation

pytestmark = [pytest.mark.integration, pytest.mark.pg_e2e]


def native_dsn(url):
    dsn = url.replace("postgresql+asyncpg://", "postgresql://", 1)
    parsed = urlsplit(dsn)
    assert parsed.hostname == "127.0.0.1" and parsed.path.startswith("/case_")
    return dsn


async def owned_postgres_operation(case):
    """Complete native ordinary transactions in a disposable loopback database."""
    dsn = native_dsn(get_settings().database_url)
    one, two = await asyncpg.connect(dsn), await asyncpg.connect(dsn)
    async def terminal_event(error=None):
        return {
            "trial_id": "pg-event-1", "operation": "ledger-update", "database_engine": "postgres",
            "outcome": "EXCEPTION" if error is not None else "RETURNED",
            "sqlstate": error.sqlstate if error is not None else None,
            "exception_type": type(error).__name__ if error is not None else None,
        }

    try:
        await one.execute("CREATE TABLE owned_pg_terminal (id integer PRIMARY KEY, value integer)")
        await one.execute("INSERT INTO owned_pg_terminal VALUES (1,0),(2,0)")
        if case == "integrity":
            try:
                await two.execute("INSERT INTO owned_pg_terminal VALUES (1,5)")
            except asyncpg.PostgresError as exc:
                return await terminal_event(exc)
        elif case == "timeout":
            async with two.transaction():
                await two.execute("SET LOCAL statement_timeout='5ms'")
                try:
                    await two.execute("SELECT pg_sleep(0.05)")
                except asyncpg.PostgresError as exc:
                    return await terminal_event(exc)
        elif case == "permission":
            locked_role = await asyncpg.connect(native_dsn(os.environ["OPSBLAZE_MONITORING_DATABASE_URL"]))
            try:
                try:
                    await locked_role.fetch("SELECT * FROM owned_pg_terminal")
                except asyncpg.PostgresError as exc:
                    return await terminal_event(exc)
            finally:
                await locked_role.close()
        elif case == "serialization":
            a, b = one.transaction(isolation="serializable"), two.transaction(isolation="serializable")
            await a.start()
            await b.start()
            try:
                await one.fetchval("SELECT value FROM owned_pg_terminal WHERE id=1")
                await two.fetchval("SELECT value FROM owned_pg_terminal WHERE id=1")
                await one.execute("UPDATE owned_pg_terminal SET value=1 WHERE id=1")
                await a.commit()
                try:
                    await two.execute("UPDATE owned_pg_terminal SET value=2 WHERE id=1")
                except asyncpg.PostgresError as exc:
                    return await terminal_event(exc)
            finally:
                await b.rollback()
        elif case == "deadlock":
            a, b = one.transaction(), two.transaction()
            await a.start()
            await b.start()
            await one.execute("UPDATE owned_pg_terminal SET value=1 WHERE id=1")
            await two.execute("UPDATE owned_pg_terminal SET value=2 WHERE id=2")

            async def cross(conn, tx, row):
                try:
                    await conn.execute("UPDATE owned_pg_terminal SET value=3 WHERE id=$1", row)
                    return None
                except asyncpg.PostgresError as exc:
                    return exc
                finally:
                    await tx.rollback()

            results = await asyncio.wait_for(asyncio.gather(cross(one, a, 2), cross(two, b, 1)), timeout=10)
            errors = [e for e in results if e is not None]
            assert len(errors) == 1 and errors[0].sqlstate == "40P01"
            return await terminal_event(errors[0])
        elif case == "correct":
            await two.execute("UPDATE owned_pg_terminal SET value=1 WHERE id=1")
            return await terminal_event()
        else:
            holder, contender = one.transaction(), two.transaction()
            await holder.start()
            await one.execute("UPDATE owned_pg_terminal SET value=1 WHERE id=1")
            await contender.start()
            try:
                await two.execute("SET LOCAL lock_timeout='10ms'")
                try:
                    await two.execute("UPDATE owned_pg_terminal SET value=2 WHERE id=1")
                except asyncpg.PostgresError as exc:
                    event = await terminal_event(exc)
                else:
                    raise AssertionError("disposable lock timeout did not occur")
            finally:
                await contender.rollback()
                await holder.rollback()
            if case == "recovered":
                assert event["sqlstate"] == "55P03"
                await two.execute("UPDATE owned_pg_terminal SET value=2 WHERE id=1")
                result = await terminal_event()
                result["trial_id"] = "pg-event-2"
                return result
            return event
        raise AssertionError(f"expected controlled PostgreSQL terminal failure for {case}")
    finally:
        await asyncio.gather(one.close(), two.close())


@pytest.mark.parametrize("case", [
    "lock", "deadlock", "serialization", "integrity", "timeout", "permission",
    "correct", "recovered", "wrong_operation", "wrong_state_class", "wrong_engine",
    "wrong_service", "bad_state", "missing_clock", "stale", "legacy",
])
async def test_registered_postgres_terminal_profile_observes_native_result(tmp_path, monkeypatch, native_sessions_fixture, case):
    if os.getenv("OPSBLAZE_TEST_ISOLATED_PG") != "1":
        pytest.skip("requires disposable loopback migrated PostgreSQL cluster")
    event = await owned_postgres_operation(case)
    expected = {
        "lock": ("55P03","LockNotAvailableError"), "deadlock": ("40P01","DeadlockDetectedError"),
        "serialization": ("40001","SerializationError"), "integrity": ("23505","UniqueViolationError"),
        "timeout": ("57014","QueryCanceledError"), "permission": ("42501","InsufficientPrivilegeError"),
        "correct": (None,None), "recovered": (None,None),
    }
    assert (event["sqlstate"], event["exception_type"]) == expected.get(case, expected["lock"])
    if case == "wrong_operation":
        event["operation"] = "another-operation"
    if case == "wrong_state_class":
        event["exception_type"] = "UniqueViolationError"
    if case == "wrong_engine":
        event["database_engine"] = "sqlite"
    if case == "bad_state":
        event["sqlstate"] = "55p03"
    captured = (datetime.now(UTC) - timedelta(seconds=600 if case == "stale" else 1)).isoformat()
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            if self.path == "/health":
                data = {"status": "healthy"}
            elif self.path == "/runtime":
                # Observations are already completed by the independent local
                # workload. GET exposes only its terminal result; no SQL is run.
                data = {"service": "other" if case == "wrong_service" else "api",
                        "observed_at": captured, "postgres_terminal_observation": event}
                if case == "missing_clock":
                    data.pop("observed_at")
            else:
                self.send_error(404)
                return
            raw = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    config = {
        "tenant_id":"pg-profile", "target_id":"local-service",
        "health_endpoints":{"api":url+"/health"}, "services":["other"],
        "runtime_diagnostics":{"service":"api", "endpoint":url+"/runtime", "database_engine":"postgres"},
    }
    if case != "legacy":
        config["runtime_diagnostics"]["postgres_operation_profile"] = {
            "profile":"postgres_terminal_v1", "operation":"ledger-update",
        }
    path = tmp_path / "registry.json"
    path.write_text(json.dumps({"targets":[config]}), encoding="utf-8")
    monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE",str(path))
    clear_operational_target_cache()
    try:
        cfg = get_operational_target("pg-profile","local-service")
        assert cfg is not None
        async with native_sessions_fixture() as session:
            incident = await admit_incident(session,"pg-profile",case,IncidentCreate(target_id="local-service"))
        assert await inspect_operational_incident(native_sessions_fixture,"pg-profile",incident.id) == "ABSTAINED"
        if case == "legacy":
            assert seen == ["/health"]
            async with native_sessions_fixture() as session:
                assessment = await session.scalar(select(DecisionAssessment).where(DecisionAssessment.incident_id==incident.id))
                assert assessment.reason == "TARGET_ALREADY_HEALTHY"
            return
        assert seen == ["/health","/runtime"]
        async with native_sessions_fixture() as session:
            calls = list((await session.scalars(select(ProbeCall).where(
                ProbeCall.incident_id==incident.id,
            ).order_by(ProbeCall.step_no))).all())
            assert [c.catalog_id for c in calls] == ["ops.health","ops.runtime"]
            row = await session.get(Evidence,calls[-1].evidence_id)
            assert len(row.redacted_excerpt.encode()) <= 512
            rows, bad = _evidence_rows_to_records(
                [row], expected_revision=cfg.revision, expected_target_id=cfg.target_id, expected_target_config=cfg,
            )
            assert not bad and len(rows)==1
            rec=rows[0]
            assert rec.target_version == cfg.revision and rec.target_service=="api"
            positives={"lock","deadlock","serialization"}
            if case in {"wrong_operation", "wrong_engine", "wrong_service", "bad_state", "missing_clock"}:
                assert rec.availability == "UNAVAILABLE"
            else:
                assert rec.payload["postgres_terminal_observation_available"] is True
                assert rec.payload["postgres_terminal_trial_id"]==event["trial_id"]
                assert rec.payload["postgres_terminal_sqlstate"]==event["sqlstate"]
                assert rec.payload["postgres_terminal_exception_type"]==event["exception_type"]
                assert rec.freshness()==("STALE" if case=="stale" else "FRESH")
                if case in positives | {"stale"}:
                    typed=rec.payload["execution_observations"][0]
                    assert typed["sqlstate"]==event["sqlstate"] and typed["database_engine"]=="postgres"
                else:
                    assert "execution_observations" not in rec.payload
                    assert "functional_observations" not in rec.payload
            assessment = await session.scalar(select(DecisionAssessment).where(
                DecisionAssessment.incident_id==incident.id,
            ))
            step = await session.scalar(select(HypothesisStep).where(HypothesisStep.incident_id==incident.id))
            scoped=[h for h in step.competing_hypotheses
                    if h.get("scope")=="observed_local_postgresql_concurrency_failure"]
            if case in positives:
                assert len(scoped)==1 and scoped[0]["cause"]=="database_contention"
                assert scoped[0]["status"]=="SUPPORTED" and scoped[0]["incident_cause_certificate"] is False
                assert not step.cause_scores
            else:
                assert not scoped
            assert assessment.reason not in ("READ_ONLY_RECOMMENDATION","TARGET_ALREADY_HEALTHY")
            async with native_sessions_fixture() as view_session:
                view=await read_investigation(view_session,"pg-profile",incident.id,3)
            assert not view["recommendations"]
            shown=[h for h in view["steps"][-1]["competing_hypotheses"]
                    if h.get("scope")=="observed_local_postgresql_concurrency_failure"]
            if case in positives:
                assert len(shown)==1 and shown[0]["status"]=="SUPPORTED" and shown[0]["role"]=="SYMPTOM"
                assert shown[0]["supporting_evidence_ids"]==[str(row.id)]
            else:
                assert not shown
            assert await session.scalar(select(IncidentPlan.id).where(IncidentPlan.incident_id==incident.id)) is None
    finally:
        clear_operational_target_cache()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


@pytest.mark.parametrize("engine, profile, other", [
    ("sqlite", {"profile":"postgres_terminal_v1", "operation":"append"}, None),
    ("postgres", {"profile":"postgres_terminal_v1", "operation":"../append"}, None),
    ("postgres", {"profile":"postgres_terminal_v1", "operation":"append", "sql":"UPDATE ledger"}, None),
    ("postgres", {"profile":"postgres_terminal_v1", "operation":"append"}, "functional_contract"),
])
def test_postgres_profile_rejects_unbound_or_mixed_registry_authority(engine, profile, other):
    from backend.probes.operational_targets import _parse_entry

    runtime = {"service":"api", "endpoint":"http://127.0.0.1:1/runtime",
               "database_engine":engine, "postgres_operation_profile":profile}
    if other:
        runtime[other] = {"operation":"append", "operator":"sum", "operands":[1]}
    with pytest.raises(ValueError):
        _parse_entry({"tenant_id":"t", "target_id":"s",
                      "health_endpoints":{"api":"http://127.0.0.1:1/health"},
                      "runtime_diagnostics":runtime}, "development")
