"""Owner-controlled configuration replacement and exact runtime pin binding."""

import json
import os
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from backend.models import Evidence, ProbeCall
from backend.probes.operational_gateway import _publish, _reserve
from backend.probes.operational_targets import (
    MAX_REGISTRY_BYTES,
    clear_operational_target_cache,
    get_operational_target,
    operational_registry_error,
)
from backend.schemas import IncidentCreate
from backend.services import admit_incident


def config(operand, *, operation="sum-trial"):
    return json.dumps({"targets": [{
        "tenant_id": "local-owner",
        "target_id": "local-target",
        "health_endpoints": {"api": "http://127.0.0.1:1/health"},
        "runtime_diagnostics": {
            "service": "api", "endpoint": "http://127.0.0.1:1/runtime",
            "functional_contract": {
                "operation": operation, "operator": "sum", "operands": [12, operand],
            },
        },
    }]}, separators=(",", ":")).encode()


@pytest.fixture
def registry(tmp_path, monkeypatch):
    path = tmp_path / "registry.json"
    path.write_bytes(config(25))
    monkeypatch.setenv("OPSBLAZE_OPERATIONAL_TARGETS_FILE", str(path))
    clear_operational_target_cache()
    try:
        yield path
    finally:
        clear_operational_target_cache()


def replace_preserving_metadata(path, contents):
    before = path.stat()
    assert len(contents) == before.st_size
    successor = path.with_name("registry.new")
    successor.write_bytes(contents)
    os.utime(successor, ns=(before.st_atime_ns, before.st_mtime_ns))
    os.replace(successor, path)
    after = path.stat()
    assert (before.st_mtime_ns, before.st_size) == (after.st_mtime_ns, after.st_size)


async def test_registered_pin_changes_even_with_preserved_mtime_and_size(registry, sessions_fixture):
    original = get_operational_target("local-owner", "local-target")
    assert original.runtime_diagnostics.functional_contract.expected == 37
    async with sessions_fixture() as session:
        incident = await admit_incident(
            session, "local-owner", "snapshot", IncidentCreate(target_id="local-target"),
        )
    now = datetime.now(UTC)
    reservation = await _reserve(sessions_fixture, "local-owner", incident.id, 1, "ops.runtime", original, now)
    # Routine atomic deployment changed only the declared operand while
    # preserving file timestamp/size. No external target is contacted.
    replace_preserving_metadata(registry, config(26))
    current = get_operational_target("local-owner", "local-target")
    published = await _publish(
        sessions_fixture, "local-owner", incident.id, reservation, "ops.runtime", original,
        {"kind":"runtime_diagnostics", "service":"api", "process_running":True,
         "schema_present":None, "database_engine":None, "trial":{"id":"sample", "actual":37}},
        "VALID", now, now,
    )
    assert published.outcome == "UNAVAILABLE" and "TARGET_CHANGED" in published.excerpt
    assert current.runtime_diagnostics.functional_contract.expected == 38
    assert current.revision != original.revision
    async with sessions_fixture() as session:
        call = await session.scalar(select(ProbeCall))
        row = await session.get(Evidence, call.evidence_id)
        assert call.outcome == "UNAVAILABLE" and row.validity == "INVALID"


def test_hot_cache_does_not_bypass_platform_mode_change(registry):
    if os.name != "posix":
        pytest.skip("POSIX file-mode policy not applicable")
    assert get_operational_target("local-owner", "local-target") is not None
    registry.chmod(0o666)
    try:
        assert get_operational_target("local-owner", "local-target") is None
        assert operational_registry_error()
    finally:
        registry.chmod(0o600)
    assert get_operational_target("local-owner", "local-target") is not None


def test_duplicate_fields_are_not_a_qualified_contract(registry):
    duplicated = config(25).replace(b'"operands":[12,25]', b'"operands":[12,26],"operands":[12,25]')
    registry.write_bytes(duplicated)
    assert get_operational_target("local-owner", "local-target") is None


def test_overlimit_registry_disconnects_previously_cached_target(registry):
    assert get_operational_target("local-owner", "local-target") is not None
    registry.write_bytes(b" " * (MAX_REGISTRY_BYTES + 1))
    assert get_operational_target("local-owner", "local-target") is None


def test_replacement_during_snapshot_is_not_published(registry, monkeypatch):
    from backend.probes import operational_targets

    assert get_operational_target("local-owner", "local-target") is not None
    read = os.read
    changed = False

    def during_read(fd, size):
        nonlocal changed
        result = read(fd, size)
        if not changed:
            changed = True
            replace_preserving_metadata(registry, config(26))
        return result

    monkeypatch.setattr(operational_targets.os, "read", during_read)
    assert get_operational_target("local-owner", "local-target") is None
    assert changed
    assert operational_registry_error()
    current = get_operational_target("local-owner", "local-target")
    assert current.runtime_diagnostics.functional_contract.expected == 38


def test_cached_parse_is_reused_only_for_identical_content_and_policy(registry, monkeypatch):
    from types import SimpleNamespace

    from backend.probes import operational_targets

    parse = operational_targets._parse_registry
    parses = []

    def recorded_parse(raw, *, environment):
        parses.append(environment)
        return parse(raw, environment=environment)

    monkeypatch.setattr(operational_targets, "_parse_registry", recorded_parse)
    for _ in range(40):
        assert get_operational_target("local-owner", "local-target") is not None
    assert len(parses) == 1
    replace_preserving_metadata(registry, config(26))
    assert get_operational_target("local-owner", "local-target").runtime_diagnostics.functional_contract.expected == 38
    assert len(parses) == 2
    # A policy change is not a byte change, but must be revalidated.
    monkeypatch.setattr(operational_targets, "get_settings", lambda: SimpleNamespace(environment="production"))
    assert get_operational_target("local-owner", "local-target") is None
    assert parses[-1] == "production"


def test_oversized_sparse_registry_is_rejected_before_read(registry, monkeypatch):
    from backend.probes import operational_targets

    assert get_operational_target("local-owner", "local-target") is not None
    with registry.open("r+b") as stream:
        stream.truncate(4 * 1024 * 1024)
    read = os.read
    returned = []

    def counted(fd, size):
        result = read(fd, size)
        returned.append(len(result))
        return result

    monkeypatch.setattr(operational_targets.os, "read", counted)
    assert get_operational_target("local-owner", "local-target") is None
    assert sum(returned) == 0
