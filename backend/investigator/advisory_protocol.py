"""Provider wire contracts pinned by the router. Neither protocol executes a tool."""

import json
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel, ConfigDict

from backend.settings import require_external_inference

STRUCTURED_V1 = "advisory-readonly-v1"
TOOLS_V2 = "advisory-tools-v2"
MAX_OUTPUT_TOKENS = 128


class ReadOnlyAdvice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    next_probe: Literal["simulator.version", "ABSTAIN"]
    reason_code: Literal["NEED_VERSION", "INSUFFICIENT_EVIDENCE"]


def _request_options(revision: str) -> dict:
    limits = {"max_output_tokens": MAX_OUTPUT_TOKENS, "store": False}
    if revision == STRUCTURED_V1:
        return {
            **limits,
            "input": [
                {"role": "system", "content": (
                    "Choose only a read-only simulator version observation "
                    "or abstain. Never propose code, credentials, URLs, "
                    "mutating actions, or permissions. Return the typed schema."
                )},
                {"role": "user", "content": (
                    "The local simulator health probe returned healthy=false. "
                    "The only allowed follow-up is simulator.version. "
                    "If insufficient evidence, abstain."
                )},
            ],
            "text_format": ReadOnlyAdvice.model_json_schema(),
        }
    if revision != TOOLS_V2:
        raise ValueError("unknown advisory protocol")
    return {
        **limits,
        "instructions": "Choose one read-only next step. Abstain if evidence is insufficient.",
        "input": "Fresh simulator health observation: healthy=false.",
        "tools": [
            {"type": "function", "name": name, "description": description, "strict": True,
             "parameters": {"type": "object", "properties": {}, "required": [],
                            "additionalProperties": False}}
            for name, description in (
                ("request_version", "Request the current simulator version for human review."),
                ("abstain", "Stop the investigation and ask for human review."),
            )
        ],
        "tool_choice": "required", "parallel_tool_calls": False,
    }


def advisory_request_digest(revision: str) -> str:
    """Fingerprint the app-owned prompt, schema and decoding options."""
    encoded = json.dumps(_request_options(revision), sort_keys=True, separators=(",", ":")).encode()
    return sha256(encoded).hexdigest()


async def request_advice(client, model: str, revision: str):
    require_external_inference()
    options = _request_options(revision)
    if revision == STRUCTURED_V1:
        options["text_format"] = ReadOnlyAdvice
        return await client.responses.parse(model=model, **options)
    return await client.responses.create(model=model, **options)


def decode_advice(response, revision: str) -> ReadOnlyAdvice:
    if response.status != "completed":
        raise ValueError("incomplete advisory response")
    if revision == STRUCTURED_V1:
        advice = ReadOnlyAdvice.model_validate(response.output_parsed)
        if (advice.next_probe == "ABSTAIN") != (advice.reason_code == "INSUFFICIENT_EVIDENCE"):
            raise ValueError("inconsistent advisory choice")
        return advice
    if revision != TOOLS_V2:
        raise ValueError("unknown advisory protocol")
    # Reasoning items carry no instruction. A refusal, message, or second call
    # makes the proposed action ambiguous, even if another item looks valid.
    actions = [item for item in response.output if item.type != "reasoning"]
    if len(actions) != 1 or actions[0].type != "function_call":
        raise ValueError("expected one function call")
    call = actions[0]
    if call.status not in (None, "completed") or json.loads(call.arguments) != {}:
        raise ValueError("invalid function arguments or status")
    if call.name == "request_version":
        return ReadOnlyAdvice(next_probe="simulator.version", reason_code="NEED_VERSION")
    if call.name == "abstain":
        return ReadOnlyAdvice(next_probe="ABSTAIN", reason_code="INSUFFICIENT_EVIDENCE")
    raise ValueError("unknown function")
