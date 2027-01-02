"""Observe actual local SQLite terminal operations through existing governed source."""

import json
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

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
from backend.workbench import read_investigation


def observe_sqlite_operation(tmp_path, scenario):
    """Trusted local operation completed before the independent read-only GET."""
    path = tmp_path / "controlled.sqlite"
    writer = sqlite3.connect(path)
    reader = sqlite3.connect(path, timeout=0)
    try:
        writer.execute("PRAGMA page_size=512")
        writer.execute("VACUUM")
        writer.execute("CREATE TABLE ledger (x BLOB UNIQUE)")
        writer.commit()
        result = {"trial_id": "event-1", "operation": "ledger-append",
                  "database_engine": "sqlite", "outcome": "RETURNED",
                  "sqlite_errorcode": None, "exception_type": None}
        try:
            if scenario == "full":
                pages = reader.execute("PRAGMA page_count").fetchone()[0]
                reader.execute(f"PRAGMA max_page_count={pages}")
                reader.execute("INSERT INTO ledger VALUES (zeroblob(4096))")
            elif scenario in {"correct", "constraint"}:
                reader.execute("INSERT INTO ledger VALUES (?)", (b"x",))
                if scenario == "constraint":
                    reader.execute("INSERT INTO ledger VALUES (?)", (b"x",))
            else:
                writer.execute("BEGIN IMMEDIATE")
                writer.execute("INSERT INTO ledger VALUES (?)", (b"holder",))
                reader.execute("INSERT INTO ledger VALUES (?)", (b"contender",))
            reader.commit()
        except sqlite3.Error as exc:
            result.update(outcome="EXCEPTION", sqlite_errorcode=exc.sqlite_errorcode,
                          exception_type=type(exc).__name__)
            reader.rollback()
        return result
    finally:
        reader.close()
        writer.close()


@pytest.mark.parametrize("case", ["busy", "full", "correct", "wrong_operation", "wrong_engine", "bad_code", "stale", "missing", "legacy", "constraint", "wrong_exception_class"])
async def test_registered_terminal_profile_reports_actual_local_result(tmp_path, monkeypatch, sessions_fixture, case):
    actual = observe_sqlite_operation(tmp_path, case)
    actual_code = actual["sqlite_errorcode"]
    if case == "full":
        assert actual_code == sqlite3.SQLITE_FULL
    elif case == "correct":
        assert actual_code is None
    elif case == "constraint":
        assert actual_code == sqlite3.SQLITE_CONSTRAINT_UNIQUE
        assert actual["exception_type"] == "IntegrityError"
    else:
        assert actual_code == sqlite3.SQLITE_BUSY
    if case == "wrong_operation":
        actual["operation"] = "unregistered-operation"
    elif case == "wrong_engine":
        actual["database_engine"] = "postgres"
    elif case == "bad_code":
        actual["sqlite_errorcode"] = str(actual_code)
    elif case == "wrong_exception_class":
        actual["exception_type"] = "IntegrityError"
    captured = (datetime.now(UTC) - timedelta(seconds=600 if case == "stale" else 1)).isoformat()
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            if self.path == "/health":
                data = {"status": "healthy"}
            elif self.path == "/runtime":
                # Measurement occurred before GET. This handler does not touch
                # the SQLite database or accept commands of any kind.
                data = {"service": "api", "observed_at": captured}
                if case != "missing":
                    data["sqlite_terminal_observation"] = actual
            else:
                self.send_error(404)
                return
            raw = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    path = tmp_path / "registry.json"
    config = {
        "tenant_id": "sqlite-team", "target_id": "sqlite-service",
        "health_endpoints": {"api": url + "/health"},
        "runtime_diagnostics": {
            "service": "api", "endpoint": url + "/runtime", "database_engine": "sqlite",
            "sqlite_operation_profile": {"profile": "sqlite_terminal_v1", "operation": "ledger-append"},
        },
    }
    if case == "legacy":
        config["runtime_diagnostics"].pop("sqlite_operation_profile")
    path.write_text(json.dumps({"targets": [config]}), encoding="utf-8")
    monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(path))
    clear_operational_target_cache()
    try:
        cfg = get_operational_target("sqlite-team", "sqlite-service")
        assert cfg is not None
        async with sessions_fixture() as session:
            incident = await admit_incident(session, "sqlite-team", case, IncidentCreate(target_id="sqlite-service"))
        assert await inspect_operational_incident(sessions_fixture, "sqlite-team", incident.id) == "ABSTAINED"
        if case == "legacy":
            assert requests == ["/health"]
            async with sessions_fixture() as session:
                assessment = await session.scalar(select(DecisionAssessment).where(
                    DecisionAssessment.incident_id == incident.id,
                ))
                assert assessment.reason == "TARGET_ALREADY_HEALTHY"
            return
        assert requests == ["/health", "/runtime"]
        async with sessions_fixture() as session:
            calls = list((await session.scalars(select(ProbeCall).where(
                ProbeCall.incident_id == incident.id,
            ).order_by(ProbeCall.step_no))).all())
            assert [c.catalog_id for c in calls] == ["ops.health", "ops.runtime"]
            row = await session.get(Evidence, calls[-1].evidence_id)
            assert len(row.redacted_excerpt.encode()) <= 512
            rows, corrupted = _evidence_rows_to_records(
                [row], expected_revision=cfg.revision, expected_target_id=cfg.target_id,
                expected_target_config=cfg,
            )
            assert not corrupted and len(rows) == 1
            rec = rows[0]
            if case in {"busy", "full", "stale", "correct", "constraint", "wrong_exception_class"}:
                assert rec.payload["sqlite_terminal_observation_available"]
                assert rec.payload["sqlite_terminal_operation"] == "ledger-append"
                assert rec.payload["sqlite_terminal_trial_id"] == actual["trial_id"]
                assert rec.freshness() == ("STALE" if case == "stale" else "FRESH")
                assert rec.payload["sqlite_terminal_code"] == actual_code
                assert rec.payload["sqlite_terminal_exception_type"] == actual["exception_type"]
                if case in {"busy", "full", "stale"}:
                    execution = rec.payload["execution_observations"][0]
                    assert execution["sqlite_errorcode"] == actual_code and execution["database_engine"] == "sqlite"
                else:
                    assert "execution_observations" not in rec.payload
                    assert "functional_observations" not in rec.payload
                    assert rec.payload["sqlite_terminal_outcome"] == ("RETURNED" if case == "correct" else "EXCEPTION")
            else:
                assert rec.availability == "UNAVAILABLE"
            assessment = await session.scalar(select(DecisionAssessment).where(
                DecisionAssessment.incident_id == incident.id,
            ))
            step = await session.scalar(select(HypothesisStep).where(HypothesisStep.incident_id == incident.id))
            scopes = {"observed_local_database_concurrency_failure", "observed_local_database_capacity_failure"}
            scoped = [h for h in step.competing_hypotheses if h.get("scope") in scopes]
            if case in {"busy", "full"}:
                assert len(scoped) == 1 and scoped[0]["status"] == "SUPPORTED"
                expected_cause = "database_contention" if case == "busy" else "resource_pressure"
                assert scoped[0]["cause"] == expected_cause
                assert scoped[0]["incident_cause_certificate"] is False
                assert not step.cause_scores
            else:
                assert not scoped
            assert assessment.reason not in ("READ_ONLY_RECOMMENDATION", "TARGET_ALREADY_HEALTHY")
            view = await read_investigation(session, "sqlite-team", incident.id, 3)
            assert not view["recommendations"]
            shown = [h for h in view["steps"][-1]["competing_hypotheses"] if h.get("scope") in scopes]
            if case in {"busy", "full"}:
                assert len(shown) == 1 and shown[0]["status"] == "SUPPORTED" and shown[0]["role"] == "SYMPTOM"
                assert shown[0]["supporting_evidence_ids"] == [str(row.id)]
            else:
                assert not shown
            assert await session.scalar(select(IncidentPlan.id).where(IncidentPlan.incident_id == incident.id)) is None
    finally:
        clear_operational_target_cache()
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=3)


