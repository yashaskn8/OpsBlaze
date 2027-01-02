"""Match source-driven lineage repair semantics while bounding SQL round trips."""

from datetime import UTC, datetime
from uuid import UUID

import pytest
from sqlalchemy import event, select

from backend.lineage_projection import rebuild_evidence_page
from backend.models import Evidence, HypothesisStep, LineageEdge
from backend.schemas import IncidentCreate
from backend.services import admit_incident


def evidence(id_, tenant, incident_id):
    return Evidence(
        id=id_, tenant_id=tenant, incident_id=incident_id, target_id="checkout",
        source="simulator.health", source_version="simulator-v1", target_version=1,
        observed_at=datetime.now(UTC), sha256="a" * 64, redacted_excerpt="{}",
        classification="INTERNAL", validity="VALID",
    )


def edge(tenant, incident_id, source, target):
    return LineageEdge(
        tenant_id=tenant, incident_id=incident_id, from_type="hypothesis",
        from_id=source, to_type="evidence", to_id=target, relation="CITES",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("source_count,refs_per_source,budget", [(20, 3, 4), (3, 150, 5)])
async def test_batched_repair_keeps_exact_scoped_edges_and_reduces_selects(
    sessions_fixture, source_count, refs_per_source, budget,
):
    async with sessions_fixture() as session:
        own = await admit_incident(session, "own", "own-page", IncidentCreate(target_id="checkout"))
    async with sessions_fixture() as session:
        foreign = await admit_incident(session, "foreign", "foreign-page", IncidentCreate(target_id="checkout"))

    own_proofs = {
        UUID(int=1000 + i * refs_per_source + j)
        for i in range(source_count)
        for j in range(refs_per_source)
    }
    foreign_proof = UUID(int=9000)
    stale = UUID(int=9001)
    unprocessed_id = UUID(int=source_count + 1)
    untouched_foreign_source = UUID(int=9900)
    async with sessions_fixture.begin() as session:
        session.add_all([evidence(ref, "own", own.id) for ref in own_proofs])
        session.add(evidence(foreign_proof, "foreign", foreign.id))
        for i in range(source_count):
            source_id = UUID(int=i+1)
            refs = [UUID(int=1000 + i * refs_per_source + j) for j in range(refs_per_source)]
            session.add(HypothesisStep(
                id=source_id, incident_id=own.id, step_no=i+1,
                model_id="deterministic", prompt_version="none", evidence_ids=[
                    str(refs[0]), str(foreign_proof), {"malformed": "ignored"},
                    *[str(ref) for ref in refs[1:]], str(refs[0]),
                ], cause_scores={}, probe_id="simulator.health", decision="ABSTAINED",
            ))
            # One correct edge must retain its created_at and one stale edge must disappear.
            session.add(edge("own", own.id, source_id, refs[0]))
            session.add(edge("own", own.id, source_id, stale))
        session.add(HypothesisStep(
            id=unprocessed_id, incident_id=own.id, step_no=source_count+1,
            model_id="deterministic", prompt_version="none", evidence_ids=[],
            cause_scores={}, probe_id="simulator.health", decision="ABSTAINED",
        ))
        session.add(edge("own", own.id, unprocessed_id, stale))
        session.add(edge("foreign", foreign.id, untouched_foreign_source, foreign_proof))

    async with sessions_fixture() as session:
        retained = {row.from_id: row.created_at for row in (
            await session.scalars(select(LineageEdge).where(
                LineageEdge.tenant_id == "own", LineageEdge.to_id != stale,
            ))
        ).all()}
        bind = session.get_bind()

    reads = []

    def count(_connection, _cursor, statement, _parameters, _context, _executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            reads.append(statement)

    event.listen(bind, "before_cursor_execute", count)
    try:
        async with sessions_fixture.begin() as session:
            report = await rebuild_evidence_page(session, "own", own.id, "hypothesis", limit=source_count)
        first_count = len(reads)
        reads.clear()
        async with sessions_fixture.begin() as session:
            second = await rebuild_evidence_page(session, "own", own.id, "hypothesis", limit=source_count)
        replay_count = len(reads)
    finally:
        event.remove(bind, "before_cursor_execute", count)

    assert report == second == {"processed": source_count, "next_cursor": str(UUID(int=source_count))}
    expected = {
        (UUID(int=i+1), UUID(int=1000 + i*refs_per_source+j))
        for i in range(source_count)
        for j in range(refs_per_source)
    }
    async with sessions_fixture() as session:
        rows = (await session.scalars(select(LineageEdge))).all()
        actual = {(row.from_id, row.to_id) for row in rows if row.tenant_id == "own" and row.from_id != unprocessed_id}
        assert actual == expected
        assert (unprocessed_id, stale) in {(row.from_id, row.to_id) for row in rows}
        assert (untouched_foreign_source, foreign_proof) in {(row.from_id, row.to_id) for row in rows}
        assert all(row.created_at == retained[row.from_id] for row in rows
                   if row.from_id in retained and row.to_id == UUID(int=1000 + (row.from_id.int-1)*refs_per_source))

    print(f"page={source_count}, references={len(own_proofs)}, select_first={first_count}, select_replay={replay_count}")
    assert first_count <= budget
    assert replay_count <= budget


@pytest.mark.asyncio
async def test_oversized_existing_cache_repairs_without_truncating_edges(sessions_fixture, monkeypatch):
    from backend import lineage_projection

    async with sessions_fixture() as session:
        incident = await admit_incident(session, "own", "oversized", IncidentCreate(target_id="checkout"))
    source = UUID(int=1)
    target = UUID(int=100)
    async with sessions_fixture.begin() as session:
        session.add(evidence(target, "own", incident.id))
        session.add(HypothesisStep(
            id=source, incident_id=incident.id, step_no=1, model_id="deterministic",
            prompt_version="none", evidence_ids=[str(target)], cause_scores={},
            probe_id="simulator.health", decision="ABSTAINED",
        ))
        session.add_all([edge("own", incident.id, source, UUID(int=i)) for i in (100, 101, 102, 103)])
    # Force a small normal bulk-read cap without changing the actual evidence
    # reference contract. Overflow must preserve correctness, not stop early.
    monkeypatch.setattr(lineage_projection, "MAX_EVIDENCE_REFS", 2)
    async with sessions_fixture.begin() as session:
        assert await rebuild_evidence_page(session, "own", incident.id, "hypothesis") == {
            "processed": 1, "next_cursor": None,
        }
    async with sessions_fixture() as session:
        rows = (await session.scalars(select(LineageEdge))).all()
        assert [(row.from_id, row.to_id, row.relation) for row in rows] == [(source, target, "CITES")]
