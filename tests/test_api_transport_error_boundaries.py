"""Local, read-only tests of HTTP diagnostics and request-intake framing."""

import asyncio
import json

import httpx
import pytest
from fastapi.exceptions import RequestValidationError
from starlette.requests import Request
from starlette.responses import Response

from backend import api, request_limits
from backend.auth import local_operator, local_tenant
from backend.database import get_session


@pytest.fixture
def fixture_api(monkeypatch):
    # ASGI only: no live server, credentials, database or admission side effect.
    overrides = dict(api.app.dependency_overrides)
    monkeypatch.setitem(api.app.dependency_overrides, local_tenant, lambda: "fixture")
    monkeypatch.setitem(api.app.dependency_overrides, local_operator, lambda: "fixture")
    monkeypatch.setitem(api.app.dependency_overrides, get_session, lambda: object())

    async def forbidden(*args, **kwargs):
        pytest.fail("invalid request attempted admission")

    monkeypatch.setattr(api, "admit_incident", forbidden)
    yield api.app
    api.app.dependency_overrides.clear()
    api.app.dependency_overrides.update(overrides)


async def post(app, body):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=True),
        base_url="https://fixture.invalid",
    ) as client:
        return await client.post(
            "/v1/incidents", content=body,
            headers={"Content-Type": "application/json", "Idempotency-Key": "fixture"},
        )


@pytest.mark.parametrize(
    "body,location,expected",
    [
        (b'{"target_id":NaN}', ["body", "target_id"], "NaN"),
        (b'{"target_id":-Infinity}', ["body", "target_id"], "-Infinity"),
        (b'{"target_id":Infinity}', ["body", "target_id"], "Infinity"),
        (b'{"target_id":1e1000}', ["body", "target_id"], "Infinity"),
        (b'{"target_id":-1e1000}', ["body", "target_id"], "-Infinity"),
        (b'{"target_id":[NaN,1,Infinity]}', ["body", "target_id"], ["NaN", 1, "Infinity"]),
        (b'{"target_id":"ok","extra":{"items":[-Infinity,NaN]}}', ["body", "extra"],
         {"items": ["-Infinity", "NaN"]}),
    ],
)
@pytest.mark.asyncio
async def test_nonfinite_diagnostics_return_json_422(fixture_api, body, location, expected):
    result = await post(fixture_api, body)
    assert result.status_code == 422
    err = next(item for item in result.json()["detail"] if item["loc"] == location)
    assert err["input"] == expected
    assert err["type"] and err["msg"]
    assert result.headers["Cache-Control"] == "no-store"
    assert result.headers["Strict-Transport-Security"] == "max-age=31536000"


@pytest.mark.parametrize(
    "body,location,expected",
    [
        (b'{"target_id":"\\ud800"}', ["body", "target_id"], "\ud800"),
        (b'{"target_id":["\\udfff"]}', ["body", "target_id"], ["\udfff"]),
        (b'{"target_id":"ok","extra":"\\udc00"}', ["body", "extra"], "\udc00"),
        (b'{"target_id":"ok","\\ud800":{"a":"\\udc00"}}', ["body"], "\ud800"),
        (b'{"target_id":[NaN,"\\ud800"]}', ["body", "target_id"], ["NaN", "\ud800"]),
    ],
)
@pytest.mark.asyncio
async def test_invalid_unicode_diagnostic_is_escaped(fixture_api, body, location, expected):
    result = await post(fixture_api, body)
    assert result.status_code == 422
    # The exceptional response remains UTF-8 and JSON syntax can retain its
    # original diagnostic scalar escapes, even when not a Unicode scalar.
    decoded = json.loads(result.content.decode("utf-8"))
    err = next(item for item in decoded["detail"] if item["loc"] == location)
    assert err["input"] == expected
    assert err["type"] and err["msg"]


@pytest.mark.parametrize("body", [b'{"target_id":1}', b'{"target_id":null}'])
@pytest.mark.asyncio
async def test_normal_finite_response_shape_and_encoding(fixture_api, body):
    # Standard framework messages vary across supported versions; compare
    # against its native handler rather than hard-code a language string.
    from fastapi.exception_handlers import request_validation_exception_handler
    from pydantic import ValidationError

    from backend.schemas import IncidentCreate

    with pytest.raises(ValidationError) as failure:
        IncidentCreate.model_validate(json.loads(body))
    errors = [
        item | {"loc": ("body", *item["loc"])}
        for item in failure.value.errors(include_url=False)
    ]
    request = Request({"type": "http", "method": "POST", "path": "/v1/incidents", "headers": []})
    expected = await request_validation_exception_handler(
        request, RequestValidationError(errors),
    )
    result = await post(fixture_api, body)
    assert result.status_code == 422
    assert result.content == expected.body


