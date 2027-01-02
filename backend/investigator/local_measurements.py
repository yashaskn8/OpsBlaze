"""Shared replay of narrowly scoped local database and queue measurements.

Used by both ordinary detection and compositional observations. No inference
from cluster pressure to a particular database, or saturation to a failed
enqueue, unless the corresponding measured local mechanism is present.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from math import isfinite
import re
from typing import Any

from backend.investigator.evidence_model import OperationalEvidenceRecord as Receipt


@dataclass(frozen=True)
class TypedLocalMeasurement:
    """Scope-specific interpretation of a structured current collector point.

    None is reserved for historical shapes lacking the scoped measurement
    contract. UNSCOPED and INVALID are never local negative or positive proofs.
    """

    fault_class: str
    status: str
    scope: str
    strength: float = 0.0


def _count(value: object) -> bool:
    return type(value) is int and 0 <= value <= 2**53-1


def _nonnegative(value: object) -> bool:
    if type(value) not in (int,float):
        return False
    try:
        return isfinite(value) and value >= 0
    except OverflowError:
        return False


def _postgres_measurement(p: Mapping[str,Any]) -> TypedLocalMeasurement | None:
    scope=p.get("stats_scope")
    if scope is None:
        return None
    def result(status, detail, strength=0.0):
        return TypedLocalMeasurement("database_contention",status,detail,strength)

    if scope not in ("shared_cluster","database_bound_plus_cluster_capacity"):
        return result("UNSCOPED","unknown_database_measurement_scope")
    waits, locks, delay, util, contended=(p.get(k) for k in (
        "lock_waiting_queries","ungranted_locks","max_lock_wait_seconds","connection_utilization","contended",
    ))
    if (p.get("reachable") is not True or not _count(waits) or not _count(locks)
            or not _nonnegative(delay) or not _nonnegative(util) or type(contended) is not bool
            or ((waits or locks) and not contended)
            or delay > 0 and not waits):
        return result("INVALID","inconsistent_database_lock_measurement")
    if scope == "database_bound_plus_cluster_capacity":
        database=p.get("database_name")
        own,active,cluster,maxconn,shared,cluster_util=(p.get(k) for k in (
            "total_connections","active_connections","cluster_connections","max_connections",
            "shared_ungranted_locks","cluster_connection_utilization",
        ))
        if (not isinstance(database,str) or not database or len(database)>128 or not database.isprintable()
                or not all(_count(v) for v in (own,active,cluster,maxconn,shared))
                or maxconn==0 or active>own or own>cluster or waits>own
                or not _nonnegative(cluster_util)
                or abs(util-round(own/maxconn,4))>1e-8
                or abs(cluster_util-round(cluster/maxconn,4))>1e-8
                or contended != bool(waits or locks or cluster_util>=.85)):
            return result("INVALID","inconsistent_database_and_cluster_counters")
    # The gateway's compact shared_cluster scope still carries genuine
    # database-specific local lock counts, but not a local connection quota.
    # Its overall contended flag includes cluster connection pressure.
    if waits or locks:
        return result("POSITIVE","database_bound_lock_acquisition",5.0+min(2.0,delay*.5))
    if contended:
        return result("UNSCOPED","shared_cluster_capacity_not_localized")
    return result("NEGATIVE","no_local_lock_wait_observed")


def _queue_measurement(p: Mapping[str,Any]) -> TypedLocalMeasurement | None:
    keys=("queue_capacity","enqueue_attempt_count","blocked_enqueue_count","failed_enqueue_count")
    if not any(k in p for k in keys):
        return None
    def result(status, detail, strength=0.0):
        return TypedLocalMeasurement("resource_pressure",status,detail,strength)

    capacity,total,blocked,failed=(p.get(k) for k in keys)
    depth,wait,sat=(p.get(k) for k in ("queue_depth","queue_wait_ms","saturated"))
    if (not all(_count(v) for v in (capacity,total,blocked,failed,depth))
            or capacity==0 or total==0 or not 0<=failed<=blocked<=total
            or depth>capacity or type(sat) is not bool or not _nonnegative(wait)
            or blocked>0 and (depth!=capacity or wait<=0)
            or depth==capacity and not sat):
        return result("INVALID","inconsistent_bounded_queue_counters")
    for key in ("cpu_utilization","memory_utilization","pool_utilization"):
        util=p.get(key)
        if util is not None and (not _nonnegative(util) or util>1):
            return result("INVALID","invalid_resource_utilization")
    if failed:
        # An actual terminal enqueue failed while the measured queue was at
        # capacity. This establishes local resource admission pressure, not
        # evidence that CPU, memory, another service or a user caused it.
        return result("POSITIVE","observed_failed_enqueue_at_queue_capacity",5.0)
    if sat or blocked:
        return result("UNSCOPED","saturation_or_recovered_wait_without_terminal_enqueue_failure")
    return result("NEGATIVE","observed_enqueue_without_local_admission_failure")



_REVISION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_CONFIG_MEASUREMENT_KEYS = frozenset({
    "config_measurement_available", "configuration_measurement_scope",
    "expected_loaded_revision", "observed_loaded_revision",
})


def _config_measurement(record: Receipt) -> TypedLocalMeasurement | None:
    p=record.payload
    if not _CONFIG_MEASUREMENT_KEYS.intersection(p):
        return None
    expected,observed,mismatch=(p.get(k) for k in (
        "expected_loaded_revision","observed_loaded_revision","config_mismatch",
    ))
    version=record.target_version
    if (record.source_id!="ops.config" or record.availability!="OBSERVED"
            or not isinstance(version,str) or not 0<len(version)<=256
            or not version.isprintable() or version!=version.strip()
            or p.get("config_measurement_available") is not True
            or p.get("configuration_measurement_scope")!="registered_loaded_revision"
            or not isinstance(expected,str) or _REVISION_ID.fullmatch(expected) is None
            or not isinstance(observed,str) or _REVISION_ID.fullmatch(observed) is None
            or type(mismatch) is not bool or mismatch!=(expected!=observed)
            or p.get("change_detected") is not None or p.get("changed_at") is not None):
        return TypedLocalMeasurement("configuration_mismatch","INVALID","invalid_registered_loaded_revision_measurement")
    if mismatch:
        # The registry-bound loaded revision differs from the measured
        # revision. This establishes identity mismatch, not whether a
        # deployment caused another symptom or when a change occurred.
        return TypedLocalMeasurement("configuration_mismatch","POSITIVE","observed_local_loaded_revision_mismatch",4.5)
    return TypedLocalMeasurement("configuration_mismatch","NEGATIVE","observed_local_loaded_revision_match")


def classify_pinned_local_measurement(record: Receipt) -> TypedLocalMeasurement | None:
    """Replay scoped database, queue and registered loaded-identity measurements."""
    if record.source_kind=="postgresql_observation":
        return _postgres_measurement(record.payload)
    if record.source_kind=="resource_queue_metrics":
        return _queue_measurement(record.payload)
    if record.source_kind=="deployment_config_change":
        return _config_measurement(record)
    return None


_LEGACY_NAMED_REVISION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/+@-]{0,255}")


def classify_explicit_legacy_config_point(record: Receipt) -> str | None:
    """Coherent named legacy expected/observed config point for head admission.

    Only the bounded actual comparison participates in current-head correction.
    Boolean-only legacy hints retain their old semantics. A loaded revision
    profile is evaluated by its own stronger pinned contract, never here.
    """
    if record.source_kind != "deployment_config_change" or record.availability != "OBSERVED":
        return None
    payload = record.payload
    if not isinstance(payload, dict) or _CONFIG_MEASUREMENT_KEYS.intersection(payload):
        return None
    expected, observed = payload.get("expected_version"), payload.get("observed_version")
    if not all(isinstance(value, str) and _LEGACY_NAMED_REVISION.fullmatch(value)
               for value in (expected, observed)):
        return None
    if payload.get("config_mismatch") is True and expected != observed:
        return "positive"
    if (payload.get("config_mismatch") is False and expected == observed
            and payload.get("change_detected") is False):
        return "negative"
    return None
