"""Atomic publication and replay for source-scoped monitoring workflows."""

from sqlalchemy import select, text

from backend.models import MonitoringObservation, MonitoringRun
from backend.monitoring_binding import require_observation_config
from backend.monitoring_run_contract import validate_request
from backend.monitoring_store import check_source, insert_cycle


async def lookup_run(session, request):
    validate_request(request)
    row = await session.scalar(select(MonitoringRun).where(MonitoringRun.run_id == request["run_id"]))
    if row is None:
        return None
    if (row.tenant_id, row.source_id, row.config_sha256) != (
            request["tenant"], request["source"], request["config_sha256"]):
        raise ValueError("monitoring run identity conflict")
    observation = await session.get(MonitoringObservation, (row.tenant_id, row.source_id, row.snapshot_sha256))
    if observation is None or observation.config_sha256 != row.config_sha256:
        raise ValueError("monitoring run observation provenance mismatch")
    return row.snapshot_sha256


async def publish_run(session, request, observation, cycle):
    validate_request(request)
    async with session.begin():
        await session.execute(text("SET LOCAL statement_timeout = '10s'"))
        # Same run UUID serializes commits, including activity retry overlap.
        await session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                              {"key": "opsblaze-monitoring-run:" + request["run_id"]})
        await check_source(session, request["tenant"], request["source"], request["config_sha256"])
        existing = await lookup_run(session, request)
        if existing is not None:
            return existing
        require_observation_config(observation, request["config_sha256"])
        await insert_cycle(session, request["tenant"], request["source"], observation, cycle)
        pin = cycle["snapshot_sha256"]
        session.add(MonitoringRun(run_id=request["run_id"], tenant_id=request["tenant"],
                                  source_id=request["source"], config_sha256=request["config_sha256"],
                                  snapshot_sha256=pin))
        await session.flush()
    return pin
