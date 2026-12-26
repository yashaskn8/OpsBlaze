"""Durable PostgreSQL-backed persistence for the 12-agent defensive control plane.

Replaces process-local ephemeral state with restart-safe, tenant-isolated SQLAlchemy
async persistence for:
- Idempotent investigation lifecycle (`agentic_investigation`)
- Persistent tenant-scoped provenance memory (`agentic_memory_record`)
- Independently verifiable SHA-256 hash-chained audit logs (`agentic_audit_entry`)
- Persistent global/per-tenant emergency suspension (`agentic_suspension_control`)
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.agentic_defense import (
    ALL_ANALYTICAL_AGENT_CONTRACTS,
    MAX_DELEGATION_DEPTH,
    AgentAuditTrail,
    AgentBudgetExceeded,
    AgenticDefenseControlPlane,
    AgentSuspendedError,
    AgentTrustViolation,
    ExecutionBudget,
    UntrustedContentEnvelope,
)
from backend.models import (
    AgenticAuditEntry,
    AgenticInvestigation,
    AgenticMemoryRecord,
    AgenticSuspensionControl,
)
from backend.security_ingest import AnySecurityEvent

GLOBAL_SCOPE = "__global__"


async def set_suspension_state(
    session: AsyncSession,
    *,
    scope_key: str,
    suspended: bool,
    reason: str,
    updated_by: str,
) -> dict[str, Any]:
    """Persist global or per-tenant emergency suspension state across restarts."""
    now = datetime.now(UTC)
    row = await session.get(AgenticSuspensionControl, scope_key)
    if row is None:
        row = AgenticSuspensionControl(
            scope_key=scope_key,
            suspended=suspended,
            reason=reason[:256],
            updated_by=updated_by[:64],
            updated_at=now,
        )
        session.add(row)
    else:
        row.suspended = suspended
        row.reason = reason[:256]
        row.updated_by = updated_by[:64]
        row.updated_at = now
    await session.flush()
    return {
        "scope_key": row.scope_key,
        "suspended": row.suspended,
        "reason": row.reason,
        "updated_by": row.updated_by,
        "updated_at": row.updated_at.isoformat(),
    }


async def assert_not_suspended_durable(session: AsyncSession, tenant_id: str) -> None:
    """Fail closed if either global or tenant-specific suspension is persisted."""
    rows = (
        await session.scalars(
            select(AgenticSuspensionControl).where(
                AgenticSuspensionControl.scope_key.in_([GLOBAL_SCOPE, tenant_id]),
                AgenticSuspensionControl.suspended.is_(True),
            )
        )
    ).all()
    if rows:
        scopes = ",".join(sorted(r.scope_key for r in rows))
        raise AgentSuspendedError(f"ASI08: durable suspension active for scope(s): {scopes}")


async def write_durable_memory(
    session: AsyncSession,
    *,
    tenant_id: str,
    memory_key: str,
    value: dict[str, Any],
    source_agent: str,
    verified: bool,
    quarantined: bool = False,
) -> dict[str, Any]:
    """Persist verified, tenant-scoped memory with cryptographic provenance."""
    if quarantined:
        raise AgentTrustViolation("ASI06: quarantined untrusted content cannot be written to durable memory")
    if not verified:
        raise AgentTrustViolation("ASI06: unverified model output cannot be promoted to durable memory")
    if source_agent not in ALL_ANALYTICAL_AGENT_CONTRACTS:
        raise AgentTrustViolation(f"ASI03: unknown agent identity {source_agent!r}")
    payload_bytes = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    digest = hashlib.sha256(payload_bytes).hexdigest()
    now = datetime.now(UTC)
    rec = AgenticMemoryRecord(
        id=uuid4(),
        tenant_id=tenant_id,
        memory_key=memory_key[:128],
        source_agent=source_agent,
        provenance_sha256=digest,
        verified=True,
        value_payload=dict(value),
        created_at=now,
    )
    session.add(rec)
    await session.flush()
    return {
        "id": str(rec.id),
        "tenant_id": rec.tenant_id,
        "memory_key": rec.memory_key,
        "source_agent": rec.source_agent,
        "provenance_sha256": rec.provenance_sha256,
        "verified": rec.verified,
        "created_at": rec.created_at.isoformat(),
    }


async def read_durable_memory(
    session: AsyncSession,
    *,
    tenant_id: str,
    requesting_tenant: str,
    memory_key: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Read durable agent memory strictly within the requesting tenant's boundary."""
    if tenant_id != requesting_tenant:
        raise AgentTrustViolation("ASI06: cross-tenant durable memory read rejected")
    stmt = (
        select(AgenticMemoryRecord)
        .where(AgenticMemoryRecord.tenant_id == tenant_id)
        .order_by(AgenticMemoryRecord.created_at.desc())
        .limit(max(1, min(limit, 500)))
    )
    if memory_key is not None:
        stmt = stmt.where(AgenticMemoryRecord.memory_key == memory_key)
    rows = (await session.scalars(stmt)).all()
    return [
        {
            "id": str(r.id),
            "tenant_id": r.tenant_id,
            "memory_key": r.memory_key,
            "source_agent": r.source_agent,
            "provenance_sha256": r.provenance_sha256,
            "verified": r.verified,
            "value": r.value_payload,
            "created_at": r.created_at.isoformat(),
        }
        for r in rows
    ]


