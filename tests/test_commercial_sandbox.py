import sqlite3

import pytest

from backend.commercial_sandbox import Plan, initialize, meter, onboard, preview


@pytest.fixture
def db():
    connection = sqlite3.connect(":memory:")
    initialize(connection)
    yield connection
    connection.close()


def test_onboarding_metering_and_tenant_isolation(db):
    plan = Plan("pilot", "USD", 100, 1, 2, 25)
    for tenant in ("a", "b"):
        onboard(db, tenant, "jan", "2026-01-01", "2026-02-01", plan)
    onboard(db, "a", "jan", "2026-01-01", "2026-02-01", plan)
    assert meter(db, "a", "jan", "incident1", "2026-01-01") is True
    assert meter(db, "a", "jan", "incident1", "2026-01-01") is False
    assert meter(db, "a", "jan", "incident2", "2026-01-31") is True
    quote = preview(db, "a", "jan")
    assert quote["estimated_minor"] == 125
    assert quote["remaining_entitlement"] == 0
    assert quote["charge_authorized"] is False
    assert preview(db, "b", "jan")["investigations"] == 0
    with pytest.raises(ValueError, match="exhausted"):
        meter(db, "a", "jan", "incident3", "2026-01-31")
    with pytest.raises(ValueError, match="conflicting"):
        meter(db, "a", "jan", "incident1", "2026-01-02")
    with pytest.raises(ValueError, match="outside"):
        meter(db, "b", "jan", "incident1", "2026-02-01")


def test_invalid_plan_and_overlap(db):
    plan = Plan("pilot", "USD", 100, 1, 2, 25)
    onboard(db, "a", "jan", "2026-01-01", "2026-02-01", plan)
    with pytest.raises(ValueError, match="overlapping"):
        onboard(db, "a", "other", "2026-01-15", "2026-02-15", plan)
    with pytest.raises(ValueError, match="invalid sandbox plan"):
        onboard(db, "a", "feb", "2026-02-01", "2026-03-01", Plan("pilot", "USD", 100, 3, 2, 25))
    with pytest.raises(ValueError, match="not found"):
        preview(db, "other", "jan")
