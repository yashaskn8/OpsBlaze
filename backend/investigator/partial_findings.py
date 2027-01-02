"""Compose narrowly scoped findings without inferring an exhaustive incident explanation.

All claims are conditional on the fidelity and service binding of admitted read-only
collectors. A receipt digest protects its payload, not the truth of its observation.
Neither these findings nor an empty findings list grant recovery authority.
"""
from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from backend.investigator.evidence_model import OperationalEvidenceRecord as Receipt


class _Hypothesis(Protocol):
    @property
    def service(self) -> str: ...

    @property
    def fault_class(self) -> str: ...

    @property
    def role(self) -> str: ...


@dataclass(frozen=True)
class _Claim:
    fault: str
    observation: str
    # Effect is local to the measured item. It never describes the incident as a whole.
    effect: str | None = None


_KINDS = frozenset({"postgresql_observation", "resource_queue_metrics", "deployment_config_change",
                     "runtime_diagnostics", "service_health"})


def _number(v: object, *, maximum: float = math.inf) -> bool:
    if type(v) not in (int, float):
        return False
    try:
        return math.isfinite(v) and 0 <= v <= maximum
    except OverflowError:
        return False


def _postgres(p: Mapping[str, Any]) -> _Claim | None:
    if p.get("reachable") is not True or p.get("contended") is False:
        return None
    counts = [p.get(k) for k in ("lock_waiting_queries", "ungranted_locks")]
    if any(v is not None and (type(v) is not int or v < 0) for v in counts):
        return None
    if counts[0]:
        return _Claim("database_contention", "database_queries_waiting_on_lock",
                      "lock_acquisition_delays_observed_database_work")
    if counts[1]:
        return _Claim("database_contention", "database_lock_request_not_granted",
                      "lock_acquisition_delays_observed_database_work")
    if p.get("contended") is True:
        return _Claim("database_contention", "collector_reports_contention_unspecified_scope")
    return None


def _queue(p: Mapping[str, Any]) -> _Claim | None:
    if p.get("saturated") is not True:
        return None
    utils = [p.get(k) for k in ("cpu_utilization", "memory_utilization", "pool_utilization")]
    depth, wait = p.get("queue_depth"), p.get("queue_wait_ms")
    if (any(v is not None and not _number(v, maximum=1) for v in utils)
            or depth is not None and (type(depth) is not int or depth < 0)
            or wait is not None and not _number(wait)):
        return None
    if (wait is not None and wait > 0
            and (any(u is not None and u >= .85 for u in utils)
                 or depth is not None and depth >= 50 or wait >= 2000)):
        # This is the time actually spent waiting, not a claim that e.g. CPU caused it.
        return _Claim("resource_pressure", "queue_wait_and_threshold_crossing",
                      "queueing_contributes_measured_wait_at_this_resource")
    return _Claim("resource_pressure", "collector_reports_saturation")


def _claim(row: Receipt) -> _Claim | None:
    p = row.payload
    if row.source_kind == "postgresql_observation":
        return _postgres(p)
    if row.source_kind == "resource_queue_metrics":
        return _queue(p)
    if row.source_kind == "deployment_config_change" and p.get("config_mismatch") is True:
        return _Claim("configuration_mismatch", "collector_reports_configuration_mismatch")
    if row.source_kind == "runtime_diagnostics":
        if p.get("process_running") is False:
            return _Claim("service_process_stopped", "inspected_process_not_running")
        engine = p.get("database_engine")
        if p.get("schema_present") is False and engine in ("sqlite", "postgres"):
            return _Claim(engine + "_schema", "inspected_schema_absent")
    if row.source_kind == "service_health":
        code = p.get("status_code")
        if type(code) is int and 500 <= code <= 599 and p.get("healthy") is False and not p.get("transport_error"):
            return _Claim("unknown_degradation", "health_probe_returned_server_error")
    return None


def _current_witnesses(valid: Sequence[Receipt], original: Sequence[Receipt], now: datetime):
    """Use current heads per source; an unavailable, ambiguous or conflicting head is a barrier."""
    admitted = {id(row) for row in valid}
    groups: dict[tuple[str, str], dict[str, list[Receipt]]] = defaultdict(lambda: defaultdict(list))
    blocked: set[tuple[str, str]] = set()
    for row in original:
        if not isinstance(row, Receipt) or not isinstance(row.source_kind, str) or row.source_kind not in _KINDS:
            continue
        if not isinstance(row.target_service, str):
            continue
        key = (row.target_service, row.source_kind)
        if (not isinstance(row.source_id, str) or not isinstance(row.observed_at, datetime)
                or row.observed_at.tzinfo is None or row.observed_at.utcoffset() is None):
            blocked.add(key)
            continue
        stream = groups[key][row.source_id]
        if not stream or row.observed_at > stream[0].observed_at:
            stream[:] = [row]
        elif row.observed_at == stream[0].observed_at:
            stream.append(row)
    for key, streams in sorted(groups.items()):
        if key in blocked:
            continue
        heads = [r for scoped in streams.values() for r in scoped]
        if any(id(r) not in admitted or not r.observed_at <= r.ingested_at <= now for r in heads):
            continue
        if len({r.target_version for r in heads}) != 1:
            continue
        claims = {_claim(r) for r in heads}
        if len(claims) == 1 and None not in claims:
            yield key, claims.pop(), sorted({r.evidence_id for r in heads})


def compose_local_findings(
    valid: Sequence[Receipt],
    original: Sequence[Receipt],
    *,
    now: datetime,
    hypotheses: Sequence[_Hypothesis],
    relations: Sequence[dict[str, Any]],
    decision: str,
) -> dict[str, Any]:
    """Compose audit output only from the engine's validated, in-scope evidence population."""
    observations, local = [], []
    for (service, kind), claim, refs in _current_witnesses(valid, original, now):
        provenance = {"service": service, "fault_class": claim.fault, "source_kind": kind,
                      "supporting_evidence_ids": refs}
        observations.append({**provenance, "observation": claim.observation})
        if claim.effect is not None:
            local.append({**provenance, "scope": "measured_local_effect", "effect": claim.effect})
    possible = sorted({(h.service, h.fault_class) for h in hypotheses
                       if h.role in ("ROOT_CAUSE", "INSUFFICIENT_EVIDENCE")})
    unresolved = [r.copy() for r in relations if r.get("relation") in (
        "UNRESOLVED_SHARED_DEPENDENCY", "LATENT_COMMON_CAUSE_SUSPECTED", "UNRESOLVED_FEEDBACK_DIRECTION",
    )]
    # An ordinal recommendation and a healthy sample alike lack a closure proof.
    # There is no producer of whole-system completion witnesses in this interface.
    return {"schema_version": 1, "scope": "as_observed_assuming_collector_fidelity",
            "local_observations": observations, "supported_local_findings": local,
            "possible_additional_roots": [{"service": s, "fault_class": f} for s, f in possible],
            "unresolved_shared_causes": unresolved,
            "root_set_status": "INCOMPLETE" if decision == "ABSTAIN" else "NOT_ESTABLISHED",
            "complete_explanation": None}
