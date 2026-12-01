"""Offline Kubernetes/Prometheus correlation with explicit operator bindings.

Edges are observations, never proof of causation. No cluster access or effects.
Only combine snapshots from the same operator-authorized scope.
"""
from datetime import datetime, timezone
import hashlib
import json

MAX_SERVICES = 100
MAX_ALERTS = 5000


def _text(value, limit=256):
    if not isinstance(value, str) or not 1 <= len(value) <= limit or not value.isprintable():
        raise ValueError("invalid observation identity")
    return value


def _timestamp(value):
    stamp = datetime.fromisoformat(_text(value, 64).replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("observation must be timezone aware")
    return stamp.astimezone(timezone.utc)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def correlate(inventory: dict, monitoring: dict, *, namespace: str,
              bindings: dict[str, str], now: datetime, max_age_seconds: int = 300) -> dict:
    """Produce an observation graph only from fresh, explicitly matched inputs."""
    if now.tzinfo is None or type(max_age_seconds) is not int or not 1 <= max_age_seconds <= 900:
        raise ValueError("invalid freshness policy")
    _text(namespace, 63)
    if (inventory.get("source") != "kubernetes_deployments"
            or monitoring.get("source") != "prometheus_active_alerts"
            or inventory.get("namespace") != namespace
            or inventory.get("schema_version") != 1 or monitoring.get("schema_version") != 1):
        raise ValueError("unexpected source or namespace")
    if type(inventory.get("complete")) is not bool:
        raise ValueError("inventory completeness missing")
    if not isinstance(bindings, dict) or len(bindings) > MAX_SERVICES:
        raise ValueError("invalid service bindings")
    for service, deployment in bindings.items():
        _text(service)
        _text(deployment)
    stamps = [_timestamp(s.get("observed_at")) for s in (inventory, monitoring)]
    fresh = all(0 <= (now - stamp).total_seconds() <= max_age_seconds for stamp in stamps)
    items, alerts = inventory.get("deployments"), monitoring.get("alerts")
    if not isinstance(items, list) or len(items) > MAX_SERVICES or not isinstance(alerts, list) or len(alerts) > MAX_ALERTS:
        raise ValueError("invalid observation size")
    deployments = {}
    for item in items:
        name = _text(item["name"])
        state = item["state"]
        if name in deployments or state not in {"AVAILABLE", "DEGRADED", "UNKNOWN"}:
            raise ValueError("invalid deployment observation")
        deployments[name] = state
    counts = dict.fromkeys(bindings, 0)
    unmatched = 0
    for alert in alerts:
        if alert["state"] not in {"pending", "firing"} or not isinstance(alert["labels"], dict):
            raise ValueError("invalid alert observation")
        service = alert["labels"].get("service")
        if service is not None:
            _text(service)
        if alert["state"] == "firing":
            if service in counts:
                counts[service] += 1
            else:
                unmatched += 1
    nodes, edges, observations = [], [], []
    for service, deployment in sorted(bindings.items()):
        state = deployments.get(deployment, "UNKNOWN") if fresh else "UNKNOWN"
        firing = counts[service] if fresh else None
        nodes.append({"id": "service:" + service, "kind": "SERVICE"})
        node = {"id": "deployment:" + deployment, "kind": "DEPLOYMENT"}
        if node not in nodes:
            nodes.append(node)
        edges.append({"from": "service:" + service, "to": "deployment:" + deployment,
                      "relation": "OPERATOR_BINDING"})
        observations.append({"service": service, "deployment": deployment,
                             "deployment_state": state, "firing_alerts": firing,
                             "correlated_symptoms": bool(fresh and firing and state == "DEGRADED"),
                             "root_cause": "UNDETERMINED"})
    result = {"scope": "READ_ONLY_OPERATOR_OBSERVATIONS", "namespace": namespace,
              "fresh": fresh, "inventory_complete": inventory["complete"],
              "unmatched_firing_alerts": unmatched if fresh else None,
              "observed_at": [stamp.isoformat() for stamp in stamps],
              "nodes": nodes, "edges": edges, "observations": observations,
              "promotion_eligible": False}
    result["observation_sha256"] = _digest(result)
    return result
