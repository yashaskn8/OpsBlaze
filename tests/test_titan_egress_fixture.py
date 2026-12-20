import errno

import pytest

from scripts import titan_egress_fixture as fixture


@pytest.mark.parametrize("target", ["example.com", "192.0.2.3", "203.0.113.2"])
def test_fixture_never_accepts_an_unlisted_address(target):
    endpoints = dict.fromkeys(fixture.ADDRESSES, 32000)
    endpoints[target] = 32000
    with pytest.raises(ValueError):
        fixture.validate_endpoints(endpoints)


class FakeSocket:
    def __init__(self, error):
        self.error = error

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def settimeout(self, value):
        assert value == 1.5

    def connect(self, endpoint):
        if endpoint[0] in (*fixture.NON_LOOPBACK, *fixture.APPROVED) and self.error:
            raise self.error


@pytest.mark.parametrize("error", [None, OSError(errno.ECONNREFUSED, "fixture down")])
def test_restricted_probe_refuses_false_positive(monkeypatch, error):
    monkeypatch.setattr(fixture.socket, "socket", lambda *args: FakeSocket(error))
    with pytest.raises(RuntimeError):
        fixture.check(dict.fromkeys(fixture.ADDRESSES, 32000), restricted=True)


def test_restricted_probe_counts_only_known_blocked_families(monkeypatch):
    error = PermissionError(errno.EPERM, "filtered")
    monkeypatch.setattr(fixture.socket, "socket", lambda *args: FakeSocket(error))
    assert fixture.check(dict.fromkeys(fixture.ADDRESSES, 32000), restricted=True) == {
        "loopback_tcp_families": 2, "non_loopback_tcp_blocked_families": 2}


def test_distributed_probe_requires_approved_peers_to_remain_reachable(monkeypatch):
    error = PermissionError(errno.EPERM, "filtered")

    class DistributedSocket(FakeSocket):
        def connect(self, endpoint):
            if endpoint[0] in fixture.NON_LOOPBACK:
                raise error

    monkeypatch.setattr(fixture.socket, "socket", lambda *args: DistributedSocket(None))
    endpoints = dict.fromkeys(fixture.ADDRESSES, 32000)
    assert fixture.check(endpoints, restricted=True, allow_approved=True)["approved_peer_tcp_families"] == 2
    monkeypatch.setattr(fixture.socket, "socket", lambda *args: FakeSocket(error))
    with pytest.raises(RuntimeError):
        fixture.check(endpoints, restricted=True, allow_approved=True)
