"""Mount the optional A2A JSON-RPC interface ahead of the workspace routes."""
import hashlib
import re
import secrets
from functools import lru_cache
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request

from backend.auth import TENANT_PATTERN
from backend.settings import get_settings

TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def configuration():
    settings = get_settings()
    if not settings.a2a_enabled or settings.environment != "development":
        raise HTTPException(404)
    url = urlsplit(settings.a2a_url)
    peers = settings.a2a_peer_sha256
    if (url.scheme not in {"http", "https"} or not url.hostname or url.path != "/a2a"
            or url.username is not None or url.password is not None or url.query or url.fragment
            or (url.scheme == "http" and url.hostname not in {"127.0.0.1", "localhost", "::1"})
            or not 1 <= len(peers) <= 32 or len(set(peers.values())) != len(peers)
            or any(not TENANT_PATTERN.fullmatch(tenant) or not DIGEST.fullmatch(pin) for tenant, pin in peers.items())
            or not re.fullmatch(r"[0-9a-f]{40}", settings.a2a_revision)):
        raise HTTPException(503, "A2A peer configuration unavailable")
    return settings


def authorize(request, peers):
    prefix, _, token = request.headers.get("authorization", "").partition(" ")
    if prefix.lower() == "bearer" and TOKEN.fullmatch(token):
        owner = hashlib.sha256(token.encode()).hexdigest()
        for tenant, pin in peers.items():
            if secrets.compare_digest(owner, pin):
                if request.headers.get("x-tenant-id", tenant) != tenant:
                    raise HTTPException(403, "A2A tenant mismatch")
                return tenant, owner
    raise HTTPException(401, "A2A peer credential required", headers={"WWW-Authenticate": "Bearer"})


@lru_cache(maxsize=1)
def protocol():
    from backend.a2a_protocol import card_document, dispatch

    return card_document, dispatch


async def agent_card():
    settings = configuration()
    from starlette.responses import JSONResponse

    card, _ = protocol()
    return JSONResponse(card(settings), headers={"Cache-Control": "no-store"})


async def endpoint(request: Request):
    settings = configuration()
    request.state.a2a_peer = authorize(request, settings.a2a_peer_sha256)
    _, dispatch = protocol()
    response = await dispatch(request, settings)
    response.headers["Cache-Control"] = "no-store"
    return response


def register_a2a_routes(app: FastAPI):
    app.add_api_route("/.well-known/agent-card.json", agent_card, methods=["GET"], include_in_schema=False)
    app.add_api_route("/a2a", endpoint, methods=["POST"], include_in_schema=False)
