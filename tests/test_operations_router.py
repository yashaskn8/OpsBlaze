"""Operations router must retain HTTP methods, dependencies and response status."""

from fastapi.routing import APIRoute

from backend.api import app
from backend.auth import local_operator, local_security_admin, local_tenant
from backend.database import get_session
from backend.routers.operations import (
    acknowledge_experience_dead_letter,
    experience_dead_letters,
    incident_command_register,
    incident_command_snapshot,
    operational_attention,
    operational_audit,
    operational_report,
    operational_sources,
    readiness,
    recovery_catalog,
    redrive_experience_dead_letter,
    tenant_queues,
    update_incident_coordination,
)
from backend.settings import get_settings


def test_operations_routes_are_registered_once_with_expected_contract():
    expected = {
        ("/v1/health/ready", "GET"): ({get_session, get_settings}, None),
        ("/v1/operations/queues", "GET"): (
            {local_tenant, get_session, get_settings}, None,
        ),
        ("/v1/operations/audit", "GET"): ({local_tenant, get_session}, None),
        ("/v1/operations/report", "GET"): ({local_tenant, get_session}, None),
        ("/v1/operations/runbooks", "GET"): ({local_tenant}, None),
        ("/v1/operations/attention", "GET"): ({local_tenant, get_session}, None),
        ("/v1/operations/sources", "GET"): ({local_tenant, get_session}, None),
        ("/v1/operations/incidents", "GET"): ({local_tenant, get_session}, None),
        ("/v1/operations/incidents/{incident_id}", "GET"): ({local_tenant, get_session}, None),
        ("/v1/operations/incidents/{incident_id}/coordination", "PUT"): (
            {local_tenant, get_session, local_operator}, None,
        ),
        ("/v1/operations/dead-letters", "GET"): (
            {local_tenant, get_session}, None,
        ),
        ("/v1/operations/dead-letters/{entry_id}/acknowledge", "POST"): (
            {local_tenant, get_session, local_operator}, 202,
        ),
        ("/v1/operations/dead-letters/{entry_id}/redrive", "POST"): (
            {local_tenant, get_session, local_security_admin}, 202,
        ),
    }
    endpoints = {
        ("/v1/health/ready", "GET"): readiness,
        ("/v1/operations/queues", "GET"): tenant_queues,
        ("/v1/operations/audit", "GET"): operational_audit,
        ("/v1/operations/report", "GET"): operational_report,
        ("/v1/operations/runbooks", "GET"): recovery_catalog,
        ("/v1/operations/attention", "GET"): operational_attention,
        ("/v1/operations/sources", "GET"): operational_sources,
        ("/v1/operations/incidents", "GET"): incident_command_register,
        ("/v1/operations/incidents/{incident_id}", "GET"): incident_command_snapshot,
        ("/v1/operations/incidents/{incident_id}/coordination", "PUT"): update_incident_coordination,
        ("/v1/operations/dead-letters", "GET"): experience_dead_letters,
        ("/v1/operations/dead-letters/{entry_id}/acknowledge", "POST"):
            acknowledge_experience_dead_letter,
        ("/v1/operations/dead-letters/{entry_id}/redrive", "POST"):
            redrive_experience_dead_letter,
    }
    registered = [
        (route.path, method)
        for route in app.routes if isinstance(route, APIRoute)
        and route.endpoint.__module__ == "backend.routers.operations"
        for method in route.methods
    ]
    assert len(registered) == len(expected)
    assert set(registered) == set(expected) == set(endpoints)
    for (path, method), (dependencies, status) in expected.items():
        matches = [
            route for route in app.routes
            if isinstance(route, APIRoute)
            and route.path == path and method in route.methods
        ]
        assert len(matches) == 1
        route = matches[0]
        assert route.endpoint is endpoints[path, method]
        assert route.status_code == status
        assert {dep.call for dep in route.dependant.dependencies} == dependencies
        assert route.endpoint.__module__ == "backend.routers.operations"
