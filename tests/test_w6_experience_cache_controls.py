"""Independent W6 identity-map checks for retained-experience qualification."""

import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import update

from backend.experiences import (
    ConsentConflict,
    capture_capsule,
    list_capsules,
    set_consent,
)
from backend.models import Evidence, ExperienceCapsule, OutcomeRevision
from backend.schemas import IncidentCreate
from backend.services import admit_incident


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["stale-proof", "stale-capsule"])
async def test_reused_session_must_not_resurrect_old_capsule(
    sessions_fixture, mutation
):
    sessions = sessions_fixture
    tenant = "w6-memory"
    async with sessions() as session:
        incident = await admit_incident(
            session, tenant, mutation, IncidentCreate(target_id="orders")
        )
    async with sessions() as session:
        await set_consent(session, tenant, incident.id, 0, True)
    now = datetime.now(UTC)
    proof = uuid4()
    excerpt = '{"healthy":true,"source":"independent-test"}'
    async with sessions.begin() as session:
        session.add(
            OutcomeRevision(
                id=uuid4(),
                tenant_id=tenant,
                incident_id=incident.id,
                effect_id=None,
                revision=1,
                label="VERIFIED",
                witness_source="SIMULATOR_WITNESS",
                observed_version=1,
                reason="owner-controlled witness",
            )
        )
        session.add(
            Evidence(
                id=proof,
                tenant_id=tenant,
                incident_id=incident.id,
                target_id="orders",
                source="simulator.health",
                source_version="simulator-v1",
                target_version=1,
                observed_at=now,
                expires_at=now + timedelta(hours=1),
                sha256=hashlib.sha256(excerpt.encode()).hexdigest(),
                redacted_excerpt=excerpt,
                classification="INTERNAL",
                validity="VALID",
            )
        )
    async with sessions() as original:
        first = await capture_capsule(original, tenant, incident.id)
        # Explicitly retain the Evidence identity in the original ORM session.
        old_proof = await original.get(Evidence, proof)
        await original.commit()
        assert old_proof.sha256 == hashlib.sha256(excerpt.encode()).hexdigest()
        if mutation == "stale-proof":
            async with sessions.begin() as writer:
                await writer.execute(
                    update(Evidence).where(Evidence.id == proof).values(sha256="0" * 64)
                )
        else:
            async with sessions.begin() as writer:
                await writer.execute(
                    update(ExperienceCapsule)
                    .where(ExperienceCapsule.id == first.id)
                    .values(status="REVOKED")
                )
        async with sessions() as reader:
            assert await list_capsules(reader, tenant) == []
        with pytest.raises(ConsentConflict):
            await capture_capsule(original, tenant, incident.id)
