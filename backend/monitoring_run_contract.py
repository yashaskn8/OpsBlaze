"""Read-only monitoring workflow request and retry contract."""

from uuid import UUID

from backend.monitoring_binding import DIGEST, require_observation_config
from backend.monitoring_projection import identifier, snapshot_digest


def validate_request(request):
    if not isinstance(request, dict) or set(request) != {"run_id", "tenant", "source", "config_sha256"}:
        raise ValueError("invalid monitoring request")
    run_id = request["run_id"]
    if not isinstance(run_id, str) or str(UUID(run_id)) != run_id:
        raise ValueError("canonical run UUID required")
    identifier(request["tenant"])
    identifier(request["source"])
    pin = request["config_sha256"]
    if not isinstance(pin, str) or not DIGEST.fullmatch(pin):
        raise ValueError("invalid configuration digest")


def result_for(request, pin):
    if not isinstance(pin, str) or not DIGEST.fullmatch(pin):
        raise ValueError("invalid observation digest")
    return {"run_id": request["run_id"], "snapshot_sha256": pin,
            "scope": "READ_ONLY_MONITORING_RUN", "promotion_eligible": False}


async def execute_run(request, *, authorize, lookup, collect, review, persist):
    """Retry returns prior committed result; no model or recovery side effects."""
    validate_request(request)
    await authorize(request)
    previous = await lookup(request)
    if previous is not None:
        return result_for(request, previous)
    observation = await collect(request)
    require_observation_config(observation, request["config_sha256"])
    pin = snapshot_digest(observation)
    await authorize(request)
    cycle = await review(observation, request)
    if snapshot_digest(observation) != pin or cycle.get("snapshot_sha256") != pin:
        raise ValueError("review identity mismatch")
    # The store serializes competing commits and returns the winner's digest.
    committed = await persist(request, observation, cycle)
    return result_for(request, committed)
