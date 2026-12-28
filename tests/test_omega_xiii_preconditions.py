"""Compatibility and fail-closed checks for the conditional mutation boundary."""

import ast
from pathlib import Path
from uuid import UUID

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend.api import app
from backend.auth import local_operator, local_tenant
from backend.database import get_session
from backend.preconditions import (
    MAX_REVISION,
    revision_precondition,
    state_precondition,
)


@pytest.mark.parametrize(("value", "expected"), [
    ("0", 0), ('"1"', 1), ("0002", 2), (str(MAX_REVISION), MAX_REVISION),
])
def test_known_client_versions(value, expected):
    assert revision_precondition(value, "invalid revision") == expected


@pytest.mark.parametrize("value", ["", '"', '"12', '12"', '""12""', 'W/"12"',
                                    "1,2", "1.0", "１", str(MAX_REVISION + 1)])
def test_invalid_versions_fail_before_conversion_or_storage(value):
    with pytest.raises(HTTPException) as error:
        revision_precondition(value, "invalid revision")
    assert (error.value.status_code, error.value.detail) == (400, "invalid revision")


def test_state_and_coordination_contracts_remain_distinct():
    assert state_precondition('"SMOKE_PASS"') == state_precondition("SMOKE_PASS") == "SMOKE_PASS"
    for invalid in ['"SMOKE_PASS', "A,B", "x" * 65]:
        with pytest.raises(HTTPException):
            state_precondition(invalid)
    with pytest.raises(HTTPException) as rejected:
        revision_precondition("10000", "coordination revision", digits=4, status=422)
    assert rejected.value.status_code == 422


def test_all_if_match_route_handlers_use_bounded_contract():
    # Verify registered numeric and named-state handlers across both route modules.
    paths = [Path(__file__).resolve().parents[1] / p
             for p in ("backend/api.py", "backend/routers/operations.py")]
    checked = []
    for path in paths:
        for fn in ast.parse(path.read_text()).body:
            if not isinstance(fn, ast.AsyncFunctionDef) or "if_match" not in {a.arg for a in fn.args.args}:
                continue
            uses = [node for node in ast.walk(fn) if isinstance(node, ast.Name)
                    and node.id == "if_match" and isinstance(node.ctx, ast.Load)]
            consumers = [node for node in ast.walk(fn) if isinstance(node, ast.Call)
                         and isinstance(node.func, ast.Name)
                         and node.func.id in {"revision_precondition", "state_precondition"}
                         and node.args and node.args[0] in uses]
            assert len(consumers) == len(uses) == 1, fn.name
            checked.append(fn.name)
    assert {"cancel_incident", "review_evaluation_manifest", "update_incident_coordination"} <= set(checked)


def test_api_rejects_unusable_revision_without_domain_or_database_work(monkeypatch):
    class NoDatabase:
        def __getattr__(self, name):
            raise AssertionError("invalid revision reached the database boundary")
    monkeypatch.setattr(app, "dependency_overrides", {
        local_operator: lambda: "test-operator",
        local_tenant: lambda: "test-tenant",
        get_session: NoDatabase,
    })
    path = f"/v1/incidents/{UUID(int=1)}/cancel"
    with TestClient(app) as client:
        result = client.post(path, headers={"If-Match": str(MAX_REVISION + 1)})
    assert result.status_code == 400
    assert result.json()["detail"] == "If-Match must be the status version"
