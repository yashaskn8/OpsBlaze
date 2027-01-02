"""Native restricted-role capture, safe metadata witness, and integrity parity."""

import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.experiences import (
    _projector_evidence_roster,
    capsule_evidence_intact,
    set_consent,
)
from backend.models import (
    Evidence,
    ExperienceCapsule,
    ExperienceConsent,
    OutboxEntry,
    OutcomeRevision,
    TenantExperienceConsent,
)
from backend.schemas import IncidentCreate
from backend.services import admit_incident
from backend.settings import get_settings
from backend.workers.experience_projector import (
    project_experience_outbox,
    projector_database_url,
)

pytestmark = [pytest.mark.integration, pytest.mark.pg_e2e]


async def test_native_restricted_evidence_validation_uses_exact_scoped_metadata():
    settings = get_settings()
    owner_engine = create_async_engine(settings.database_url)
    worker_engine = create_async_engine(projector_database_url(settings))
    owner = async_sessionmaker(owner_engine, expire_on_commit=False)
    worker = async_sessionmaker(worker_engine, expire_on_commit=False)
    tenant = "projection-roster-" + uuid4().hex[:12]
    foreign_tenant = tenant + "-other"
    excerpt = "Reconciliation \u00e9 \u20b9 \U0001f680 \u6c34\n"
    canonical_hash = hashlib.sha256(excerpt.encode("utf-8")).hexdigest()
    baseline_time = datetime.now(UTC)
    signature = "public.projector_evidence_roster(uuid,varchar,uuid[])"

    async def prepare(tenant_id, key, count):
        async with owner() as session:
            incident = await admit_incident(
                session, tenant_id, key, IncidentCreate(target_id="local-simulator")
            )
        async with owner() as session:
            await set_consent(session, tenant_id, incident.id, 0, True)
        outcome = uuid4()
        refs = []
        async with owner.begin() as session:
            start = await session.scalar(select(OutboxEntry).where(OutboxEntry.incident_id == incident.id))
            start.delivered_at = baseline_time
            session.add(OutcomeRevision(
                id=outcome, tenant_id=tenant_id, incident_id=incident.id, revision=1,
                label="VERIFIED", witness_source="SIMULATOR_WITNESS",
                observed_version=1, reason="controlled recovery witness",
            ))
            for index in range(count):
                proof = uuid4()
                refs.append(proof)
                session.add(Evidence(
                    id=proof, tenant_id=tenant_id, incident_id=incident.id, target_id=incident.target_id,
                    source="SIMULATOR", source_version="1", target_version=1,
                    observed_at=baseline_time, captured_at=baseline_time + timedelta(seconds=index),
                    expires_at=baseline_time + timedelta(days=1), sha256=canonical_hash,
                    redacted_excerpt=excerpt, classification="INTERNAL", validity="VALID",
                ))
            session.add(OutboxEntry(
                incident_id=incident.id, kind="PROJECT_EXPERIENCE",
                payload={"outcome_id": str(outcome)},
            ))
        return incident.id, {"outcome_id": str(outcome)}, refs

    async def witness(tenant_id, incident_id, refs=None):
        async with worker() as session:
            return await _projector_evidence_roster(session, tenant_id, incident_id, refs)

    try:
        primary, payload, refs = await prepare(tenant, "primary", 26)
        same_tenant_other, _, other_refs = await prepare(tenant, "other", 1)
        foreign, _, foreign_refs = await prepare(foreign_tenant, "foreign", 1)
        empty, _, _ = await prepare(tenant, "empty", 0)

        # SQL function metadata and grants are genuine catalog observations.
        async with worker() as session:
            assert await session.scalar(text("SELECT has_function_privilege(current_user,:signature,'EXECUTE')"),
                                        {"signature": signature})
            assert not await session.scalar(text(
                "SELECT has_function_privilege('opsblaze_monitor_ci',:signature,'EXECUTE')"
            ), {"signature": signature})
            assert await session.scalar(text("""
                SELECT p.prosecdef AND p.provolatile = 's' AND p.proowner = t.relowner
                       AND p.proconfig = ARRAY['search_path=pg_catalog, pg_temp']
                FROM pg_catalog.pg_proc p, pg_catalog.pg_class t
                WHERE p.oid = CAST(:signature AS regprocedure)
                  AND t.oid = 'public.evidence'::regclass
            """), {"signature": signature})
            for field in ("redacted_excerpt", "sha256", "target_id", "classification", "expires_at", "observed_at"):
                assert not await session.scalar(text(
                    "SELECT has_column_privilege(current_user,'public.evidence',:column,'SELECT')"
                ), {"column": field})

        # Bounded canonical roster and exact references, including empty roster.
        assert await witness(tenant, primary) == refs[:25]
        assert await witness(tenant, primary, refs[:25]) == refs[:25]
        assert await witness(tenant, empty) == []
        assert await witness(tenant, empty, []) == []
        assert await witness(tenant, primary, refs) is None
        assert await witness(tenant, primary, [refs[0], refs[0]]) is None
        assert await witness(tenant, primary, [None]) is None
        assert await witness(tenant, primary, [uuid4()]) is None
        assert await witness(tenant, primary, other_refs) is None
        assert await witness(tenant, primary, foreign_refs) is None
        assert await witness(tenant, foreign) is None
        assert await witness(tenant, foreign, []) is None

        assert await project_experience_outbox(worker, tenant, str(primary), payload) == "CAPTURED"
        async with owner() as session:
            capsule = await session.scalar(select(ExperienceCapsule).where(ExperienceCapsule.incident_id == primary))
            assert capsule.evidence_ids == [str(r) for r in refs[:25]]
            capsule_id = capsule.id
            assert await capsule_evidence_intact(session, capsule, "local-simulator")

        # Replays must fail closed on exactly the same data as primary Python
        # verification. Each change is a benign fixture mutation in this cluster.
        mutations = [
            ("sha256", "0" * 64),
            ("redacted_excerpt", excerpt + "!"),
            ("target_id", "not-the-source"),
            ("classification", "RESTRICTED"),
            ("expires_at", baseline_time - timedelta(days=1)),
            ("validity", "EXPIRED"),
        ]
        for field, bad in mutations:
            async with owner.begin() as session:
                row = await session.get(Evidence, refs[0])
                old = getattr(row, field)
                setattr(row, field, bad)
            async with owner() as session:
                capsule = await session.get(ExperienceCapsule, capsule_id)
                assert not await capsule_evidence_intact(session, capsule, "local-simulator"), field
            assert await witness(tenant, primary, refs[:25]) is None, field
            assert await project_experience_outbox(worker, tenant, str(primary), payload) == "INELIGIBLE", field
            async with owner.begin() as session:
                row = await session.get(Evidence, refs[0])
                setattr(row, field, old)

        assert await project_experience_outbox(worker, tenant, str(primary), payload) == "CAPTURED"
        # Initial capture of malformed evidence must also fail rather than
        # persist a capsule. The source remains available for safe retry.
        async with owner.begin() as session:
            row = await session.get(Evidence, other_refs[0])
            row.sha256 = "0" * 64
        assert await witness(tenant, same_tenant_other) is None
        async with owner() as session:
            latest = await session.scalar(select(OutcomeRevision).where(OutcomeRevision.incident_id == same_tenant_other))
            other_payload = {"outcome_id": str(latest.id)}
        assert await project_experience_outbox(worker, tenant, str(same_tenant_other), other_payload) == "INELIGIBLE"
        async with owner() as session:
            assert await session.scalar(select(ExperienceCapsule.id).where(
                ExperienceCapsule.incident_id == same_tenant_other,
            )) is None

        # Revoked consent and completed/dead-lettered intent do not authorize
        # even an empty roster query or an otherwise valid existing capsule.
        async with owner.begin() as session:
            consent = await session.get(ExperienceConsent, primary)
            consent.allowed = False
        assert await witness(tenant, primary) is None
        assert await witness(tenant, primary, []) is None
        async with owner.begin() as session:
            consent = await session.get(ExperienceConsent, primary)
            consent.allowed = True
            session.add(TenantExperienceConsent(
                tenant_id=tenant, epoch=1, allowed=False, decided_at=baseline_time,
            ))
        assert await witness(tenant, primary) is None
        async with owner.begin() as session:
            policy = await session.get(TenantExperienceConsent, tenant)
            policy.allowed = True
            intent = await session.scalar(select(OutboxEntry).where(
                OutboxEntry.incident_id == primary, OutboxEntry.kind == "PROJECT_EXPERIENCE",
            ))
            intent.delivered_at = baseline_time
        assert await witness(tenant, primary) is None
        assert await witness(tenant, primary, refs[:25]) is None
        assert await witness(foreign_tenant, foreign, foreign_refs) == foreign_refs
    finally:
        await worker_engine.dispose()
        await owner_engine.dispose()
