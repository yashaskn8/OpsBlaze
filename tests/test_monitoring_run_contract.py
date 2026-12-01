import asyncio
from uuid import uuid4

import pytest

from backend.monitoring_projection import snapshot_digest
from backend.monitoring_run_contract import execute_run, validate_request


def request():
    return {"run_id": str(uuid4()), "tenant": "tenant", "source": "monitor", "config_sha256": "a" * 64}


@pytest.mark.parametrize("change", [{"run_id": "bad"}, {"run_id": True}, {"tenant": "../x"},
                                     {"source": ""}, {"config_sha256": "bad"}, {"model": "x"}])
def test_invalid_request(change):
    with pytest.raises(ValueError):
        validate_request({**request(), **change})


def exercise(mode):
    req = request()
    events = []
    observation = {"service_evidence": {"config_sha256": req["config_sha256"]}}
    pin = snapshot_digest(observation)

    async def authorize(_req):
        events.append("authorize")
        if mode == "revoked" and events.count("authorize") == 2:
            raise ValueError("revoked")

    async def lookup(_req):
        events.append("lookup")
        return pin if mode == "retry" else None

    async def collect(_req):
        events.append("collect")
        if mode == "wrong_config":
            observation["service_evidence"]["config_sha256"] = "b" * 64
        return observation

    async def review(obs, _req):
        events.append("review")
        if mode == "mutated":
            obs["changed"] = True
        return {"snapshot_sha256": "0" * 64 if mode == "wrong_review" else pin}

    async def persist(_req, _obs, _cycle):
        events.append("persist")
        if mode == "store_failed":
            raise OSError("unavailable")
        return "c" * 64 if mode == "competing_commit" else pin

    call = execute_run(req, authorize=authorize, lookup=lookup, collect=collect, review=review, persist=persist)
    return call, events, pin


@pytest.mark.parametrize("mode", ["fresh", "retry", "competing_commit"])
def test_run_commit_and_retry(mode):
    call, events, pin = exercise(mode)
    result = asyncio.run(call)
    assert result["promotion_eligible"] is False
    assert result["snapshot_sha256"] == ("c" * 64 if mode == "competing_commit" else pin)
    assert events == (["authorize", "lookup"] if mode == "retry" else
                      ["authorize", "lookup", "collect", "authorize", "review", "persist"])


@pytest.mark.parametrize("mode,exc,events", [
    ("revoked", ValueError, ["authorize", "lookup", "collect", "authorize"]),
    ("wrong_config", ValueError, ["authorize", "lookup", "collect"]),
    ("wrong_review", ValueError, ["authorize", "lookup", "collect", "authorize", "review"]),
    ("mutated", ValueError, ["authorize", "lookup", "collect", "authorize", "review"]),
    ("store_failed", OSError, ["authorize", "lookup", "collect", "authorize", "review", "persist"]),
])
def test_fail_closed(mode, exc, events):
    call, recorded, _ = exercise(mode)
    with pytest.raises(exc):
        asyncio.run(call)
    assert recorded == events
