"""Bound write request bodies before JSON validation or durable work."""

import asyncio

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_REQUEST_BYTES = 64 * 1024
BODY_TIMEOUT_SECONDS = 10
MAX_BODY_FRAMES = 1024


class RequestBodyLimit:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in {"POST", "PUT", "PATCH", "DELETE"}:
            await self.app(scope, receive, send)
            return

        too_large = JSONResponse({"detail": "Request body exceeds 64 KiB", "code": "REQUEST_TOO_LARGE"}, 413)
        invalid = JSONResponse({"detail": "Invalid request framing", "code": "INVALID_LENGTH"}, 400)
        headers = Headers(scope=scope)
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
        body = bytearray()
        try:
            async with asyncio.timeout(BODY_TIMEOUT_SECONDS):
                for _ in range(MAX_BODY_FRAMES):
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    if message["type"] != "http.request":
                        await invalid(scope, receive, send)
                        return
                    chunk = message.get("body", b"")
                    if len(body) + len(chunk) > MAX_REQUEST_BYTES:
                        await too_large(scope, receive, send)
                        return
                    body.extend(chunk)
                    if declared is not None and len(body) > declared:
                        await invalid(scope, receive, send)
                        return
                    if not message.get("more_body", False):
                        break
                else:
                    await invalid(scope, receive, send)
                    return
        except TimeoutError:
            await JSONResponse({"detail": "Request body deadline exceeded", "code": "BODY_TIMEOUT"}, 408)(scope, receive, send)
            return
        if declared is not None and len(body) != declared:
            await invalid(scope, receive, send)
            return

        delivered = False

        async def bounded_receive() -> Message:
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, bounded_receive, send)
