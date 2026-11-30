"""Native disposable PostgreSQL and optional paired Temporal restore sentinel.

Checks a fresh PostgreSQL restore and, when supplied, a cold copy of the
native Temporal development store. The drill uses synthetic simulator data.
"""

import argparse
import asyncio
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import monotonic_ns
from uuid import UUID, uuid4

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import insert, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.engine import make_url
from temporalio.client import WorkflowExecutionStatus
from temporalio.testing import WorkflowEnvironment

from backend.experiences import capture_capsule, list_capsules, set_consent, set_tenant_consent
from backend.models import (
    Evidence,
    EffectReceipt,
    ExperienceCapsule,
    ExperienceConsent,
    IdentityProviderEvent,
    Incident,
    LineageEdge,
    OutboxEntry,
    OutcomeRevision,
    RevokedIdentity,
    TenantExperienceConsent,
)
from backend.settings import get_settings
from backend.workers.dispatcher import deliver_intent, dispatch_once, workflow_id
from backend.workers.recovery_audit import audit_exit_code, audit_recovery_consistency


def validate_pending_restore(
    found: tuple | None, expected: dict,
) -> None:
    """Fail closed if a crashed Temporal start intent changed during restore.

    Validate the durable row before any worker replays it; this check does
    not send a workflow, issue a signal, or mutate the source database.
    """
    if (
        found is None
        or len(found) != 9
        or type(found[0]) is not int
        or found[0] != expected["outbox_id"]
        or found[1] != UUID(expected["incident_id"])
        or found[2] != "START_WORKFLOW"
        or type(found[3]) is not int
        or found[3] != 2
        or found[4] is not None  # Not silently delivered.
        or found[5] is not None  # Not silently dead-lettered.
        or found[6] is not None  # START has no arbitrary signal payload.
        or found[7] is None
        or found[7].tzinfo is None
        or found[7].astimezone(timezone.utc).isoformat()
            != expected["available_at"]
        or found[8] != expected["workflow_id"]
    ):
        raise AssertionError("pending outbox replay state changed during restore")


def require_clean_restored_start(report: dict, outbox_id: int) -> None:
    if audit_exit_code(report) != 0 or [finding["outbox_id"] for finding in report["findings"]] != [outbox_id]:
        raise AssertionError("read-only recovery audit did not confirm the restored start")


def require_ephemeral_ci(phase: str) -> str:
    settings = get_settings()
    db = make_url(settings.database_url)
    expected = (
        db.database == "opsblaze" if phase in {"seed", "record-experience-revocations"}
        else db.database is not None and db.database.startswith("opsblaze_restore_")
    )
    if (
        os.environ.get("CI") != "true"
        or settings.environment != "development"
        or db.drivername != "postgresql+asyncpg"
        or db.host not in {"127.0.0.1", "localhost"}
        or not expected
    ):
        raise SystemExit("restore sentinel is limited to ephemeral native CI databases")
    return settings.database_url


async def revoke_sentinel_capsule(sessions: async_sessionmaker, record: dict) -> None:
    tenant = record["tenant"]
    if not tenant.startswith("restore-ci-"):
        raise ValueError("experience revocation replay requires a synthetic restore tenant")
    incident_id = UUID(record["incident_id"])
    capsule_id = UUID(record["capsule_id"])
    outcome_id = UUID(record["outcome_id"])
    async with sessions() as session:
        capsules = await list_capsules(session, tenant)
        visible = [(row.id, row.incident_id, row.outcome_revision_id, row.consent_epoch, row.tenant_consent_epoch)
                   for row in capsules]
        if visible != [(capsule_id, incident_id, outcome_id, 1, 2)]:
            raise ValueError("expected the scoped, reusable pre-revocation capsule")
    async with sessions() as session:
        consent = await set_consent(session, tenant, incident_id, 1, False)
        assert consent is not None and consent.epoch == 2 and not consent.allowed
        policy = await set_tenant_consent(session, tenant, 2, False)
        assert policy.epoch == 3 and not policy.allowed
        assert await list_capsules(session, tenant) == [], "revoked capsule remained eligible"


