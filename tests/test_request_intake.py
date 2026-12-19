"""Ordinary concurrent request intake, exercised without a network listener."""

import asyncio

import httpx
import pytest
from fastapi import FastAPI, Request

from backend import request_limits


@pytest.mark.asyncio
async def test_body_intake_backpressures_writes_but_keeps_reads_available(monkeypatch):
    monkeypatch.setattr(request_limits, "MAX_CONCURRENT_BODY_READS", 1, raising=False)
    app = FastAPI()
    app.add_middleware(request_limits.RequestBodyLimit)
    receiving = asyncio.Event()
    resume = asyncio.Event()
    handled = []

    @app.get("/status")
    async def status():
        return {"status": "ok"}

    @app.post("/intake")
    async def intake(request: Request):
        body = (await request.body()).decode()
        handled.append(body)
        return {"body": body}

    async def ordinary_stream():
        yield b"first"
        receiving.set()
        await resume.wait()
        yield b"-body"

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        first = asyncio.create_task(client.post("/intake", content=ordinary_stream()))
        try:
            await asyncio.wait_for(receiving.wait(), 2)
            read, extra = await asyncio.wait_for(
                asyncio.gather(client.get("/status"), client.post("/intake", content=b"second")), 2,
            )
            assert read.json() == {"status": "ok"}
            assert extra.status_code == 503
            assert extra.headers["Retry-After"] == "1"
            assert extra.json()["code"] == "REQUEST_INTAKE_BUSY"
            assert handled == []
        finally:
            resume.set()
            completed = await asyncio.wait_for(first, 2)
        assert completed.json() == {"body": "first-body"}
        retry = await client.post("/intake", content=b"second")
        assert retry.json() == {"body": "second"}
        assert handled == ["first-body", "second"]


@pytest.mark.asyncio
async def test_body_intake_releases_slot_when_request_is_cancelled(monkeypatch):
    monkeypatch.setattr(request_limits, "MAX_CONCURRENT_BODY_READS", 1, raising=False)
    app = FastAPI()
    app.add_middleware(request_limits.RequestBodyLimit)
    receiving = asyncio.Event()

    @app.post("/intake")
    async def intake(request: Request):
        return {"bytes": len(await request.body())}

    async def ordinary_stream():
        yield b"part"
        receiving.set()
        await asyncio.Event().wait()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        first = asyncio.create_task(client.post("/intake", content=ordinary_stream()))
        try:
            await asyncio.wait_for(receiving.wait(), 2)
        finally:
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
        recovered = await client.post("/intake", content=b"ok")
        assert recovered.json() == {"bytes": 2}
