"""Streaming, size- and deadline-bounded read-only JSON collection (no redirects, no env proxies)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import httpx

MAX_HTTP_BYTES = 4096
MAX_CLOCK_SKEW_SECONDS = 30


@dataclass(frozen=True)
class BoundedResponse:
    """Outcome of one bounded GET. `body` is set only for a complete, valid JSON object."""

    status_code: int | None
    body: dict[str, Any] | None
    error: str | None  # None | TRANSPORT | TIMEOUT | OVERSIZED | MALFORMED
    timeout_stage: Literal["transport_setup", "headers", "body", "cleanup"] | None = None


async def fetch_bounded_json(
    url: str, *, timeout_s: float = 2.0, max_bytes: int = MAX_HTTP_BYTES,
) -> BoundedResponse:
    """GET `url`, reading at most `max_bytes` of decoded content within one total deadline.

    Only identity-encoded bodies are accepted, matching the requested encoding.

    Oversized, incomplete, non-JSON or non-object bodies are reported explicitly instead of
    being truncated into an apparently valid prefix. The connection is closed on every exit
    path (success, oversize, timeout, transport error, cancellation).
    """
    status: int | None = None
    stage: Literal["transport_setup", "headers", "body", "cleanup"] = "transport_setup"
    try:
        async with asyncio.timeout(timeout_s):
            async with httpx.AsyncClient(
                follow_redirects=False, trust_env=False, timeout=timeout_s,
                limits=httpx.Limits(max_connections=1, max_keepalive_connections=0),
            ) as client:
                stage = "headers"
                async with client.stream(
                    "GET", url, headers={"Accept": "application/json", "Accept-Encoding": "identity"},
                ) as resp:
                    status = resp.status_code
                    stage = "body"
                    declared = resp.headers.get("content-length", "")
                    if declared.isdigit() and int(declared) > max_bytes:
                        stage = "cleanup"
                        return BoundedResponse(status, None, "OVERSIZED")
                    # Do not decompress unsolicited encodings: HTTPX's
                    # decoded chunk size does not bound decoder allocation.
                    if resp.headers.get("content-encoding", "identity").strip().lower() != "identity":
                        stage = "cleanup"
                        return BoundedResponse(status, None, "MALFORMED")
                    buf = bytearray()
                    async for chunk in resp.aiter_raw():
                        if len(chunk) > max_bytes - len(buf):
                            stage = "cleanup"
                            return BoundedResponse(status, None, "OVERSIZED")
                        buf.extend(chunk)
                    stage = "cleanup"
    except (TimeoutError, httpx.TimeoutException):
        return BoundedResponse(status, None, "TIMEOUT", stage)
    except httpx.HTTPError:
        # Includes incomplete bodies (RemoteProtocolError) and connection failures.
        return BoundedResponse(status, None, "TRANSPORT")
    try:
        parsed = json.loads(bytes(buf).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return BoundedResponse(status, None, "MALFORMED")
    if not isinstance(parsed, dict):
        return BoundedResponse(status, None, "MALFORMED")
    return BoundedResponse(status, parsed, None)


def parse_source_timestamp(
    value: object, *, collected_at: datetime, max_skew_seconds: int = MAX_CLOCK_SKEW_SECONDS,
) -> tuple[datetime | None, str | None]:
    """Validate a source-reported observation time.

    Returns (timestamp, None) or (None, reason). Timestamps must be timezone-aware ISO-8601 and
    may not lie in the future beyond the permitted clock skew. Within the skew they are clamped
    to the collection time so a source cannot appear fresher than the moment it was read.
    """
    if not isinstance(value, str) or not 1 <= len(value) <= 40:
        return None, "INVALID_TIMESTAMP"
    try:
        ts = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None, "INVALID_TIMESTAMP"
    if ts.tzinfo is None or ts.utcoffset() is None:
        return None, "INVALID_TIMESTAMP"
    ts = ts.astimezone(UTC)
    if ts > collected_at + timedelta(seconds=max_skew_seconds):
        return None, "CLOCK_SKEW"
    return min(ts, collected_at), None