async def record_experience_revocations(database_url: str, manifest_path: Path) -> None:
    record = json.loads(manifest_path.read_text(encoding="utf-8"))
    if record.get("experience_revocations") != "PENDING":
        raise ValueError("source manifest does not have pending experience revocations")
    engine = create_async_engine(database_url)
    try:
        await revoke_sentinel_capsule(async_sessionmaker(engine, expire_on_commit=False), record)
        record["experience_revocations"] = "AFTER_SNAPSHOT"
        manifest_path.write_text(json.dumps(record), encoding="utf-8")
    finally:
        await engine.dispose()


async def seed(
    database_url: str, manifest_path: Path,
    temporal_store: Path | None = None, temporal_cli: str | None = None,
    *, defer_experience_revocations: bool = False,
) -> None:
    case_id, outcome_id, evidence_id = uuid4(), uuid4(), uuid4()
    uncertain_id, receipt_id = uuid4(), uuid4()
    pending_id = uuid4()
    tenant = "restore-ci-" + uuid4().hex[:12]
    revoked_actor = "ci-revoked-" + uuid4().hex[:12]
    event_digest = hashlib.sha256(
        f"{tenant}:{revoked_actor}:synthetic-revocation".encode("utf-8")
    ).hexdigest()
    now = datetime.now(timezone.utc)
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(insert(Incident).values(
                id=case_id, tenant_id=tenant, client_key="sentinel",
                request_sha256="0" * 64, target_id="synthetic-restore-only",
                created_by="ci-sentinel",
            ))
            await conn.execute(insert(Incident).values(
                id=uncertain_id, tenant_id=tenant, client_key="uncertain-effect",
                request_sha256="1" * 64, target_id="synthetic-uncertain-only",
                created_by="ci-sentinel", status_projection="NEEDS_REVIEW",
            ))
            await conn.execute(insert(Incident).values(
                id=pending_id, tenant_id=tenant, client_key="pending-replay",
                request_sha256="2" * 64, target_id="synthetic-pending-only",
                created_by="ci-sentinel",
            ))
            # A lost Temporal start ACK must survive a dump/restore as the
            # same replayable intent, not become delivered or dead-lettered.
            available_at = now - timedelta(minutes=5)
            pending_outbox_id = await conn.scalar(
                insert(OutboxEntry).values(
                    incident_id=pending_id, kind="START_WORKFLOW", attempt=2,
                    created_at=available_at, available_at=available_at, payload=None,
                ).returning(OutboxEntry.id)
            )
            # An unresolved receipt must never be upgraded to a successful
            # effect solely because a database has been restored.
            await conn.execute(insert(EffectReceipt).values(
                id=receipt_id, tenant_id=tenant, incident_id=uncertain_id,
                plan_digest="a" * 64, target_id="synthetic-uncertain-only",
                adapter_id="simulator", idempotency_key="restore-" + receipt_id.hex,
                permit_digest="b" * 64,
                fence=3, expected_version=7, state="UNKNOWN",
                attempt_count=1, observed_version=None,
            ))
            # A restored instance must preserve both the explicit security
            # revocation and the replay-resistant IdP event ledger.
            await conn.execute(insert(RevokedIdentity).values(
                tenant_id=tenant, actor_id=revoked_actor,
                revoked_at=now, revoked_by="ci-security", reason="synthetic-revocation",
            ))
            await conn.execute(insert(IdentityProviderEvent).values(
                event_digest=event_digest, tenant_id=tenant,
                actor_id=revoked_actor, received_at=now,
            ))
            await conn.execute(insert(TenantExperienceConsent).values(
                tenant_id=tenant, epoch=2, allowed=True,
                decided_at=now,
            ))
            await conn.execute(insert(ExperienceConsent).values(
                incident_id=case_id, tenant_id=tenant, epoch=1,
                allowed=True, decided_at=now,
            ))
            await conn.execute(insert(OutcomeRevision).values(
                id=outcome_id, tenant_id=tenant, incident_id=case_id,
                revision=1, label="VERIFIED", effect_id=None,
                witness_source="SIMULATOR_WITNESS", observed_version=1,
                reason="synthetic restore sentinel",
            ))
            excerpt = '{"healthy":true}'
            await conn.execute(insert(Evidence).values(
                id=evidence_id, tenant_id=tenant, incident_id=case_id,
                target_id="synthetic-restore-only", source="simulator.health",
                source_version="simulator-v1", target_version=1, observed_at=now,
                sha256=hashlib.sha256(excerpt.encode("utf-8")).hexdigest(),
                redacted_excerpt=excerpt, classification="INTERNAL", validity="VALID",
            ))
            await conn.execute(insert(OutboxEntry).values(
                incident_id=case_id, kind="PROJECT_EXPERIENCE",
                delivered_at=now, payload={"outcome_id": str(outcome_id)},
            ))
            revision = await conn.scalar(text("SELECT version_num FROM alembic_version"))
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions() as session:
            capsule = await capture_capsule(session, tenant, case_id, outcome_id)
            assert capsule is not None and capsule.evidence_ids == [str(evidence_id)] and capsule.target_digest
            assert [item.id for item in await list_capsules(session, tenant)] == [capsule.id]
        record = {
            "tenant": tenant,
            "incident_id": str(case_id),
            "outcome_id": str(outcome_id),
            "capsule_id": str(capsule.id),
            "capsule_captured_then_revoked_before_snapshot": not defer_experience_revocations,
            "experience_revocations": "PENDING" if defer_experience_revocations else "BEFORE_SNAPSHOT",
            "uncertain_incident_id": str(uncertain_id),
            "uncertain_receipt_id": str(receipt_id),
            "pending_incident_id": str(pending_id),
            "pending_outbox_id": pending_outbox_id,
            "pending_available_at": available_at.isoformat(),
            "pending_workflow_id": workflow_id(tenant, pending_id),
            "revoked_actor": revoked_actor,
            "identity_event_digest": event_digest,
            "revision": revision,
        }
        if not defer_experience_revocations:
            await revoke_sentinel_capsule(sessions, record)
        if temporal_store is not None:
            if temporal_store.exists():
                raise ValueError("seed requires a new disposable Temporal store")
            async with await WorkflowEnvironment.start_local(
                dev_server_database_filename=str(temporal_store), dev_server_existing_path=temporal_cli,
            ) as env:
                await deliver_intent(env.client, (
                    pending_outbox_id, tenant, str(pending_id), "START_WORKFLOW", None,
                ))
                handle = env.client.get_workflow_handle(record["pending_workflow_id"])
                record["temporal_run_id"] = (await handle.describe()).run_id
        manifest_path.write_text(json.dumps(record), encoding="utf-8")
    finally:
        await engine.dispose()


