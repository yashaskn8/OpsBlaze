"""Read-only simulator qualification shared by lab runs and effect dispatch."""

import hashlib
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.adapters.simulator import utc
from backend.models import AdapterConformanceRun

SUITE_VERSION = "simulator-conformance-v6"
RETENTION_SECONDS = 3600
REQUIRED_SCENARIOS = frozenset({
    "first-apply", "duplicate-apply", "effect-status", "stale-fence",
    "version-cas", "lost-ack-lookup", "expired-lease", "missing-effect",
    "effect-identity-binding", "status-store-outage", "status-store-recovered",
    "oracle-outage", "oracle-recovered", "retention-gap",
    "retention-recovered", "external-version-edit", "permit-version-binding",
    "retention-horizon-contract",
})


def complete_report(results: object) -> bool:
    """Only the complete, strictly typed qualification roster grants eligibility."""
    if type(results) is not list or len(results) != len(REQUIRED_SCENARIOS):
        return False
    seen: set[str] = set()
    for row in results:
        if type(row) is not dict or row.get("passed") is not True:
            return False
        name = row.get("scenario")
        if type(name) is not str or name not in REQUIRED_SCENARIOS or name in seen:
            return False
        seen.add(name)
    return seen == REQUIRED_SCENARIOS


@lru_cache(maxsize=4)
def _simulator_digest_for_stat(path_str: str, mtime_ns: int, size: int) -> str:
    return hashlib.sha256(Path(path_str).read_bytes()).hexdigest()


def simulator_digest() -> str:
    sim_path = Path(__file__).with_name("simulator.py")
    stat = sim_path.stat()
    return _simulator_digest_for_stat(str(sim_path), stat.st_mtime_ns, stat.st_size)


async def current_simulator_is_conformant(
    session: AsyncSession,
) -> bool:
    """Check current local code digest and recent passing test evidence."""
    # UUID order does not establish chronology among equal clock receipts.
    # Inspect the entire latest timestamp cohort in one query. A conflicting
    # or incomplete bounded cohort is not current qualification.
    max_tied = 64
    adapter = "simulator-v1"
    latest = (
        select(func.max(AdapterConformanceRun.created_at))
        .where(AdapterConformanceRun.adapter_id == adapter)
        .correlate(None)
        .scalar_subquery()
    )
    runs = (await session.scalars(
        select(AdapterConformanceRun)
        .where(AdapterConformanceRun.adapter_id == adapter,
               AdapterConformanceRun.created_at == latest)
        .order_by(AdapterConformanceRun.id)
        .limit(max_tied + 1)
    )).all()
    if not runs or len(runs) > max_tied:
        return False
    now = datetime.now(UTC)
    digest = simulator_digest()
    return all(
        run.state == "LAB_PASS"
        and run.code_digest == digest
        and run.suite_version == SUITE_VERSION
        and run.retention_seconds >= RETENTION_SECONDS
        and timedelta(0) <= now - utc(run.created_at) <= timedelta(days=7)
        and complete_report(run.results)
        for run in runs
    )
