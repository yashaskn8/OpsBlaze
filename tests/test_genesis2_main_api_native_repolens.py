"""Native local HTTP collector, dedicated ingest role and independent review.

The loopback fixture has known controlled degradation/recovery observations.
No external RepoLens deployment, external effect, or field accuracy claim.
"""
from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.alert_triage import aggregate, metric_context, reference_decision
from backend.api import app
from backend.database import get_session
from backend.models import EffectReceipt, MonitoringSource, OutcomeRevision, UIEvent
from backend.monitoring_binding import config_pin
from backend.monitoring_database import monitoring_engine, verify_ingest_role
from backend.monitoring_projection import REPOLENS_HTTP_SUCCESS_RULE, snapshot_digest
from backend.monitoring_store import REPOLENS_MONITORING_WITNESS, latest_summary, save_cycle
from backend.operational_review import collect_evidence, validate_config
from backend.settings import Settings, get_settings

pytestmark = [pytest.mark.integration, pytest.mark.pg_e2e, pytest.mark.asyncio]


async def test_native_repolens_witness_and_lesson_activation_via_authenticated_http(native_sessions_fixture, monkeypatch):
    sessions = native_sessions_fixture
    assert sessions.kw["bind"].dialect.name == "postgresql"
    tenant = "repolens-api-" + uuid4().hex[:8]
    other = "other-" + uuid4().hex[:8]
    source = "repolens-local-" + uuid4().hex[:8]
    token, reviewer = "local-loopback-operator", "local-loopback-reviewer"
    settings = Settings(environment="development",local_token=token,review_token=reviewer)
    async def use_store():
        async with sessions() as session:
            yield session
    monkeypatch.setitem(app.dependency_overrides,get_session,use_store)
    monkeypatch.setitem(app.dependency_overrides,get_settings,lambda: settings)
    headers = {"X-Tenant-Id":tenant,"X-OpsBlaze-Token":token}
    reviewed = headers | {"X-OpsBlaze-Reviewer-Token":reviewer}
    foreign = reviewed | {"X-Tenant-Id":other}

    response_state = {"ratio":0}
    served = []
    class LocalPrometheus(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return
        def do_GET(self):
            parsed = urlsplit(self.path)
            if parsed.path == "/api/v1/alerts":
                data = {"status":"success","data":{"alerts":[]}}
                served.append("alerts")
            elif parsed.path == "/api/v1/query":
                query = parse_qs(parsed.query)
                if query.get("query") != [REPOLENS_HTTP_SUCCESS_RULE["query"]]:
                    self.send_error(400)
                    return
                value = response_state["ratio"]
                stamp = float(query["time"][0])
                data = {"status":"success","data":{"resultType":"vector","result":[{"value":[stamp,str(value)]}]}}
                served.append(value)
            else:
                self.send_error(404)
                return
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1",0),LocalPrometheus)
    thread = threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    engine = None
    try:
        config = validate_config({"source_id":source,"base_url":f"http://127.0.0.1:{server.server_port}",
                                  "services":{"backend":{"traffic":REPOLENS_HTTP_SUCCESS_RULE}}})
        pin = config_pin(config)
        async with sessions.begin() as session:
            session.add(MonitoringSource(tenant_id=tenant,source_id=source,config_sha256=pin,
                                         ingest_role="opsblaze_monitor_ci",enabled=True))
        engine = monitoring_engine()
        await verify_ingest_role(engine,{"tenant":tenant,"source":source,"config_sha256":pin})
        collector_sessions = async_sessionmaker(engine,expire_on_commit=False)
        async with AsyncClient(transport=ASGITransport(app=app),base_url="http://local-api") as client:
            created = await client.post("/v1/incidents",headers=headers | {"Idempotency-Key":"local-native-witness"},
                                        json={"target_id":source})
            assert created.status_code == 202, created.text
            incident = UUID(created.json()["id"])
            pins = []
            for ratio, expected in ((0,"REVIEW_METRICS"),(1,"NO_ACTIVE_ALERTS")):
                response_state["ratio"] = ratio
                observation = await collect_evidence(config,allow_loopback_http=True)
                digest = snapshot_digest(observation)
                decision = reference_decision(aggregate(observation),metric_context(observation))
                assert decision == expected
                cycle = {"scope":"READ_ONLY_MONITORING_CYCLE","source_id":source,"snapshot_sha256":digest,
                         "telemetry_complete":True,"promotion_eligible":False,
                         "triage":{"scope":"LOCAL_RULE_TRIAGE","status":"COMPLETED",
                                   "decision":decision,"snapshot_sha256":digest}}
                async with collector_sessions() as session:
                    await save_cycle(session,tenant,source,observation,cycle)
                async with sessions() as session:
                    latest = await latest_summary(session,tenant,source)
                    assert latest.summary.repolens_http_success == ratio and latest.snapshot_sha256 == digest
                pins.append(digest)
            assert pins[0] != pins[1] and served == ["alerts",0,"alerts",1]
            witness_path = f"/v1/incidents/{incident}/outcomes/repolens"
            witness_body = {"before_sha256":pins[0],"after_sha256":pins[1]}
            assert (await client.post(witness_path,headers=headers,json=witness_body)).status_code == 403
            assert (await client.post(witness_path,headers=foreign,json=witness_body)).status_code == 404
            assert (await client.post(witness_path,headers=reviewed,json={
                "before_sha256":pins[1],"after_sha256":pins[0]})).status_code == 409
            witnessed = await client.post(witness_path,headers=reviewed,json=witness_body)
            assert witnessed.status_code == 201, witnessed.text
            assert witnessed.json()["label"] == "VERIFIED"
            assert witnessed.json()["witness_source"] == REPOLENS_MONITORING_WITNESS
            assert (await client.post(witness_path,headers=reviewed,json=witness_body)).status_code == 409
            consent = await client.post(f"/v1/incidents/{incident}/consent",headers=headers | {"If-Match":"0"},
                                        json={"allow":True})
            assert consent.status_code == 202
            capsule = await client.post(f"/v1/incidents/{incident}/experiences/capture",headers=headers)
            assert capsule.status_code == 201 and capsule.json()["status"] == "VALID", capsule.text
            lesson = await client.post("/v1/lessons",headers=headers,json={
                "source_capsule_id":capsule.json()["id"],"rule_id":"PROBE_HEALTH_FIRST"})
            assert lesson.status_code == 201 and lesson.json()["status"] == "DRAFT", lesson.text
            path = f'/v1/lessons/{lesson.json()["id"]}'
            validated = await client.post(path+"/validate",headers=reviewed | {"If-Match":"1"})
            assert validated.status_code == 202 and validated.json()["status"] == "VALIDATED"
            assert (await client.post(path+"/activate",headers=headers | {"If-Match":"2"})).status_code == 403
            assert (await client.post(path+"/activate",headers=foreign | {"If-Match":"2"})).status_code == 404
            active = await client.post(path+"/activate",headers=reviewed | {"If-Match":"2"})
            assert active.status_code == 202 and active.json()["status"] == "ACTIVE", active.text
            assert active.json()["version"] == 3
            async with sessions() as session:
                receipt = await session.scalar(select(OutcomeRevision).where(OutcomeRevision.incident_id==incident))
                assert receipt.reviewer_id == "DEV_REVIEWER_CREDENTIAL"
                assert [item["snapshot_sha256"] for item in receipt.source_observations] == pins
                kinds = (await session.scalars(select(UIEvent.kind).where(UIEvent.incident_id==incident))).all()
                assert "OUTCOME_RECORDED" in kinds and "LESSON_ACTIVATED" in kinds
                assert await session.scalar(select(func.count()).select_from(EffectReceipt).where(
                    EffectReceipt.incident_id==incident)) == 0
    finally:
        if engine is not None:
            await engine.dispose()
        await asyncio.to_thread(server.shutdown)
        server.server_close()
        thread.join(timeout=3)
