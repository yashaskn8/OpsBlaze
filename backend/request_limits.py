"""Validate identity headers and bound request bodies before application work."""

import asyncio

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_REQUEST_BYTES = 64 * 1024
BODY_TIMEOUT_SECONDS = 10
MAX_BODY_FRAMES = 1024
MAX_CONCURRENT_BODY_READS = 32
IDENTITY_HEADER_LIMITS = {
    "authorization": 8200,
    "x-opsblaze-token": 8192,
    "x-opsblaze-reviewer-token": 8192,
    "x-tenant-id": 64,
}
SINGLE_VALUE_HEADERS = ("idempotency-key", "if-match")


def valid_identity_headers(headers: Headers) -> bool:
    for name, limit in IDENTITY_HEADER_LIMITS.items():
        values = headers.getlist(name)
        if len(values) > 1:
            return False
        if values:
            value = values[0]
            if (not 1 <= len(value) <= limit or not value.isascii()
                    or any(not 32 <= ord(char) <= 126 for char in value)):
                return False
    return all(len(headers.getlist(name)) <= 1 for name in SINGLE_VALUE_HEADERS)


class RequestBodyLimit:
    def __init__(self, app: ASGIApp):
        self.app = app
        self._active_body_reads = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        if not valid_identity_headers(headers):
            await JSONResponse({"detail": "Invalid request headers", "code": "INVALID_HEADERS"}, 400)(scope, receive, send)
            return
        if scope["method"] not in {"POST", "PUT", "PATCH", "DELETE"}:
            await self.app(scope, receive, send)
            return

        too_large = JSONResponse({"detail": "Request body exceeds 64 KiB", "code": "REQUEST_TOO_LARGE"}, 413)
        invalid = JSONResponse({"detail": "Invalid request framing", "code": "INVALID_LENGTH"}, 400)
        lengths = headers.getlist("content-length")
        declared = None
        if lengths:
            if (len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal()
                    or headers.getlist("transfer-encoding")):
                await invalid(scope, receive, send)
                return
            digits = lengths[0].lstrip("0") or "0"
            if len(digits) > len(str(MAX_REQUEST_BYTES)) or int(digits) > MAX_REQUEST_BYTES:
                await too_large(scope, receive, send)
                return
            declared = int(digits)
        # No await between the check and reservation. ASGI requests on this
        # worker share an event loop; excess intake does not wait for a slot.
        if self._active_body_reads >= MAX_CONCURRENT_BODY_READS:
            await JSONResponse(
                {"detail": "Request intake is busy", "code": "REQUEST_INTAKE_BUSY"},
                503,
                headers={"Retry-After": "1"},
            )(scope, receive, send)
            return
        self._active_body_reads += 1
        try:
            body = await self._read_body(scope, receive, send, declared, invalid, too_large)
        finally:
            self._active_body_reads -= 1
        if body is None:
            return

        delivered = False

        async def bounded_receive() -> Message:
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, bounded_receive, send)

    async def _read_body(
        self, scope: Scope, receive: Receive, send: Send, declared: int | None,
        invalid: JSONResponse, too_large: JSONResponse,
    ) -> bytes | None:
        body = bytearray()
        try:
            async with asyncio.timeout(BODY_TIMEOUT_SECONDS):
                for _ in range(MAX_BODY_FRAMES):
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return None
                    if message["type"] != "http.request":
                        await invalid(scope, receive, send)
                        return None
                    chunk = message.get("body", b"")
                    if len(body) + len(chunk) > MAX_REQUEST_BYTES:
                        await too_large(scope, receive, send)
                        return None
                    body.extend(chunk)
                    if declared is not None and len(body) > declared:
                        await invalid(scope, receive, send)
                        return None
                    if not message.get("more_body", False):
                        break
                else:
                    await invalid(scope, receive, send)
                    return None
        except TimeoutError:
            await JSONResponse({"detail": "Request body deadline exceeded", "code": "BODY_TIMEOUT"}, 408)(scope, receive, send)
            return None
        if declared is not None and len(body) != declared:
            await invalid(scope, receive, send)
            return None
        return bytes(body)
