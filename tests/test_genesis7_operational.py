"""Dense services and overlapping witnesses must not steal each other's probe budget."""

from datetime import UTC, datetime, timedelta

import pytest

from backend.investigator.causal_engine import (
    analyze_operational_evidence,
    run_evidence_driven_investigation,
)
from backend.investigator.evidence_model import build_evidence_record

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def receipt(kind, svc, age=1, **payload):
    return build_evidence_record(
        source_kind=kind,
        target_service=svc,
        source_id="local",
        payload=payload,
        observed_at=NOW - timedelta(seconds=age),
        ingested_at=NOW,
    )


def pair():
    return {
        "service_health": [
            receipt(
                "service_health",
                "queue",
                status_code=503,
                healthy=False,
                body_fields={"error": "pool overloaded"},
            ),
            receipt(
                "service_health",
                "ledger",
                status_code=503,
                healthy=False,
                body_fields={"database": "contended"},
            ),
        ],
        "postgresql_observation": [
            receipt("postgresql_observation", "ledger", reachable=True, contended=True)
        ],
        "service_dependencies": [receipt("service_dependencies", "queue", edges=[["queue", "ledger"]])],
        "deployment_config_change": [receipt("deployment_config_change", "queue", config_mismatch=False)],
        "resource_queue_metrics": [
            receipt("resource_queue_metrics", "queue", saturated=True, cpu_utilization=0.96)
        ],
    }


def run(panel, **limits):
    return run_evidence_driven_investigation(available_probes=panel, strategy="ADAPTIVE", now=NOW, **limits)


def test_independent_queue_pressure_survives_a_corroborated_dependency_failure():
    for reverse in (False, True):
        data = pair()
        if reverse:
            data["service_health"].reverse()
        out = run(data)
        assert {(r["service"], r["fault_class"]) for r in out["report"].root_causes} == {
            ("queue", "resource_pressure"),
            ("ledger", "database_contention"),
        }
        assert out["probes_used"] <= 4 and out["probe_cost_units"] <= 8
        assert "service_dependencies" in out["probed_kinds"]
        assert all(not r.auto_execute for r in out["report"].recommendations)


def test_no_looking_at_unrequested_probes():
    data = pair()
    out = run(data, max_cost_units=2)
    data["resource_queue_metrics"] = [object()]
    data["postgresql_observation"] = [object()]
    again = run(data, max_cost_units=2)
    assert out == again and out["probe_cost_units"] <= 2


def test_unexplained_degraded_caller_can_have_a_second_unhinted_fault():
    data = pair()
    data["service_health"][0] = receipt("service_health", "queue", status_code=503, healthy=False)
    data["deployment_config_change"] = [receipt("deployment_config_change", "queue", config_mismatch=True)]
    data.pop("resource_queue_metrics")
    result = run(data)
    assert {r["fault_class"] for r in result["report"].root_causes} == {
        "database_contention", "configuration_mismatch"
    }
    assert result["probe_cost_units"] <= 8


@pytest.mark.parametrize(
    "kind,bad,good",
    [
        ("resource_queue_metrics", {"saturated": True}, {"saturated": False}),
        (
            "postgresql_observation",
            {"reachable": True, "contended": True},
            {"reachable": True, "contended": False},
        ),
        (
            "deployment_config_change",
            {"config_mismatch": True},
            {"config_mismatch": False, "change_detected": False},
        ),
    ],
)
def test_disputed_direct_mechanism_cannot_authorize_a_diagnosis(kind, bad, good):
    yes, no = receipt(kind, "svc", **bad), receipt(kind, "svc", **good)
    for rows in ([yes, no], [no, yes]):
        r = analyze_operational_evidence(rows, now=NOW)
        assert r.decision == "ABSTAIN"
        assert not r.root_causes and not r.recommendations
        assert "CONFLICTING_DIRECT_MEASUREMENTS" in r.abstention_reasons
    stale = receipt(kind, "svc", age=999, **good)
    r = analyze_operational_evidence([yes, stale], now=NOW)
    assert len(r.root_causes) == 1


def test_shared_unobserved_dependency_is_a_request_for_evidence():
    edges = receipt("service_dependencies", "a", edges=[["a", "shared"], ["b", "shared"]])
    failed = [receipt("service_health", s, status_code=503, healthy=False) for s in ("a", "b")]
    out = analyze_operational_evidence([edges, *failed], now=NOW)
    assert out.decision == "ABSTAIN" and not out.recommendations and not out.root_causes
    assert "UNOBSERVED_SHARED_DEPENDENCY" in out.abstention_reasons
    request, = out.temporal_relations
    assert request["dependency"] == "shared" and request["request"] == "service_health"
    assert set(request["supporting_evidence_ids"]) == {r.evidence_id for r in [edges, *failed]}
    assert all(h.role != "ROOT_CAUSE" for h in out.hypotheses)
    for healthy in (True, False):
        observed = receipt(
            "service_health",
            "shared",
            **({"healthy": True, "status_code": 200} if healthy else {"transport_error": "Timeout"}),
        )
        verified = analyze_operational_evidence([edges, *failed, observed], now=NOW)
        assert {r["service"] for r in verified.root_causes} == ({"a", "b"} if healthy else {"shared"})