@pytest.mark.asyncio
async def test_recursive_invalid_diagnostic_keeps_basic_field_error():
    value = []
    value.append(value)
    err = RequestValidationError([{
        "type": "value_error", "loc": ("body", "target_id"),
        "msg": "Invalid target", "input": value,
    }])
    request = Request({"type": "http", "method": "POST", "path": "/v1/incidents", "headers": []})
    response = await api._request_validation_error(request, err)
    assert response.status_code == 422
    assert json.loads(response.body) == {"detail": [{
        "type": "value_error", "loc": ["body", "target_id"], "msg": "Invalid target",
    }]}


def request_frame(body=b"", more=False):
    return {"type": "http.request", "body": body, "more_body": more}


async def local_dispatch(middleware, frames, *, headers=(), delay=0, send_hook=None):
    scope = {"type": "http", "method": "POST", "headers": list(headers)}
    pending = iter(frames)
    emitted = []

    async def receive():
        return next(pending)

    async def send(message):
        emitted.append(message)
        if send_hook:
            await send_hook(message)
        if delay and message["type"] == "http.response.start":
            await asyncio.sleep(delay)

    await middleware(scope, receive, send)
    return emitted


@pytest.mark.parametrize(
    "frames,headers,expected,code",
    [
        ([request_frame(b"x")], [(b"content-length", b"0")], 400, "INVALID_LENGTH"),
        ([request_frame(b"x" * (request_limits.MAX_REQUEST_BYTES + 1))], [], 413, "REQUEST_TOO_LARGE"),
        ([{"type": "unexpected"}], [], 400, "INVALID_LENGTH"),
        ([request_frame(more=True)] * 2, [], 400, "INVALID_LENGTH"),
    ],
)
@pytest.mark.asyncio
async def test_slow_transport_rejection_never_starts_second_response(monkeypatch, frames, headers, expected, code):
    monkeypatch.setattr(request_limits, "BODY_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(request_limits, "MAX_BODY_FRAMES", 2)

    async def forbidden(*args):
        pytest.fail("rejected frame dispatched")

    mw = request_limits.RequestBodyLimit(forbidden)
    out = await local_dispatch(mw, frames, headers=headers, delay=0.04)
    assert [m["status"] for m in out if m["type"] == "http.response.start"] == [expected]
    assert json.loads(next(m["body"] for m in out if m["type"] == "http.response.body"))["code"] == code


@pytest.mark.parametrize(
    "frame",
    [
        {"type": "http.request", "body": "x"},
        {"type": "http.request", "body": None},
        {"type": "http.request", "body": [1, 2]},
        {"type": "http.request", "body": b"x", "more_body": 1},
        {"type": "http.request", "body": b"x", "more_body": "false"},
        {"body": b"x"},
    ],
)
@pytest.mark.asyncio
async def test_malformed_asgi_frame_rejected_before_handler(frame):
    async def forbidden(*args):
        pytest.fail("invalid frame dispatched")

    out = await local_dispatch(request_limits.RequestBodyLimit(forbidden), [frame])
    assert [m["status"] for m in out if m["type"] == "http.response.start"] == [400]


@pytest.mark.asyncio
async def test_rejection_send_does_not_occupy_body_read_slot(monkeypatch):
    monkeypatch.setattr(request_limits, "MAX_CONCURRENT_BODY_READS", 1)
    sending = asyncio.Event()
    release = asyncio.Event()
    dispatched = []

    async def app(scope, recv, send):
        dispatched.append((await recv())["body"])
        await Response(status_code=204)(scope, recv, send)

    async def held_send(message):
        if message["type"] == "http.response.start":
            sending.set()
            await release.wait()

    mw = request_limits.RequestBodyLimit(app)
    first = asyncio.create_task(local_dispatch(
        mw, [request_frame(b"x")], headers=[(b"content-length", b"0")], send_hook=held_send,
    ))
    try:
        await asyncio.wait_for(sending.wait(), 1)
        next_response = await asyncio.wait_for(local_dispatch(mw, [request_frame(b"ok")]), 1)
        assert [m["status"] for m in next_response if m["type"] == "http.response.start"] == [204]
        assert dispatched == [b"ok"]
    finally:
        release.set()
        original = await asyncio.wait_for(first, 1)
        assert [m["status"] for m in original if m["type"] == "http.response.start"] == [400]


@pytest.mark.asyncio
async def test_transmit_timeout_propagates_once_without_second_response():
    async def forbidden(*args):
        pytest.fail("invalid frame dispatched")

    calls = []

    async def send_error(message):
        if message["type"] == "http.response.start":
            calls.append(message["status"])
            raise TimeoutError("local transport send")

    mw = request_limits.RequestBodyLimit(forbidden)
    with pytest.raises(TimeoutError, match="local transport send"):
        await local_dispatch(mw, [request_frame(b"x")], headers=[(b"content-length", b"0")], send_hook=send_error)
    assert calls == [400]
