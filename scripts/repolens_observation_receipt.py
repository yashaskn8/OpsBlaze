"""Read-only endpoint evidence for the disposable RepoLens runtime qualification."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx


def observe_endpoints(
    get: Callable[[str], httpx.Response], base_url: str, *,
    database_engine: str, process_running: bool | None,
) -> tuple[int | None, int | None, dict[str, Any]]:
    """Read liveness and readiness independently. An absent response is not HTTP 200."""
    if database_engine not in {"postgres", "sqlite"}:
        raise ValueError("qualification requires a known configured database engine")

    def read(path: str) -> httpx.Response | None:
        try:
            return get(f"{base_url.rstrip('/')}/{path}")
        except httpx.TransportError:
            return None

    health, ready = read("health"), read("health/ready")
    runtime: dict[str, Any] = {
        "dependencies": [["backend", database_engine]],
        "health_transport_failed": health is None,
    }
    if process_running is not None:
        runtime["backend_running"] = process_running
    if health is not None:
        try:
            payload = health.json()
        except (ValueError, UnicodeError):
            payload = None
        database = payload.get("database") if isinstance(payload, dict) else None
        if isinstance(database, str) and database in {"connected", "migration_required", "unhealthy"}:
            runtime["database_status"] = database
    return (health.status_code if health is not None else None,
            ready.status_code if ready is not None else None, runtime)


def matches_declared_outcome(result: dict, expected: dict) -> bool:
    """No extra causal candidate is justified just because one candidate matches."""
    return (
        result["incident_detected"] == expected["expected_incident"]
        and result["abstained"] == expected["expected_abstain"]
        and set(result["root_cause_candidates"]) == set(expected["expected_root_candidates"])
    )
