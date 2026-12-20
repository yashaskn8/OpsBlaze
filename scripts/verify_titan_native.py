"""Installed-wheel qualification on disposable loopback PostgreSQL and Temporal."""

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

import httpx
from sqlalchemy import func, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from backend.models import EffectReceipt, MonitoringObservation, MonitoringRun, MonitoringSource
from backend.monitoring_binding import config_pin
from backend.monitoring_database import monitoring_engine, verify_ingest_role
from backend.monitoring_run_store import publish_run
from backend.settings import get_settings
from backend.titan_api import create_app
from backend.workers.monitoring import MonitoringActivities, queue_for
from backend.workflows.monitoring import MonitoringWorkflow

DB = "opsblaze_titan_disposable"
OWNER = "titan_native_owner"
INGESTOR = "titan_native_ingest"


def require_disposable_configuration():
    settings = get_settings()
    if (os.environ.get("TITAN_DISPOSABLE_NATIVE_E2E") != "1"
            or settings.environment != "development" or settings.inference_mode != "local_only"
            or settings.live_policy_promotion or settings.effect_adapter != "simulator"
            or settings.ai_advisory_enabled or not settings.local_token):
        raise ValueError("local-only disposable native qualification required")
    for raw, expected in ((settings.database_url, OWNER),
                          (os.environ.get("OPSBLAZE_MONITORING_DATABASE_URL", ""), INGESTOR)):
        url = make_url(raw)
        if (url.drivername, url.host, url.port, url.database, url.username, bool(url.query)) != (
                "postgresql+asyncpg", "127.0.0.1", 5432, DB, expected, False):
            raise ValueError("qualification requires the dedicated disposable loopback database")
    return settings


def snapshot(config, state):
    return {
        "schema_version": 1,
        "source": "prometheus_active_alerts",
        "observed_at": datetime.now(UTC).isoformat(),
        "alerts": [],
        "service_evidence": {
            "version": 1, "config_sha256": config_pin(config), "unmatched_alerts": 0,
            "services": {"test-service": {"firing": 0, "pending": 0, "signals": {"latency": {
                "source": "prometheus", "state": state,
                "value": 5 if state == "WITHIN_THRESHOLD" else None, "threshold": 10,
                "direction": "above", "query_sha256": "a" * 64,
            }}}},
        },
    }


def require(condition, label):
    if not condition:
        raise RuntimeError(label)


async def qualification():
    settings = require_disposable_configuration()
    owner_engine = create_async_engine(settings.database_url, hide_parameters=True,
                                      connect_args={"timeout": 10})
    ingest_engine = monitoring_engine()
    sessions = async_sessionmaker(owner_engine, expire_on_commit=False)
    tenant = "titan-fixture"
    source = "titan-ci-source"
    config = {"source_id": source}

    async def counts():
        async with sessions() as session:
            return tuple([await session.scalar(select(func.count()).select_from(table))
                          for table in (MonitoringSource, MonitoringObservation, MonitoringRun, EffectReceipt)])

    collected = []
    committed = []
    current = "WITHIN_THRESHOLD"

    async def collect_fixture(cfg, **kwargs):
        require(cfg == config and not any(kwargs.values()), "collector saw unexpected config or credential")
        collected.append(current)
        return snapshot(cfg, current)

    async def publish_with_lost_ack(session, req, observation, cycle):
        pin = await publish_run(session, req, observation, cycle)
        committed.append(pin)
        if len(committed) == 1:
            raise OSError("fixture lost the reply after commit")
        return pin

    try:
        require(await counts() == (0, 0, 0, 0), "disposable tables must be empty before testing")
        async with sessions.begin() as session:
            session.add(MonitoringSource(tenant_id=tenant, source_id=source, enabled=True,
                                         config_sha256=config_pin(config), ingest_role=INGESTOR))
        activities = MonitoringActivities(config, tenant, ingest_engine)
        app = create_app()
        headers = {"X-Tenant-Id": tenant, "X-OpsBlaze-Token": settings.local_token}
        async with await WorkflowEnvironment.start_local(
                ip="127.0.0.1", dev_server_startup_timeout=timedelta(seconds=45)) as temporal, (
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://installed-test")
        ) as api:
            async def run_flow(queue):
                run_id = str(uuid4())
                request = {"run_id": run_id, "tenant": tenant, "source": source, "config_sha256": config_pin(config)}
                await verify_ingest_role(ingest_engine, request)
                return await temporal.client.execute_workflow(
                    MonitoringWorkflow.run, request, id="monitoring-" + run_id, task_queue=queue,
                    execution_timeout=timedelta(seconds=35), rpc_timeout=timedelta(seconds=10))

            async def check_latest(result, expected, complete):
                response = await api.get("/v1/monitoring/latest", params={"source_id": source}, headers=headers)
                response.raise_for_status()
                view = response.json()
                require(view["snapshot_sha256"] == result["snapshot_sha256"], "API did not return committed digest")
                require(result["scope"] == "READ_ONLY_MONITORING_RUN" and result["promotion_eligible"] is False,
                        "monitoring workflow widened effect authority")
                summary = view["summary"]
                require(summary["review_kind"] == "LOCAL_RULE_TRIAGE" and summary["decision"] == expected
                        and summary["telemetry_complete"] is complete and summary["promotion_eligible"] is False,
                        "incorrect local-only summary")

            queue = queue_for(source)
            with (patch("backend.workers.monitoring.collect_evidence", collect_fixture),
                  patch("backend.workers.monitoring.publish_run", publish_with_lost_ack)):
                async with Worker(temporal.client, task_queue=queue, workflows=[MonitoringWorkflow],
                                  activities=[activities.collect_monitoring_review]):
                    result = await run_flow(queue)
                    require(collected == ["WITHIN_THRESHOLD"] and len(committed) == 1,
                            "lost reply caused duplicate collection or publication")
                    await check_latest(result, "NO_ACTIVE_ALERTS", True)
                    current = "NO_DATA"
                    result = await run_flow(queue)
                    await check_latest(result, "INSUFFICIENT_TELEMETRY", False)
            denied = await api.get("/v1/monitoring/latest", params={"source_id": source},
                                   headers={**headers, "X-Tenant-Id": "different-fixture-tenant"})
            require(denied.status_code == 404, "another tenant could read the monitoring observation")
        require(await counts() == (1, 2, 2, 0), "incorrect durable observation/run counts or effect receipt created")
        require(collected == ["WITHIN_THRESHOLD", "NO_DATA"] and len(committed) == 2,
                "wrong number of fixture polls or commits")
        print(json.dumps({"scope": "DISPOSABLE_NATIVE_MONITORING_ONLY", "workflow_runs": 2, "observations": 2,
                          "lost_ack_recovered_without_duplicate": True, "quiet_observation": "NO_ACTIVE_ALERTS",
                          "missing_observation": "INSUFFICIENT_TELEMETRY", "cross_tenant_denied": True,
                          "effect_receipts": 0, "live_effects_qualified": False}))
    finally:
        await ingest_engine.dispose()
        await owner_engine.dispose()


if __name__ == "__main__":
    asyncio.run(qualification())