def _compute_entry_hash(
    *,
    seq: int,
    timestamp_iso: str,
    tenant_id: str,
    agent_role: str,
    action: str,
    status: str,
    detail: dict[str, Any],
    prev_hash: str,
) -> str:
    body = {
        "seq": seq,
        "timestamp": timestamp_iso,
        "tenant": tenant_id,
        "agent_role": agent_role,
        "action": action,
        "status": status,
        "detail": detail,
        "prev_hash": prev_hash,
    }
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


async def run_durable_investigation(
    session: AsyncSession,
    *,
    tenant_id: str,
    idempotency_key: str,
    events: list[AnySecurityEvent],
    until: datetime,
    graph: dict[str, Any] | None = None,
    freshness_report: dict[str, Any] | None = None,
    untrusted_notes: list[UntrustedContentEnvelope] | None = None,
    max_steps: int = 32,
    max_delegation_depth: int = MAX_DELEGATION_DEPTH,
    deadline_seconds: float = 30.0,
    include_extended_agents: bool = False,
) -> dict[str, Any]:
    """Execute and durably persist an idempotent bounded multi-agent investigation."""
    await assert_not_suspended_durable(session, tenant_id)
    if not 1 <= max_delegation_depth <= MAX_DELEGATION_DEPTH:
        raise ValueError("invalid max_delegation_depth")

    existing = await session.scalar(
        select(AgenticInvestigation).where(
            AgenticInvestigation.tenant_id == tenant_id,
            AgenticInvestigation.idempotency_key == idempotency_key,
        )
    )
    if existing is not None:
        if existing.status == "CANCELLED":
            raise AgentSuspendedError("ASI08: durable investigation was previously cancelled")
        if existing.status == "COMPLETED" and existing.result_payload is not None:
            return {
                "investigation_id": str(existing.id),
                "idempotency_key": existing.idempotency_key,
                "status": existing.status,
                "replayed_idempotent": True,
                "audit_head_hash": existing.audit_head_hash,
                "steps_used": existing.steps_used,
                "result": existing.result_payload,
                "effect_authorized": False,
                "promotion_eligible": False,
            }

    now = datetime.now(UTC)
    inv_id = existing.id if existing is not None else uuid4()
    if existing is None:
        inv = AgenticInvestigation(
            id=inv_id,
            tenant_id=tenant_id,
            idempotency_key=idempotency_key,
            status="RUNNING",
            max_steps=max_steps,
            steps_used=0,
            max_delegation_depth=max_delegation_depth,
            deadline_at=now + timedelta(seconds=deadline_seconds),
            audit_head_hash="0" * 64,
            result_payload=None,
            effect_authorized=False,
            promotion_eligible=False,
            created_at=now,
            updated_at=now,
        )
        try:
            async with session.begin_nested():
                session.add(inv)
                await session.flush()
        except IntegrityError:
            raced = await session.scalar(
                select(AgenticInvestigation).where(
                    AgenticInvestigation.tenant_id == tenant_id,
                    AgenticInvestigation.idempotency_key == idempotency_key,
                )
            )
            if raced is None:
                raise
            if raced.status == "CANCELLED":
                raise AgentSuspendedError("ASI08: durable investigation was previously cancelled") from None
            if raced.status == "COMPLETED" and raced.result_payload is not None:
                return {
                    "investigation_id": str(raced.id),
                    "idempotency_key": raced.idempotency_key,
                    "status": raced.status,
                    "replayed_idempotent": True,
                    "audit_head_hash": raced.audit_head_hash,
                    "steps_used": raced.steps_used,
                    "result": raced.result_payload,
                    "effect_authorized": False,
                    "promotion_eligible": False,
                }
            raise AgentSuspendedError("ASI08: concurrent investigation already in progress for idempotency_key") from None
    else:
        inv = existing
        inv.status = "RUNNING"
        inv.updated_at = now
        await session.flush()

    budget = ExecutionBudget(
        max_steps=max_steps,
        max_delegation_depth=max_delegation_depth,
        deadline_seconds=deadline_seconds,
    )
    plane = AgenticDefenseControlPlane()
    audit_trail = AgentAuditTrail()
    try:
        # Use an instance-local AgentAuditTrail (zero global class monkey-patching)
        # so concurrent multi-tenant async investigations never cross-contaminate audit chains.
        result = plane.investigate(
            tenant=tenant_id,
            events=events,
            until=until,
            graph=graph,
            freshness_report=freshness_report,
            untrusted_notes=untrusted_notes,
            budget=budget,
            audit_trail=audit_trail,
            include_extended_agents=include_extended_agents,
            investigation_id=str(inv.id),
        )
    except (AgentBudgetExceeded, AgentSuspendedError, AgentTrustViolation):
        inv.status = "FAILED"
        inv.steps_used = budget.steps_used
        inv.updated_at = datetime.now(UTC)
        await session.flush()
        raise

    audit_entries = list(audit_trail.entries)

    # Persist each hash-chained audit entry cleanly (idempotent if recovering from prior partial run)
    existing_seqs = set(
        (
            await session.scalars(
                select(AgenticAuditEntry.seq).where(AgenticAuditEntry.investigation_id == inv.id)
            )
        ).all()
    )
    for entry in audit_entries:
        if entry["seq"] in existing_seqs:
            continue
        session.add(
            AgenticAuditEntry(
                id=uuid4(),
                tenant_id=tenant_id,
                investigation_id=inv.id,
                seq=entry["seq"],
                agent_role=entry["agent_role"],
                action=entry["action"],
                status=entry["status"],
                detail_payload={**entry["detail"], "_ts": entry["timestamp"]},
                prev_hash=entry["prev_hash"],
                entry_hash=entry["entry_hash"],
                created_at=datetime.fromisoformat(entry["timestamp"]),
            )
        )

    inv.status = "COMPLETED"
    inv.steps_used = budget.steps_used
    inv.audit_head_hash = result["audit_head_hash"]
    inv.result_payload = result
    inv.effect_authorized = False
    inv.promotion_eligible = False
    inv.updated_at = datetime.now(UTC)
    await session.flush()

    return {
        "investigation_id": str(inv.id),
        "idempotency_key": inv.idempotency_key,
        "status": inv.status,
        "replayed_idempotent": False,
        "audit_head_hash": inv.audit_head_hash,
        "steps_used": inv.steps_used,
        "result": result,
        "effect_authorized": False,
        "promotion_eligible": False,
    }


