from datetime import datetime, timezone

import pytest

from backend.kubernetes_correlation import correlate


NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def inputs():
    inventory = {"source": "kubernetes_deployments", "schema_version": 1,
                 "namespace": "demo", "complete": False, "observed_at": NOW.isoformat(),
                 "deployments": [{"name": "api", "state": "DEGRADED"}]}
    monitoring = {"source": "prometheus_active_alerts", "schema_version": 1,
                  "observed_at": NOW.isoformat(), "alerts": [
                      {"state": "firing", "labels": {"service": "api-service"}},
                      {"state": "firing", "labels": {"service": "other"}}]}
    return inventory, monitoring


def test_explicit_mapping_and_no_inferred_cause():
    inventory, monitoring = inputs()
    result = correlate(inventory, monitoring, namespace="demo",
                       bindings={"api-service": "api", "missing": "missing"}, now=NOW)
    assert result["observations"][0]["correlated_symptoms"] is True
    assert result["observations"][0]["root_cause"] == "UNDETERMINED"
    assert result["observations"][1]["deployment_state"] == "UNKNOWN"
    assert result["unmatched_firing_alerts"] == 1
    assert result["inventory_complete"] is False
    assert result["promotion_eligible"] is False


def test_stale_and_cross_namespace():
    inventory, monitoring = inputs()
    inventory["observed_at"] = "2025-12-31T23:00:00+00:00"
    result = correlate(inventory, monitoring, namespace="demo", bindings={"api-service": "api"}, now=NOW)
    assert result["fresh"] is False
    assert result["observations"][0]["firing_alerts"] is None
    assert result["observations"][0]["deployment_state"] == "UNKNOWN"
    with pytest.raises(ValueError):
        correlate(inventory, monitoring, namespace="other", bindings={}, now=NOW)
