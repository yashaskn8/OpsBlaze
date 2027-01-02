"""Streaming, size- and deadline-bounded read-only JSON collection (no redirects, no env proxies)."""

from __future__ import annotations

import asyncio
import ssl
import sys
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import httpx

from backend.strict_json import strict_json_loads

MAX_HTTP_BYTES = 4096
MAX_CLOCK_SKEW_SECONDS = 30
_TLS: ssl.SSLContext | None = None
_TLS_LOCK = threading.Lock()


def _load_tls() -> ssl.SSLContext:
    """Only the default CA trust configuration is shared. No client or request state."""
    global _TLS
    with _TLS_LOCK:
        if _TLS is None:
            _TLS = httpx.create_ssl_context(trust_env=False)
        return _TLS


@dataclass(frozen=True)
class BoundedResponse:
    """Outcome of one bounded GET. `body` is set only for a complete, valid JSON object."""

    status_code: int | None
    body: dict[str, Any] | None
    error: str | None  # None | SETUP | TRANSPORT | TIMEOUT | OVERSIZED | MALFORMED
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
    if type(max_bytes) is not int or not 1 <= max_bytes <= MAX_HTTP_BYTES:
        raise ValueError("invalid probe body budget")
    if type(timeout_s) not in (int, float) or not 0 < timeout_s <= sys.float_info.max:
        raise ValueError("invalid probe deadline")
    status: int | None = None
    stage: Literal["transport_setup", "headers", "body", "cleanup"] = "transport_setup"
    try:
        async with asyncio.timeout(timeout_s):
            # Certificate loading is synchronous. Keep it inside the deadline
            # and off the event loop even on first use.
            tls = _TLS or await asyncio.to_thread(_load_tls)
            async with httpx.AsyncClient(
                follow_redirects=False, trust_env=False, timeout=timeout_s, verify=tls,
                limits=httpx.Limits(max_connections=1, max_keepalive_connections=0),
            ) as client:
                stage = "headers"
                async with client.stream(
                    "GET", url, headers={"Accept": "application/json", "Accept-Encoding": "identity"},
                ) as resp:
                    status = resp.status_code
                    stage = "body"
                    declared = resp.headers.get("content-length", "")
                    if declared and (not declared.isascii() or not declared.isdecimal()):
                        stage = "cleanup"
                        return BoundedResponse(status, None, "MALFORMED")
                    size = declared.lstrip("0") or "0"
                    if len(size) > len(str(max_bytes)) or int(size) > max_bytes:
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
    except OSError:
        if stage == "transport_setup":
            return BoundedResponse(None, None, "SETUP")
        return BoundedResponse(status, None, "TRANSPORT")
    except httpx.HTTPError:
        # Includes incomplete bodies (RemoteProtocolError) and connection failures.
        return BoundedResponse(status, None, "TRANSPORT")
    try:
        parsed = strict_json_loads(buf.decode("utf-8"))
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
        ts = datetime.fromisoformat(value)
    except ValueError:
        return None, "INVALID_TIMESTAMP"
    if ts.tzinfo is None or ts.utcoffset() is None:
        return None, "INVALID_TIMESTAMP"
    try:
        ts = ts.astimezone(UTC)
    except OverflowError:
        return None, "INVALID_TIMESTAMP"
    if ts - collected_at > timedelta(seconds=max_skew_seconds):
        return None, "CLOCK_SKEW"
    return min(ts, collected_at), None
