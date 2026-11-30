import asyncio

import pytest
from starlette.responses import Response

from backend import request_limits


def request(body=b'', more=False):
    return {'type': 'http.request', 'body': body, 'more_body': more}


async def exercise(messages, headers=(), method='POST', receive_override=None):
    calls, responses = [], []
    pending = iter(messages)

    async def receive():
        if receive_override is not None:
            return await receive_override()
        return next(pending)

    async def send(message):
        responses.append(message)

    async def app(scope, recv, emit):
        calls.append(await recv())
        await Response(status_code=204)(scope, recv, emit)

    scope = {'type': 'http', 'method': method, 'headers': list(headers)}
    await request_limits.RequestBodyLimit(app)(scope, receive, send)
    status = next((r['status'] for r in responses if r['type'] == 'http.response.start'), None)
    return status, calls


@pytest.mark.parametrize('headers,messages,status', [
    ([(b'content-length', b'3')], [request(b'a', True), request(b'bc')], 204),
    ([], [request(b'a', True), request(b'bc')], 204),
    ([(b'content-length', b'0')], [request()], 204),
    ([(b'content-length', b'2')], [request(b'a')], 400),
    ([(b'content-length', b'1')], [request(b'ab')], 400),
    ([(b'content-length', b'1'), (b'transfer-encoding', b'chunked')], [], 400),
    ([(b'content-length', b'1'), (b'content-length', b'1')], [], 400),
    ([(b'content-length', b'-1')], [], 400),
    ([(b'content-length', b'65537')], [], 413),
    ([], [request(b'x' * 65536, True), request(b'y')], 413),
    ([], [{'type': 'http.disconnect'}], None),
    ([], [{'type': 'unexpected'}], 400),
])
def test_request_framing(headers, messages, status):
    actual, calls = asyncio.run(exercise(messages, headers))
    assert actual == status
    if status == 204:
        assert calls == [request(b''.join(m['body'] for m in messages))]
    else:
        assert not calls


def test_request_body_deadline(monkeypatch):
    monkeypatch.setattr(request_limits, 'BODY_TIMEOUT_SECONDS', 0.01)

    async def stalled():
        await asyncio.sleep(1)
        return request()

    assert asyncio.run(exercise([], receive_override=stalled)) == (408, [])


def test_frame_budget(monkeypatch):
    monkeypatch.setattr(request_limits, 'MAX_BODY_FRAMES', 3)
    assert asyncio.run(exercise([request(more=True)] * 3)) == (400, [])
    assert asyncio.run(exercise([request(more=True)] * 2 + [request(b'x')])) == (204, [request(b'x')])


def test_read_request_bypasses_body_limit():
    assert asyncio.run(exercise([request(b'x')], method='GET')) == (204, [request(b'x')])


@pytest.mark.parametrize('method', ['GET', 'POST'])
@pytest.mark.parametrize('headers', [
    [(b'authorization', b'Bearer fixture'), (b'authorization', b'Bearer fixture')],
    [(b'x-opsblaze-token', b'fixture'), (b'x-opsblaze-token', b'fixture')],
    [(b'x-opsblaze-reviewer-token', b'fixture'), (b'x-opsblaze-reviewer-token', b'fixture')],
    [(b'x-tenant-id', b'a'), (b'x-tenant-id', b'b')],
    [(b'x-opsblaze-token', b'\xff')],
    [(b'x-opsblaze-reviewer-token', b'\x7f')],
    [(b'authorization', b'Bearer ' + b'a' * 8194)],
    [(b'x-tenant-id', b'a' * 65)],
    [(b'idempotency-key', b'one'), (b'idempotency-key', b'two')],
    [(b'if-match', b'1'), (b'if-match', b'2')],
])
def test_invalid_security_headers_never_reach_application(method, headers):
    async def unread():
        pytest.fail('rejected headers must not trigger a body read')

    assert asyncio.run(exercise([], headers, method, receive_override=unread)) == (400, [])


def test_valid_identity_headers_and_unrelated_repeated_headers():
    headers = [(b'authorization', b'Bearer fixture'), (b'x-tenant-id', b'tenant-a'),
               (b'accept', b'application/json'), (b'accept', b'text/plain')]
    assert asyncio.run(exercise([request()], headers, 'GET')) == (204, [request()])
