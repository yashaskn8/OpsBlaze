"""Read-only investigation metrics aggregate/projection contract."""
from collections import Counter
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import event, insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from backend.api import incident_investigation_metrics
from backend.models import (
    Base, Evidence, HypothesisStep, Incident, ModelAdvisory, ProbeCall, ProbeCapability,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [0, 3, 129])
async def test_investigation_metrics_exact_without_loading_unused_history(size):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    session_maker = async_sessionmaker(engine, expire_on_commit=False)
    incident_id = uuid4()
    tenant = "metrics-local"
    now = datetime(2027, 1, 2, tzinfo=UTC)
    catalogs = ("trace.test", "metrics.test", "logs.test")
    score_cases = (({}, None), ({"b": 1, "a": 1}, "b"),
                   ({"a": 1, "b": 1}, "a"), ([], None), ({"a": 2}, "a"))
    probe_rows = []
    step_rows = []
    leaders = []
    expected_counts = Counter()
    elapsed_total = reserved_total = used_total = denials = 0
    for i in range(size):
        catalog = catalogs[i % len(catalogs)]
        denied = i % 5 == 0
        scores, leader = score_cases[i % len(score_cases)]
        elapsed = None if i % 7 == 0 else i % 11
        reserved, used = i % 17, i % 9
        probe_rows.append(dict(
            id=uuid4(), incident_id=incident_id, step_no=i + 1,
            catalog_id=catalog, outcome="DENIED" if denied else "COMPLETED",
        ))
        step_rows.append(dict(
            id=uuid4(), incident_id=incident_id, step_no=i + 1,
            model_id="local", prompt_version="fixture", evidence_ids=["unused"],
            cause_scores=scores, probe_id=catalog, decision="OBSERVE",
            elapsed_ms=elapsed, token_reserved=reserved, token_used=used,
            competing_hypotheses=[{"detail": "unused explanation " * 50}],
        ))
        leaders.append(leader)
        expected_counts[catalog] += 1
        denials += int(denied)
        elapsed_total += elapsed or 0
        reserved_total += reserved
        used_total += used
    objects = Counter()
    statements = []
    def count_object(_session, loaded):
        objects[type(loaded).__name__] += 1
    def count_sql(_conn, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(lambda sync: Base.metadata.create_all(
                sync, tables=[model.__table__ for model in (
                    Incident, Evidence, ProbeCall, HypothesisStep, ProbeCapability, ModelAdvisory,
                )],
            ))
            await conn.execute(insert(Incident.__table__).values(
                id=incident_id, tenant_id=tenant, target_id="local",
                client_key="metrics-case", request_sha256="a" * 64,
            ))
            if size:
                await conn.execute(insert(ProbeCall.__table__), probe_rows)
                await conn.execute(insert(HypothesisStep.__table__), step_rows)
                await conn.execute(insert(ProbeCapability.__table__), [
                    dict(id=uuid4(), tenant_id=tenant, incident_id=incident_id,
                         catalog_id=key, catalog_version="v1", expires_at=now + timedelta(hours=1),
                         revoked_at=now if i == 1 else None)
                    for i, key in enumerate(catalogs)
                ])
                await conn.execute(insert(ModelAdvisory.__table__).values(
                    incident_id=incident_id, tenant_id=tenant, model_id="local",
                    state="COMPLETE", tokens_reserved=20, tokens_used=12,
                    response_metadata={"reported_total_tokens": 12, "latency_ms": 7},
                ))
        event.listen(Session, "loaded_as_persistent", count_object)
        event.listen(engine.sync_engine, "before_cursor_execute", count_sql)
        try:
            async with session_maker() as session:
                result = await incident_investigation_metrics(incident_id, tenant, session)
        finally:
            event.remove(Session, "loaded_as_persistent", count_object)
            event.remove(engine.sync_engine, "before_cursor_execute", count_sql)
        assert result == {
            "incident_id": str(incident_id), "probe_calls_total": size,
            "probe_selections": dict(expected_counts), "probe_denials": denials,
            "hypothesis_steps": size,
            "hypothesis_changes": sum(a != b for a, b in zip(leaders, leaders[1:])),
            "total_elapsed_ms": elapsed_total,
            "tokens_reserved": reserved_total, "tokens_used": used_total,
            "advisory_usage": (
                {"state": "COMPLETE", "reserved_tokens": 20, "reported_tokens": 12, "latency_ms": 7}
                if size else None
            ),
            "capabilities_issued": len(catalogs) if size else 0,
            "capabilities_revoked": 1 if size else 0,
        }
        assert list(result["probe_selections"]) == list(expected_counts)
        assert all(objects[model] == 0 for model in (
            "ProbeCall", "HypothesisStep", "ProbeCapability",
        ))
        assert not any(
            "hypothesis_step.evidence_ids" in sql or "hypothesis_step.competing_hypotheses" in sql
            for sql in statements
        )
    finally:
        await engine.dispose()

