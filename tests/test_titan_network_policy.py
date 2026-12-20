import json

import pytest

from scripts.titan_systemd import TITAN_ROLES, render_dropin


API = "opsblaze-api.service"
WORKER = "opsblaze-worker.service"
PROJECTOR = "opsblaze-projector.service"


def policy(path, roles=None):
    path.write_text(json.dumps({"version": 1, "roles": roles if roles is not None else {
        API: {"postgresql": ["10.1.2.3"], "temporal": ["FD42:0:0::2"]},
        WORKER: {"telemetry": ["172.16.2.3"]},
    }}), encoding="utf-8")
    return path


def test_distributed_keeps_each_role_to_its_exact_private_hosts(tmp_path):
    path = policy(tmp_path / "policy.json")
    api = render_dropin(API, distributed_policy=path)
    worker = render_dropin(WORKER, distributed_policy=path)
    assert "IPAddressAllow=127.0.0.0/8 ::1/128 10.1.2.3/32 fd42::2/128\nIPAddressDeny=any" in api
    assert "IPAddressAllow=127.0.0.0/8 ::1/128 172.16.2.3/32\nIPAddressDeny=any" in worker
    assert "172.16.2.3" not in api and "10.1.2.3" not in worker
    assert set(TITAN_ROLES) >= {API, WORKER, PROJECTOR}


@pytest.mark.parametrize("value", [
    "8.8.8.8", "postgres.internal", "10.0.0.0/8", "0.0.0.0", "127.0.0.1",
    "10.1.2.3:5432", "fe80::1%eth0", "::ffff:10.1.2.3", "169.254.169.254",
    "localhost", "10.0.0.1\nIPAddressAllow=any",
])
def test_distributed_rejects_public_ambiguous_or_non_host_rules(tmp_path, value):
    path = policy(tmp_path / "policy.json", {API: {"postgresql": [value]}})
    with pytest.raises(ValueError, match="private literal"):
        render_dropin(API, distributed_policy=path)


@pytest.mark.parametrize("roles", [
    {PROJECTOR: {"temporal": ["10.1.2.3"]}},
    {API: {"inference": ["10.1.2.3"]}},
    {API: {"postgresql": ["10.1.2.3"], "telemetry": ["10.1.2.3"]}},
    {API: {"postgresql": [f"10.1.2.{n}" for n in range(1, 10)]}},
    {API: {}},
    {"external.service": {"postgresql": ["10.1.2.3"]}},
])
def test_distributed_rejects_extra_roles_duplicate_entries_and_budget_overflow(tmp_path, roles):
    path = policy(tmp_path / "policy.json", roles)
    with pytest.raises(ValueError):
        render_dropin(next(iter(roles)), distributed_policy=path)


def test_distributed_missing_role_invalid_file_and_ambiguous_modes_fail_closed(tmp_path):
    path = policy(tmp_path / "policy.json")
    with pytest.raises(ValueError, match="selected role"):
        render_dropin(PROJECTOR, distributed_policy=path)
    with pytest.raises(ValueError, match="one network mode"):
        render_dropin(API, loopback_only=True, distributed_policy=path)
    path.write_text('{"version":1,"version":1,"roles":{}}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        render_dropin(API, distributed_policy=path)
    path.write_bytes(b' ' * 8193)
    with pytest.raises(ValueError, match="too large"):
        render_dropin(API, distributed_policy=path)
