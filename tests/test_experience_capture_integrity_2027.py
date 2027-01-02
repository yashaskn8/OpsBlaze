"""Capture and replay must agree with the actual retained-experience read boundary."""
import hashlib
from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from test_monitoring_projection import fixture

from backend.experiences import (
    ConsentConflict,
    capture_capsule,
    list_capsules,
    set_consent,
)
from backend.models import (
    Evidence,
    ExperienceCapsule,
    MonitoringObservation,
    MonitoringSource,
    OutcomeRevision,
)
from backend.monitoring_projection import project, snapshot_digest
from backend.monitoring_store import summary_history
from backend.schemas import IncidentCreate
from backend.services import admit_incident


async def prepare(sessions, key):
    now = datetime.now(UTC)
    excerpt = '{"healthy":true}'
    async with sessions() as session:
        incident = await admit_incident(session, "t-memory", key, IncidentCreate(target_id="checkout"))
    async with sessions() as session:
        await set_consent(session, "t-memory", incident.id, 0, True)
    proof_id = uuid4()
    async with sessions.begin() as session:
        session.add(OutcomeRevision(
            id=uuid4(), tenant_id="t-memory", incident_id=incident.id, effect_id=None,
            revision=1, label="VERIFIED", witness_source="SIMULATOR_WITNESS",
            observed_version=1, reason="controlled witness",
        ))
        session.add(Evidence(
            id=proof_id, tenant_id="t-memory", incident_id=incident.id, target_id="checkout",
            source="simulator.health", source_version="simulator-v1", target_version=1,
            observed_at=now, expires_at=now + timedelta(hours=1),
            sha256=hashlib.sha256(excerpt.encode()).hexdigest(),
            redacted_excerpt=excerpt, classification="INTERNAL", validity="VALID",
        ))
    return incident.id, proof_id


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["hash", "expired", "target", "classification"])
@pytest.mark.parametrize("when", ["initial", "replay"])
async def test_capture_cannot_confirm_an_unreadable_experience(sessions_fixture, mutation, when):
    sessions = sessions_fixture
    incident, proof = await prepare(sessions, f"{mutation}-{when}")
    prior = None
    if when == "replay":
        async with sessions() as session:
            prior = await capture_capsule(session, "t-memory", incident)
    async with sessions.begin() as session:
        row = await session.get(Evidence, proof)
        if mutation == "hash":
            row.sha256 = "0" * 64
        elif mutation == "expired":
            row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        elif mutation == "target":
            row.target_id = "different-service"
        else:
            row.classification = "EXTERNAL"
    async with sessions() as session:
        with pytest.raises(ConsentConflict):
            await capture_capsule(session, "t-memory", incident)
        assert await list_capsules(session, "t-memory") == []
        if prior is not None:
            # A refused replay does not destroy prior audit metadata.
            stored = await session.get(ExperienceCapsule, prior.id)
            assert stored.id == prior.id and stored.evidence_ids == [str(proof)]


@pytest.mark.asyncio
async def test_healthy_evidence_capture_and_replay_remain_idempotent(sessions_fixture):
    incident, proof = await prepare(sessions_fixture, "healthy")
    async with sessions_fixture() as session:
        first = await capture_capsule(session, "t-memory", incident)
        second = await capture_capsule(session, "t-memory", incident)
        assert first.id == second.id
        assert first.evidence_ids == [str(proof)]
        assert [row.id for row in await list_capsules(session, "t-memory")] == [first.id]


@pytest.mark.asyncio
@pytest.mark.parametrize("offset", [-8, 0, 5.5, 12])
async def test_sqlite_monitoring_history_uses_the_instant_not_client_wall_clock(sessions_fixture, offset):
    source, tenant = "clock-read", "t-clock"
    now = datetime(2027, 1, 2, 10, 30, tzinfo=UTC)
    raw, cycle = fixture()
    async with sessions_fixture.begin() as session:
        session.add(MonitoringSource(source_id=source, tenant_id=tenant,
            config_sha256="a" * 64, enabled=True))
        for minute in (61, 60, 20, 0, -1):
            raw["observed_at"] = (now - timedelta(minutes=minute)).isoformat()
            raw["service_evidence"]["config_sha256"] = "a" * 64
            cycle["source_id"] = source
            pin = cycle["snapshot_sha256"] = cycle["triage"]["snapshot_sha256"] = snapshot_digest(raw)
            stamp, summary = project(raw, cycle)
            session.add(MonitoringObservation(tenant_id=tenant, source_id=source, snapshot_sha256=pin,
                observed_at=stamp, summary=summary.model_dump(), config_sha256="a" * 64))
    caller_time = now.astimezone(timezone(timedelta(hours=offset)))
    async with sessions_fixture() as session:
        history = await summary_history(session, tenant, source, "1h", now=caller_time)
        assert [view.observed_at for view in history.observations] == [
            now - timedelta(minutes=60), now - timedelta(minutes=20), now
        ]
        assert history.start_at == now - timedelta(hours=1)
        assert history.end_at == now


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["capsule", "proof"])
async def test_retained_page_reloads_cached_rows_after_committed_change(sessions_fixture, mutation):
    incident, proof_id = await prepare(sessions_fixture, f"cache-{mutation}")
    async with sessions_fixture() as reader:
        cached_capsule = await capture_capsule(reader, "t-memory", incident)
        cached_proof = await reader.get(Evidence, proof_id)
        await reader.commit()
        assert cached_capsule.evidence_ids == [str(proof_id)]
        assert cached_proof.validity == "VALID"
        async with sessions_fixture.begin() as writer:
            if mutation == "capsule":
                row = await writer.get(ExperienceCapsule, cached_capsule.id)
                row.target_digest = "0" * 64
            else:
                row = await writer.get(Evidence, proof_id)
                row.sha256 = "0" * 64
        assert await list_capsules(reader, "t-memory") == []
