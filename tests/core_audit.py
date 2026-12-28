"""Verify the complete Core-12 roster and the separate collective review receipt."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.agentic_contracts import CORE_12_AGENT_CONTRACTS
from backend.models import AgenticAuditEntry


async def assert_core_audit(session: AsyncSession, audit: dict) -> None:
    rows = (await session.execute(
        select(AgenticAuditEntry.agent_role, AgenticAuditEntry.action).where(
            AgenticAuditEntry.investigation_id == UUID(audit["investigation_id"]),
            AgenticAuditEntry.tenant_id == audit["tenant_id"],
        )
    )).all()
    assert len(rows) == audit["entries_verified"] == 13
    assert rows.count(("control_plane", "collective_review")) == 1
    analytical = [(role, action) for role, action in rows if role != "control_plane"]
    assert len(analytical) == len(CORE_12_AGENT_CONTRACTS) == 12
    assert {role for role, _ in analytical} == CORE_12_AGENT_CONTRACTS.keys()
    for role, action in analytical:
        assert action in CORE_12_AGENT_CONTRACTS[role].allowed_tools