async def cancel_durable_investigation(
    session: AsyncSession,
    *,
    tenant_id: str,
    idempotency_key: str,
    reason: str = "operator_cancelled",
) -> dict[str, Any]:
    """Durably mark an investigation CANCELLED (creates a cancelled tombstone if not yet started)."""
    now = datetime.now(UTC)
    inv = await session.scalar(
        select(AgenticInvestigation).where(
            AgenticInvestigation.tenant_id == tenant_id,
            AgenticInvestigation.idempotency_key == idempotency_key,
        )
    )
    if inv is None:
        inv = AgenticInvestigation(
            id=uuid4(),
            tenant_id=tenant_id,
            idempotency_key=idempotency_key,
            status="CANCELLED",
            max_steps=0,
            steps_used=0,
            max_delegation_depth=1,
            deadline_at=now,
            audit_head_hash="0" * 64,
            result_payload={"cancelled_reason": reason, "effect_authorized": False},
            effect_authorized=False,
            promotion_eligible=False,
            created_at=now,
            updated_at=now,
        )
        session.add(inv)
    elif inv.status != "COMPLETED":
        inv.status = "CANCELLED"
        inv.result_payload = {"cancelled_reason": reason, "effect_authorized": False}
        inv.updated_at = now
    await session.flush()
    return {
        "investigation_id": str(inv.id),
        "tenant_id": inv.tenant_id,
        "idempotency_key": inv.idempotency_key,
        "status": inv.status,
        "effect_authorized": False,
    }


async def verify_durable_audit_chain(
    session: AsyncSession,
    *,
    tenant_id: str,
    investigation_id: UUID,
) -> dict[str, Any]:
    """Independently verify persisted SHA-256 audit chain for a tenant's investigation."""
    inv = await session.scalar(
        select(AgenticInvestigation).where(
            AgenticInvestigation.id == investigation_id,
            AgenticInvestigation.tenant_id == tenant_id,
        )
    )
    if inv is None:
        raise ValueError("investigation not found for tenant")
    entries = (
        await session.scalars(
            select(AgenticAuditEntry)
            .where(
                AgenticAuditEntry.tenant_id == tenant_id,
                AgenticAuditEntry.investigation_id == investigation_id,
            )
            .order_by(AgenticAuditEntry.seq.asc())
        )
    ).all()
    prev = "0" * 64
    valid = True
    for idx, row in enumerate(entries, start=1):
        detail_copy = dict(row.detail_payload)
        ts_iso = str(detail_copy.pop("_ts", row.created_at.isoformat()))
        expected = _compute_entry_hash(
            seq=row.seq,
            timestamp_iso=ts_iso,
            tenant_id=row.tenant_id,
            agent_role=row.agent_role,
            action=row.action,
            status=row.status,
            detail=detail_copy,
            prev_hash=prev,
        )
        if row.seq != idx or row.prev_hash != prev or row.entry_hash != expected:
            valid = False
            break
        prev = expected
    if prev != inv.audit_head_hash:
        valid = False
    return {
        "investigation_id": str(inv.id),
        "tenant_id": inv.tenant_id,
        "status": inv.status,
        "entries_verified": len(entries),
        "audit_chain_valid": valid,
        "audit_head_hash": inv.audit_head_hash,
        "effect_authorized": False,
    }
