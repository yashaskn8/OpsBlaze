"""Offline wire contract for the optional AI extra. Run explicitly in python-quality."""

import json
from hashlib import sha256

import httpx
import pytest
from openai import AsyncOpenAI

from backend.investigator.advisory_protocol import (
    TOOLS_V2,
    advisory_request_digest,
    decode_advice,
    request_advice,
)


def call(name="request_version", arguments="{}", status="completed"):
    return {"type": "function_call", "id": "fc_fixture", "call_id": "call_fixture",
            "name": name, "arguments": arguments, "status": status}


@pytest.mark.parametrize(("status", "items", "expected"), [
    ("completed", [call()], "simulator.version"),
    ("completed", [call("abstain")], "ABSTAIN"),
    ("completed", [{"type": "reasoning", "id": "rs_fixture", "summary": []}, call()], "simulator.version"),
    ("incomplete", [call()], None),
    ("completed", [call(status="in_progress")], None),
    ("completed", [call("unknown")], None),
    ("completed", [call(arguments='{"target":"other"}')], None),
    ("completed", [call(arguments="null")], None),
    ("completed", [call(arguments="[")], None),
    ("completed", [], None),
    ("completed", [call(), call("abstain")], None),
    ("completed", [{"type": "message", "id": "msg_fixture", "role": "assistant",
                    "status": "completed", "content": [{"type": "refusal", "refusal": "declined"}]},
                   call()], None),
])
async def test_sdk_wire_contract(status, items, expected):
    requests = []

    def respond(request):
        requests.append(request.url.path)
        data = json.loads(request.content)
        assert request.method == "POST" and data["model"] == "fixture-model"
        assert data["store"] is False and data["parallel_tool_calls"] is False
        assert data["input"] == "Fresh simulator health observation: healthy=false."
        assert {tool["name"] for tool in data["tools"]} == {"request_version", "abstain"}
        contract = {key: value for key, value in data.items() if key != "model"}
        encoded = json.dumps(contract, sort_keys=True, separators=(",", ":")).encode()
        assert sha256(encoded).hexdigest() == advisory_request_digest(TOOLS_V2)
        return httpx.Response(200, json={
            "id": "resp_fixture", "object": "response", "created_at": 0,
            "status": status, "model": data["model"], "output": items,
            "usage": {"input_tokens": 20, "output_tokens": 3, "total_tokens": 23,
                      "input_tokens_details": {"cached_tokens": 0},
                      "output_tokens_details": {"reasoning_tokens": 0}},
        })

    async with AsyncOpenAI(
        api_key="unused", base_url="https://fixture.invalid/v1", max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    ) as provider:
        response = await request_advice(provider, "fixture-model", TOOLS_V2)
    assert requests == ["/v1/responses"] and response.usage.total_tokens == 23
    if expected is None:
        with pytest.raises(ValueError):
            decode_advice(response, TOOLS_V2)
    else:
        assert decode_advice(response, TOOLS_V2).next_probe == expected