@pytest.mark.parametrize("operator, operands, expected", [
    ("minimum", [3, -9, 1], -9),
    ("maximum", [-3, -9, -1], -1),
    ("distinct_count", [4, 4, -4, 4], 2),
    ("quotient_trunc", [-7, 3], -2),
    ("remainder_trunc", [-7, 3], -1),
    ("quotient_trunc", [7, 0], None),
    ("minimum", [True, 1], None),
    ("product", [2**30, 2**30], None),
])
def test_governed_registry_reuses_shared_exact_integer_contract(operator, operands, expected):
    from backend.probes.operational_targets import parse_runtime_functional_contract

    pin = parse_runtime_functional_contract({
        "operation": "fixed-op", "operator": operator, "operands": operands,
    })
    assert (pin.expected if pin is not None else None) == expected


@pytest.mark.parametrize("engine, profile, mixed", [
    ("postgres", {"profile": "sqlite_terminal_v1", "operation": "append"}, False),
    ("sqlite", {"profile": "sqlite_terminal_v1", "operation": "../append"}, False),
    ("sqlite", {"profile": "sqlite_terminal_v1", "operation": "append", "statement": "SELECT 1"}, False),
    ("sqlite", {"profile": "sqlite_terminal_v1", "operation": "append"}, True),
])
def test_terminal_registry_does_not_allow_new_operation_authority(engine, profile, mixed):
    from backend.probes.operational_targets import _parse_entry

    runtime = {
        "service": "api", "endpoint": "http://127.0.0.1:1/runtime",
        "database_engine": engine, "sqlite_operation_profile": profile,
    }
    if mixed:
        runtime["functional_contract"] = {"operation": "append", "operator": "sum", "operands": [1]}
    entry = {
        "tenant_id": "t", "target_id": "target",
        "health_endpoints": {"api": "http://127.0.0.1:1/health"}, "runtime_diagnostics": runtime,
    }
    with pytest.raises(ValueError):
        _parse_entry(entry, "development")