async def verify(
    database_url: str, manifest_path: Path, output: Path,
    temporal_store: Path | None = None, temporal_cli: str | None = None,
    *, recovery_started_ns: int | None = None, snapshot_quiesced_ns: int | None = None,
) -> None:
    if recovery_started_ns is not None and not 0 < recovery_started_ns <= monotonic_ns():
        raise ValueError("invalid monotonic recovery start")
    if snapshot_quiesced_ns is not None and (
        recovery_started_ns is None or not 0 < snapshot_quiesced_ns <= recovery_started_ns
    ):
        raise ValueError("invalid monotonic snapshot boundary")
    record = json.loads(manifest_path.read_text(encoding="utf-8"))
    revocations = record.get("experience_revocations")
    if revocations == "PENDING":
        raise ValueError("source experience revocations are pending")
    if revocations not in (None, "BEFORE_SNAPSHOT", "AFTER_SNAPSHOT"):
        raise ValueError("unknown experience revocation state")
    replay_experience_revocations = revocations == "AFTER_SNAPSHOT"
    tenant = record["tenant"]
    incident_id = UUID(record["incident_id"])
    outcome_id = UUID(record["outcome_id"])
    capsule_id = UUID(record["capsule_id"])
    uncertain_id = UUID(record["uncertain_incident_id"])
    receipt_id = UUID(record["uncertain_receipt_id"])
    pending_id = UUID(record["pending_incident_id"])
    revoked_actor = record["revoked_actor"]
    event_digest = record["identity_event_digest"]
    head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
    assert record["revision"] == head, "source schema is not at migration head"
    paired = "temporal_run_id" in record
    if paired != (temporal_store is not None):
        raise ValueError("paired restore requires both its Temporal store and seed manifest")
    if temporal_store is not None and (not temporal_store.is_file() or not temporal_store.stat().st_size):
        raise ValueError("restored Temporal store is missing or empty")
    engine = create_async_engine(database_url)
    try:
        if replay_experience_revocations:
            async with engine.connect() as conn:
                version = await conn.scalar(text("SELECT version_num FROM alembic_version"))
                assert version == head, "restored migration version differs"
            await revoke_sentinel_capsule(async_sessionmaker(engine, expire_on_commit=False), record)
        async with engine.connect() as conn:
            version = await conn.scalar(text("SELECT version_num FROM alembic_version"))
            assert version == head, "restored migration version differs"
            incident = (await conn.execute(select(
                Incident.tenant_id, Incident.target_id,
            ).where(Incident.id == incident_id))).one_or_none()
            assert incident == (tenant, "synthetic-restore-only")
            consent = (await conn.execute(select(
                ExperienceConsent.epoch, ExperienceConsent.allowed,
            ).where(ExperienceConsent.incident_id == incident_id))).one_or_none()
            assert consent == (2, False), "incident consent revocation was lost"
            policy = (await conn.execute(select(
                TenantExperienceConsent.epoch, TenantExperienceConsent.allowed,
            ).where(TenantExperienceConsent.tenant_id == tenant))).one_or_none()
            assert policy == (3, False), "tenant consent revocation was lost"
            outcome = await conn.scalar(select(OutcomeRevision.label).where(
                OutcomeRevision.id == outcome_id,
            ))
            assert outcome == "VERIFIED"
            capsule = (await conn.execute(select(
                ExperienceCapsule.status, ExperienceCapsule.target_digest,
                ExperienceCapsule.evidence_ids,
            ).where(ExperienceCapsule.id == capsule_id))).one_or_none()
            assert capsule == ("REVOKED", "", []), "revoked capsule was rehydrated"
            edge = (await conn.execute(select(
                LineageEdge.to_type, LineageEdge.to_id, LineageEdge.relation,
            ).where(
                LineageEdge.tenant_id == tenant, LineageEdge.incident_id == incident_id,
                LineageEdge.from_type == "experience", LineageEdge.from_id == capsule_id,
            ))).one_or_none()
            assert edge == ("outcome", outcome_id, "DERIVED_FROM"), "experience lineage was lost"
            assert await conn.scalar(text("""
                SELECT NOT EXISTS (
                    SELECT 1 FROM pg_catalog.aclexplode(
                        coalesce(f.proacl, pg_catalog.acldefault('f', f.proowner))
                    ) AS acl WHERE acl.grantee <> f.proowner
                )
                FROM pg_catalog.pg_proc AS f
                WHERE f.oid = 'public.project_experience_lineage()'::regprocedure
            """)) is True, "restored experience lineage function grants exceed owner scope"
            completed = await conn.scalar(select(OutboxEntry.id).where(
                OutboxEntry.incident_id == incident_id,
                OutboxEntry.kind == "PROJECT_EXPERIENCE",
                OutboxEntry.delivered_at.is_not(None),
            ))
            assert completed is not None, "delivered intent was not restored"
            # Check the pending START row exactly, including its existing
            # delivery and retry state. The workflow ID derives only from
            # restored tenant and incident identity.
            pending_row = (await conn.execute(select(
                OutboxEntry.id, OutboxEntry.incident_id, OutboxEntry.kind,
                OutboxEntry.attempt, OutboxEntry.delivered_at,
                OutboxEntry.dead_lettered_at, OutboxEntry.payload,
                OutboxEntry.available_at,
            ).where(
                OutboxEntry.id == record["pending_outbox_id"],
            ))).one_or_none()
            pending_found = (
                (*pending_row, workflow_id(tenant, pending_id))
                if pending_row is not None else None
            )
            validate_pending_restore(pending_found, {
                "outbox_id": record["pending_outbox_id"],
                "incident_id": record["pending_incident_id"],
                "available_at": record["pending_available_at"],
                "workflow_id": record["pending_workflow_id"],
            })
            pending_target = (await conn.execute(select(
                Incident.tenant_id, Incident.target_id,
            ).where(Incident.id == pending_id))).one_or_none()
            if pending_target != (tenant, "synthetic-pending-only"):
                raise AssertionError("pending workflow target changed during restore")
            # Persist the security decision and its IdP replay proof.
            revoked = (await conn.execute(select(
                RevokedIdentity.revoked_by,
                RevokedIdentity.reason,
            ).where(
                RevokedIdentity.tenant_id == tenant,
                RevokedIdentity.actor_id == revoked_actor,
            ))).one_or_none()
            assert revoked == (
                "ci-security", "synthetic-revocation",
            ), "identity revocation was lost during restore"
            event = (await conn.execute(select(
                IdentityProviderEvent.tenant_id, IdentityProviderEvent.actor_id,
            ).where(
                IdentityProviderEvent.event_digest == event_digest,
            ))).one_or_none()
            assert event == (
                tenant, revoked_actor,
            ), "IdP replay ledger was lost during restore"
            # A restored UNKNOWN receipt is not proof of a remote effect.
            uncertain = (await conn.execute(select(
                EffectReceipt.tenant_id, EffectReceipt.incident_id,
                EffectReceipt.target_id, EffectReceipt.state,
                EffectReceipt.permit_digest,
                EffectReceipt.attempt_count, EffectReceipt.fence,
                EffectReceipt.expected_version, EffectReceipt.observed_version,
            ).where(EffectReceipt.id == receipt_id))).one_or_none()
            assert uncertain == (
                tenant, uncertain_id, "synthetic-uncertain-only",
                "UNKNOWN", "b" * 64, 1, 3, 7, None,
            ), "uncertain effect safety state was altered or lost"
            uncertain_incident = await conn.scalar(select(
                Incident.status_projection,
            ).where(Incident.id == uncertain_id))
            assert uncertain_incident == "NEEDS_REVIEW", (
                "uncertain incident was accidentally promoted on restore"
            )
            protected = (await conn.execute(text("""
                SELECT c.relname FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND c.relname IN (
                    'outbox', 'incident', 'outcome_revision', 'evidence',
                    'experience_consent', 'tenant_experience_consent',
                    'experience_capsule'
                  )
                  AND c.relrowsecurity
            """))).scalars().all()
            assert len(protected) == 7, "RLS configuration missing in restored DB"
            # A restored RLS-enabled table without its policy or grants can
            # silently break the dedicated projector. Verify the policies.
            policy = await conn.scalar(text("""
                SELECT count(*) FROM pg_catalog.pg_policies
                WHERE schemaname = 'public' AND tablename = 'outbox'
                  AND policyname IN ('projector_outbox_read', 'projector_outbox_update')
            """))
            assert policy == 2, "restored outbox projector policies are incomplete"
            for table, column in (
                ("incident", "created_by"),
                ("outcome_revision", "reason"),
                ("evidence", "redacted_excerpt"),
            ):
                assert await conn.scalar(text("""
                    SELECT has_column_privilege(
                        'opsblaze_projector', :table_name, :column_name, 'SELECT'
                    )
                """), {
                    "table_name": f"public.{table}", "column_name": column,
                }) is False, f"restored projector can read forbidden {table}.{column}"
        # Exercise the actual restricted login against the restored database:
        # it must see the local projection but not a Temporal signal.
        projector_url = make_url(get_settings().projector_database_url)
        projector_url = projector_url.set(database=make_url(database_url).database)
        restricted = create_async_engine(projector_url)
        try:
            async with restricted.connect() as conn:
                assert await conn.scalar(text("SELECT current_user")) == "opsblaze_projector"
                assert await conn.scalar(text(
                    "SELECT has_function_privilege(current_user,"
                    " 'public.project_experience_lineage()', 'EXECUTE')"
                )) is False, "restored projector can execute the lineage trigger function"
                count = await conn.scalar(text("""
                    SELECT count(*) FROM public.outbox
                    WHERE incident_id = :incident
                      AND kind = 'PROJECT_EXPERIENCE'
                """), {"incident": incident_id})
                assert count == 1, "restored projection is not visible to projector"
                # Restricted projector must not see operational workflow
                # starts, even if they are still eligible for dispatch.
                hidden_start = await conn.scalar(text("""
                    SELECT count(*) FROM public.outbox
                    WHERE incident_id = :incident AND kind = 'START_WORKFLOW'
                """), {"incident": pending_id})
                assert hidden_start == 0, "projector can read pending Temporal start"
                assert await conn.scalar(text("""
                    SELECT has_column_privilege(
                        current_user, 'public.evidence', 'redacted_excerpt', 'SELECT'
                    )
                """)) is False
                assert await conn.scalar(text("""
                    SELECT has_table_privilege(
                        current_user, 'public.experience_capsule', 'INSERT'
                    )
                """)) is True, "projector capsule write grant was not restored"
                # The restored revoked incident has no pending projection;
                # RLS must not re-expose its source rows.
                for table, column, value in (
                    ("incident", "id", incident_id),
                    ("outcome_revision", "id", outcome_id),
                    ("experience_consent", "incident_id", incident_id),
                    ("tenant_experience_consent", "tenant_id", tenant),
                    ("experience_capsule", "id", capsule_id),
                ):
                    visible = await conn.scalar(text(
                        f"SELECT count(*) FROM public.{table} "
                        f"WHERE {column} = :value"
                    ), {"value": value})
                    assert visible == 0, f"restored RLS exposed revoked {table}"
            try:
                async with restricted.begin() as conn:
                    await conn.execute(text("""
                        INSERT INTO public.experience_capsule (
                            id, tenant_id, incident_id, outcome_revision_id,
                            consent_epoch, tenant_consent_epoch, target_digest,
                            evidence_ids, status, expires_at
                        ) VALUES (
                            :id, :tenant, :incident, :outcome,
                            2, 3, :digest, '[]'::json, 'VALID',
                            now() + interval '1 day'
                        )
                    """), {
                        "id": uuid4(), "tenant": tenant, "incident": incident_id,
                        "outcome": outcome_id, "digest": "0" * 64,
                    })
            except DBAPIError:
                pass  # RLS must deny a forged capsule without active intent.
            else:
                raise AssertionError("restored role can forge revoked capsule")
        finally:
            await restricted.dispose()
        async with async_sessionmaker(engine)() as session:
            assert await list_capsules(session, tenant) == [], "revoked capsule became eligible after restore"
        if temporal_store is not None:
            async with await WorkflowEnvironment.start_local(
                dev_server_database_filename=str(temporal_store), dev_server_existing_path=temporal_cli,
            ) as env:
                handle = env.client.get_workflow_handle(record["pending_workflow_id"])
                before = await handle.describe()
                assert before.run_id == record["temporal_run_id"], "restored Temporal run changed"
                assert before.status == WorkflowExecutionStatus.RUNNING, "restored workflow is not running"
                history = await handle.fetch_history()
                assert history.events[0].workflow_execution_started_event_attributes.workflow_type.name == "IncidentWorkflow"
                sessions = async_sessionmaker(engine)
                assert await dispatch_once(env.client, sessions, tenant_filter=tenant)
                assert not await dispatch_once(env.client, sessions, tenant_filter=tenant)
                async with sessions() as session:
                    outbox = await session.get(OutboxEntry, record["pending_outbox_id"])
                    assert outbox.attempt == 3 and outbox.delivered_at is not None, "restored outbox was not acknowledged"
                    assert outbox.dead_lettered_at is None
                assert (await handle.describe()).run_id == before.run_id, "recovery created a duplicate Temporal run"
                start_id = record["pending_outbox_id"]
                audit = await audit_recovery_consistency(
                    sessions, env.client, stale_seconds=1, after_id=start_id - 1, through_id=start_id,
                )
                require_clean_restored_start(audit, start_id)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps({
            "result": "PASS",
            "scope": "synthetic-single-host-postgresql-and-temporal" if paired else "synthetic-single-host-postgresql-only",
            "source_commit": os.environ.get("GITHUB_SHA", ""),
            "recovery_elapsed_ms": (
                None if recovery_started_ns is None else (monotonic_ns() - recovery_started_ns) // 1_000_000
            ),
            "recovery_point_age_upper_bound_ms": (
                (recovery_started_ns - snapshot_quiesced_ns + 999_999) // 1_000_000
                if snapshot_quiesced_ns is not None and recovery_started_ns is not None else None
            ),
            "loss_of_verified_sentinels": 0,
            "measurement_scope": "single-host recovery from a quiesced synthetic snapshot",
            "migration_revision": head,
            "revocation_rows": 2,
            "identity_revocation_preserved": True,
            "idp_event_replay_fence_preserved": True,
            "unresolved_effect_state_preserved": "UNKNOWN",
            "unresolved_effect_attempt_count": 1,
            "capsule_status": "REVOKED",
            "capsule_captured_then_revoked_before_snapshot": record.get("capsule_captured_then_revoked_before_snapshot") is True,
            "experience_revocations_replayed_after_restore": replay_experience_revocations,
            "capsule_reuse_blocked_after_restore": True,
            "experience_lineage_preserved": True,
            "experience_lineage_function_owner_only": True,
            "completed_projection_preserved": True,
            "pending_temporal_start_preserved": True,
            "pending_attempt_count": 2,
            "pending_still_undelivered": not paired,
            "pending_undelivered_before_reconciliation": True,
            "temporal_history_restored": paired,
            "restored_start_read_only_audit": "PASS" if paired else None,
            "restored_outbox_acknowledged_without_duplicate_workflow": paired,
            "pending_workflow_identity_stable": True,
            "pending_temporal_start_hidden_from_projector": True,
            "rls_tables_preserved": len(protected),
            "outbox_rls_policies_preserved": policy,
            "projector_denied_source_excerpts": True,
            "projector_restored_login_checked": True,
            "revoked_source_rows_hidden_from_projector": True,
            "forged_capsule_denied_after_restore": True,
            "production_certified": False,
        }, indent=2), encoding="utf-8")
        stores = "PostgreSQL and Temporal" if paired else "PostgreSQL"
        print(f"Native {stores} restore sentinel PASS (single-host simulator only)")
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("seed", "record-experience-revocations", "verify"))
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--defer-experience-revocations", action="store_true")
    parser.add_argument("--temporal-store", type=Path)
    parser.add_argument("--temporal-cli", help="existing official Temporal CLI executable for disposable testing")
    parser.add_argument("--recovery-started-ns", type=int, help="same-host monotonic time before restore")
    parser.add_argument("--snapshot-quiesced-ns", type=int, help="same-host monotonic time before taking the quiesced backup")
    args = parser.parse_args()
    if args.defer_experience_revocations and args.phase != "seed":
        parser.error("--defer-experience-revocations is valid only for seed")
    url = require_ephemeral_ci(args.phase)
    if args.phase == "seed":
        asyncio.run(seed(url, args.manifest, args.temporal_store, args.temporal_cli,
                         defer_experience_revocations=args.defer_experience_revocations))
    elif args.phase == "record-experience-revocations":
        asyncio.run(record_experience_revocations(url, args.manifest))
    else:
        if args.output is None:
            parser.error("--output is required for verify")
        asyncio.run(verify(url, args.manifest, args.output, args.temporal_store, args.temporal_cli,
                           recovery_started_ns=args.recovery_started_ns, snapshot_quiesced_ns=args.snapshot_quiesced_ns))


if __name__ == "__main__":
    main()
