"""Read-only reconciliation of one tenant's advisory reservations for one minute."""

import argparse
import asyncio
from datetime import UTC, datetime
import json
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_session_maker
from backend.models import ModelAdvisory

MAX_OBSERVATIONS = 1000


def _counter(response: object, key: str) -> int | None:
    value = response.get(key) if isinstance(response, dict) else None
    return value if type(value) is int and 0 <= value <= 2**31 - 1 else None


async def read_incident_usage(session: AsyncSession, tenant_id: str, incident_id: UUID) -> dict | None:
    record = (await session.execute(select(
        ModelAdvisory.state, ModelAdvisory.tokens_reserved, ModelAdvisory.response_metadata,
    ).where(ModelAdvisory.tenant_id == tenant_id, ModelAdvisory.incident_id == incident_id,
            ModelAdvisory.tokens_reserved > 0))).one_or_none()
    if record is None:
        return None
    return {
        "state": record.state if record.state in {"RESERVED", "COMPLETE", "FAILED"} else "UNKNOWN",
        "reserved_tokens": record.tokens_reserved,
        "reported_tokens": _counter(record.response_metadata, "reported_total_tokens"),
        "latency_ms": _counter(record.response_metadata, "latency_ms"),
    }


async def reconcile_window(session: AsyncSession, tenant_id: str, window: datetime) -> dict:
    if not tenant_id.strip() or len(tenant_id) > 64:
        raise ValueError("expected a tenant identifier with 1–64 characters")
    if window.utcoffset() is None or window.second or window.microsecond:
        raise ValueError("expected a timezone-aware timestamp at an aligned minute")
    window = window.astimezone(UTC)
    async with asyncio.timeout(5):
        rows = (await session.execute(
            select(ModelAdvisory.incident_id, ModelAdvisory.tokens_reserved, ModelAdvisory.response_metadata)
            .where(ModelAdvisory.tenant_id == tenant_id,
                   ModelAdvisory.budget_window_start == window, ModelAdvisory.tokens_reserved > 0)
            .order_by(ModelAdvisory.incident_id).limit(MAX_OBSERVATIONS + 1)
        )).all()
    if len(rows) > MAX_OBSERVATIONS:
        raise ValueError("the minute exceeds the supported reconciliation sample limit")

    observations = []
    for incident_id, reserved, response in rows:
        reported = _counter(response, "reported_total_tokens")
        observations.append({
            "incident_id": str(incident_id), "reserved_tokens": reserved,
            "reported_tokens": reported, "delta_tokens": None if reported is None else reported - reserved,
        })
    known = [item for item in observations if item["reported_tokens"] is not None]
    return {
        "window_start": window.isoformat(), "attempts": len(observations),
        "reserved_tokens": sum(item["reserved_tokens"] for item in observations),
        "reported_tokens": sum(item["reported_tokens"] for item in known) if known else None,
        "known_token_variance": sum(item["delta_tokens"] for item in known) if known else None,
        "unknown_usage": len(observations) - len(known),
        "positive_variance_attempts": sum(item["delta_tokens"] > 0 for item in known),
        "observations": observations,
    }


async def _report(tenant: str, window: datetime) -> dict:
    sessions = get_session_maker()
    async with sessions() as session:
        return await reconcile_window(session, tenant, window)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--minute", required=True, help="timezone-aware ISO 8601 start of minute")
    args = parser.parse_args()
    try:
        window = datetime.fromisoformat(args.minute)
        report = asyncio.run(_report(args.tenant, window))
    except ValueError as exc:
        parser.error(str(exc))
    except (TimeoutError, SQLAlchemyError):
        parser.exit(1, "Advisory usage report could not read the store.\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
