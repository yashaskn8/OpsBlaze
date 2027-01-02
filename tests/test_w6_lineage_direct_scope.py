"""Independent direct-reference page scope and stale ORM source controls."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import select, update

from backend.lineage_projection import rebuild_evidence_page
from backend.models import ExperienceCapsule, LineageEdge, OutcomeRevision
from backend.schemas import IncidentCreate
from backend.services import admit_incident


@pytest.mark.asyncio
async def test_batched_direct_lineage_follows_fresh_source_and_rejects_cross_incident_targets(
    sessions_fixture,
):
    sessions = sessions_fixture
    async with sessions() as session:
        own = await admit_incident(
            session, "own", "direct-own", IncidentCreate(target_id="checkout")
        )
    async with sessions() as session:
        sibling = await admit_incident(
            session, "own", "direct-sibling", IncidentCreate(target_id="checkout")
        )
    async with sessions() as session:
        foreign = await admit_incident(
            session, "foreign", "direct-foreign", IncidentCreate(target_id="checkout")
        )
    source_ids = [UUID(int=i) for i in range(1, 4)]
    target_ids = [UUID(int=i) for i in range(100, 104)]
    expiry = datetime.now(UTC) + timedelta(hours=1)

    def outcome(idx, tenant, incident, revision):
        return OutcomeRevision(
            id=target_ids[idx],
            tenant_id=tenant,
            incident_id=incident.id,
            revision=revision,
            label="VERIFIED",
            witness_source="SIMULATOR_WITNESS",
            observed_version=revision,
            reason="controlled",
        )

    def edge(incident, tenant, src, dst):
        return LineageEdge(
            tenant_id=tenant,
            incident_id=incident.id,
            from_type="experience",
            from_id=src,
            to_type="outcome",
            to_id=dst,
            relation="DERIVED_FROM",
        )

    async with sessions.begin() as session:
        session.add_all(
            [
                outcome(0, "own", own, 1),
                outcome(1, "own", own, 2),
                outcome(2, "own", sibling, 1),
                outcome(3, "foreign", foreign, 1),
            ]
        )
        for s, t in zip(
            source_ids, [target_ids[0], target_ids[2], target_ids[3]], strict=True
        ):
            session.add(
                ExperienceCapsule(
                    id=s,
                    tenant_id="own",
                    incident_id=own.id,
                    outcome_revision_id=t,
                    consent_epoch=1,
                    target_digest="0" * 64,
                    evidence_ids=[],
                    status="VALID",
                    expires_at=expiry,
                )
            )
            session.add(edge(own, "own", s, t))
        # This unrelated edge must remain untouched regardless of rebuild.
        session.add(edge(foreign, "foreign", UUID(int=50), target_ids[3]))
    async with sessions() as original:
        cached = await original.get(ExperienceCapsule, source_ids[0])
        await original.commit()
        assert cached.outcome_revision_id == target_ids[0]
        async with sessions.begin() as writer:
            await writer.execute(
                update(ExperienceCapsule)
                .where(ExperienceCapsule.id == source_ids[0])
                .values(outcome_revision_id=target_ids[1])
            )
        async with original.begin():
            first = await rebuild_evidence_page(
                original, "own", own.id, "experience", limit=2
            )
        assert cached.outcome_revision_id == target_ids[1]
        assert first == {"processed": 2, "next_cursor": str(source_ids[1])}
        async with original.begin():
            second = await rebuild_evidence_page(
                original,
                "own",
                own.id,
                "experience",
                limit=2,
                cursor=UUID(first["next_cursor"]),
            )
        assert second == {"processed": 1, "next_cursor": None}
    async with sessions() as reader:
        all_edges = (await reader.scalars(select(LineageEdge))).all()
        actual = {(e.tenant_id, e.incident_id, e.from_id, e.to_id) for e in all_edges}
        assert actual == {
            ("own", own.id, source_ids[0], target_ids[1]),
            ("foreign", foreign.id, UUID(int=50), target_ids[3]),
        }
        dates = {e.from_id: e.created_at for e in all_edges}
    async with sessions.begin() as session:
        await rebuild_evidence_page(session, "own", own.id, "experience", limit=3)
    async with sessions() as reader:
        all_edges = (await reader.scalars(select(LineageEdge))).all()
        assert dates == {e.from_id: e.created_at for e in all_edges}
