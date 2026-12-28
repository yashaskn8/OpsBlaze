"""Invariants for attribution across independent symptom groups and inventory changes."""

from datetime import UTC, datetime, timedelta

from backend.entity_resolution import EntityNode, HierarchicalEntityGraph
from backend.security_analytics import analyze
from backend.security_ingest import SecurityEvent
from backend.security_rca import graph_pin, rank

END = datetime(2026, 12, 20, 12, tzinfo=UTC)


def observation(asset, age, *, peer=None, outcome="failure"):
    return SecurityEvent(
        version=1, tenant="local", source="traces" if peer else "metrics",
        event_id=f"{asset}-{age}-{peer or 'self'}", asset=asset,
        kind="trace" if peer else "metric", action="request" if peer else "degradation",
        observed=END - timedelta(seconds=age), outcome=outcome, peer=peer,
    )


def graph_args(edges):
    return {"edges": edges, "expected_pin": graph_pin("local", edges)}


def component_result(result, services):
    # State, ordering, and explanations for this component are independent.
    # Global rankings and missing-source/coverage denominators need not be.
    incident, = (item for item in result["independent_incidents"] if set(item["services"]) == services)
    fields = ("service", "quality_score", "support", "affected_callers", "downstream_explained_by")
    return (
        incident["lead_service"], incident["state"],
        [{field: row[field] for field in fields} for row in result["ranked"] if row["service"] in services],
    )


def check_disjoint(reverse):
    component = {"ingress", "store"}
    wiring = graph_args([("ingress", "store"), ("job", "queue")])
    group = [observation("ingress", 60), observation("store", 60)]
    other = [observation("queue", 90), observation("job", 80, peer="queue")]

    def evaluate(events):
        result = analyze(list(reversed(events)) if reverse else events, "local", END, graph=wiring)
        assert not result["promotion_eligible"] and not result["rca"]["effect_authorized"]
        return result["rca"]

    isolated, combined = evaluate(group), evaluate(group + other)
    assert component_result(isolated, component)[0] == "store"
    assert component_result(combined, component) == component_result(isolated, component)
    queue = next(row for row in combined["ranked"] if row["service"] == "queue")
    assert queue["affected_callers"] == ["job"] and queue["support"] == 2


def test_unrelated_trace_cannot_change_another_incidents_lead():
    check_disjoint(False)


def test_incident_isolation_does_not_depend_on_arrival_order():
    check_disjoint(True)


def test_trace_only_caller_is_still_primary_evidence_for_its_own_incident():
    result = rank(
        [observation("store", 60), observation("ingress", 50), observation("observer", 30, peer="store")],
        tenant="local", until=END, **graph_args([("ingress", "store"), ("observer", "store")]),
    )
    rows = {row["service"]: row for row in result["ranked"]}
    assert rows["store"]["affected_callers"] == ["observer"]
    assert rows["ingress"]["downstream_explained_by"] == []
    assert not result["effect_authorized"]


def test_healthy_edge_excludes_cofailure_even_if_its_component_has_no_failed_trace():
    result = rank(
        [observation("store", 60), observation("ingress", 50), observation("ingress", 30, peer="store", outcome="success"),
         observation("queue", 90), observation("job", 80, peer="queue")],
        tenant="local", until=END, **graph_args([("ingress", "store"), ("job", "queue")]),
    )
    rows = {row["service"]: row for row in result["ranked"]}
    assert rows["store"]["affected_callers"] == [] and rows["ingress"]["downstream_explained_by"] == []
    assert not result["effect_authorized"]


def test_enrichment_projects_only_resolved_current_parents_without_changing_rank():
    inventory = HierarchicalEntityGraph()
    inventory.register_entity(EntityNode("pod", "container", tenant_id="local",
        parent_ids=("host", "retired", "not-in-inventory", "other-scope", "old-at-child")))
    inventory.register_entity(EntityNode("host", "host", tenant_id="local"))
    inventory.register_entity(EntityNode("other-scope", "host", tenant_id="elsewhere"))
    inventory.register_entity(EntityNode("retired", "host", tenant_id="local",
        valid_to=(END - timedelta(days=1)).isoformat()))
    inventory.register_entity(EntityNode("old-at-child", "host", tenant_id="local",
        valid_to=(END - timedelta(seconds=80)).isoformat()))
    events = [observation("pod", 60), observation("old-at-child", 90)]
    kwargs = dict(tenant="local", until=END, **graph_args([]))
    base = rank(events, **kwargs)
    enriched = rank(events, entity_graph=inventory, **kwargs)
    assert [r["service"] for r in base["ranked"]] == [r["service"] for r in enriched["ranked"]]
    pod = next(row for row in enriched["ranked"] if row["service"] == "pod")
    assert pod["entity_parents"] == ["host"] and pod["entity_match_relation"] == "exact"
    assert not enriched["shared_infrastructure_failures"] and not enriched["effect_authorized"]
