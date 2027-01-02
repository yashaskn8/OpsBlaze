"""Real governed read-only HTTP observation of a fixed local SQLite computation."""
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


@pytest.mark.parametrize("case", ["mismatch", "correct", "wrong_input", "stale", "caller_expected", "quotient_mismatch", "quotient_correct", "dot_mismatch", "dot_correct"])
@pytest.mark.parametrize("process_field", ["present", "absent"])
async def test_registered_fixed_contract_observes_real_result(sessions_fixture, monkeypatch, tmp_path, case, process_field):
    requests = []
    quotient = case.startswith("quotient_")
    dot = case.startswith("dot_")
    mismatch = case in {"mismatch", "quotient_mismatch", "dot_mismatch"}
    expected = -2 if quotient else 26 if dot else 37
    if quotient:
        operator, operands = "quotient_trunc", [-7, 3]
    elif dot:
        operator, operands = "dot_product", [2, 3, 4, 5]
    else:
        operator, operands = "sum", [12, 25]

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            if self.path == "/health":
                data = {"status": "healthy"}
            elif self.path == "/runtime":
                # A real local read-only SQLite arithmetic query. The defect
                # omits a row. The probe observes results, never sends commands.
                with sqlite3.connect(":memory:") as db:
                    if quotient:
                        # Incorrect floor-style adjustment of a signed integer
                        # division vs SQLite's declared truncation toward zero.
                        actual = db.execute("SELECT (-7-2)/3" if mismatch else "SELECT -7/3").fetchone()[0]
                    elif dot:
                        actual = db.execute(
                            "SELECT SUM(q*p) FROM (SELECT 2 AS q, 3 AS p UNION ALL SELECT 4, 5) "
                            + ("WHERE q <> 4" if mismatch else "")
                        ).fetchone()[0]
                    else:
                        actual = db.execute(
                            "SELECT SUM(x) FROM (SELECT 12 AS x UNION ALL SELECT 25) "
                            + ("WHERE x <> 25" if mismatch else "")
                        ).fetchone()[0]
                trial = {"trial_id": "settlement-1", "operation": "settlement-total",
                         "operator": operator, "operands": operands, "actual": actual}
                if case == "wrong_input":
                    trial["operands"] = [12, 24]
                if case == "caller_expected":
                    trial["expected"] = actual + 1
                data = {"service": "local-api", "process_running": True,
                        "observed_at": (datetime.now(UTC) - timedelta(seconds=600)).isoformat()
                        if case == "stale" else datetime.now(UTC).isoformat(),
                        "functional_observation": trial}
                if process_field == "absent":
                    data.pop("process_running")
                # Collection timestamp predates response construction; allow
                # a source observation already completed before the request.
                if case != "stale":
                    data["observed_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
            else:
                self.send_error(404)
                return
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"targets": [{
        "tenant_id": "contract-team", "target_id": "local-check",
        "health_endpoints": {"local-api": url + "/health"},
        "runtime_diagnostics": {"service": "local-api", "endpoint": url + "/runtime",
            "functional_contract": {"operation": "settlement-total", "operator": operator, "operands": operands}},
    }]}), encoding="utf-8")
    monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(registry))
    clear_operational_target_cache()
    try:
        cfg = get_operational_target("contract-team", "local-check")
        assert cfg.runtime_diagnostics.functional_contract.expected == expected
        async with sessions_fixture() as session:
            incident = await admit_incident(
                session, "contract-team", case, IncidentCreate(target_id="local-check"),
            )
        assert await inspect_operational_incident(sessions_fixture, "contract-team", incident.id) == "ABSTAINED"
        assert requests == ["/health", "/runtime"]
        async with sessions_fixture() as session:
            calls = (await session.scalars(select(ProbeCall).where(
                ProbeCall.incident_id == incident.id,
            ).order_by(ProbeCall.step_no))).all()
            assert [c.catalog_id for c in calls] == ["ops.health", "ops.runtime"]
            row = await session.get(Evidence, calls[1].evidence_id)
            assert len(row.redacted_excerpt.encode()) <= 512
            normalized, corrupted = _evidence_rows_to_records(
                [row], expected_revision=cfg.revision, expected_target_id=cfg.target_id,
                expected_target_config=cfg,
            )
            assert not corrupted and len(normalized) == 1
            p = normalized[0].payload
            if mismatch or case in {"correct", "quotient_correct", "dot_correct"}:
                assert p["functional_observations"][0]["expected"] == expected
                assert p["contract_failures"] == int(mismatch)
                incorrect = -3 if quotient else 6 if dot else 12
                assert p["functional_observations"][0]["actual"] == (incorrect if mismatch else expected)
            else:
                if case == "stale":
                    assert normalized[0].freshness() == "STALE"
                else:
                    assert not p.get("functional_observation_available")
                    assert "functional_observations" not in p
                assessment = await session.scalar(select(DecisionAssessment).where(
                    DecisionAssessment.incident_id == incident.id))
                assert assessment.reason != "TARGET_ALREADY_HEALTHY"
            step = await session.scalar(select(HypothesisStep).where(HypothesisStep.incident_id == incident.id))
            scoped = [h for h in step.competing_hypotheses
                      if h.get("scope") == "observed_operation_given_realized_inputs"]
            if mismatch:
                assert len(scoped) == 1 and scoped[0]["cause"] == "application_failure"
                assert scoped[0]["incident_cause_certificate"] is False
                assert scoped[0]["status"] == "SUPPORTED"
                assert not step.cause_scores
                assert not any(h.get("recommendation") for h in step.competing_hypotheses)
            else:
                assert not scoped
            assert await session.scalar(select(IncidentPlan.id).where(
                IncidentPlan.incident_id == incident.id,
            )) is None
    finally:
        clear_operational_target_cache()
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=3)
