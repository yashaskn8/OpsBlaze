"""Primary structured DLP evidence admitted for read-only policy review."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,127}$"


class DataAccessObservation(BaseModel):
    """Privacy-preserving sensitive data access and movement observation (no raw PII)."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    event_id: str = Field(pattern=_SAFE_ID)
    tenant: str = Field(pattern=_SAFE_ID)
    asset: str = Field(pattern=_SAFE_ID)
    dataset_id: str = Field(pattern=_SAFE_ID)
    data_classification: Literal["public", "internal", "confidential", "restricted_pii_pci"]
    principal_hash: str = Field(pattern=_SAFE_ID)
    role_scope: Literal["read_only", "service", "analyst", "admin", "unknown"]
    action: Literal["read", "export", "bulk_query", "copy", "delete", "policy_check"]
    rows_accessed: int = Field(ge=0, le=10**9)
    bytes_transferred: int = Field(ge=0, le=10**14)
    destination_zone: Literal["internal_approved", "internal_unapproved", "external_unapproved", "backup_vault"]
    authorized_policy_match: bool = True
    observed_at: datetime


def data_access_ref(row: DataAccessObservation) -> str:
    return f"data:{row.asset}:{row.event_id}"


def admit_data_access(
    rows: Iterable[DataAccessObservation], tenant: str,
) -> tuple[dict[str, DataAccessObservation], set[str]]:
    """Collapse exact deliveries; neither side of a disputed reference can testify."""
    indexed: dict[str, DataAccessObservation] = {}
    conflicts: set[str] = set()
    for row in rows:
        if row.tenant != tenant:
            raise PermissionError("ASI03: cross-tenant data access record rejected")
        ref = data_access_ref(row)
        if ref in conflicts:
            continue
        if indexed.setdefault(ref, row) != row:
            # Also covers distinct (asset, event_id) pairs with a colon alias.
            del indexed[ref]
            conflicts.add(ref)
    return indexed, conflicts


def supported_access_signals(rec: DataAccessObservation) -> list[str]:
    """Observable policy predicates, not an assertion of data loss or compromise."""
    sigs: list[str] = []
    sensitive = rec.data_classification in ("confidential", "restricted_pii_pci")
    if sensitive and not rec.authorized_policy_match:
        sigs.append("data_access_policy_violation")
    if sensitive and (rec.rows_accessed >= 10_000 or rec.action in ("bulk_query", "export")) and rec.role_scope not in ("service", "admin"):
        sigs.append("sensitive_data_bulk_access_anomaly")
    if rec.destination_zone == "external_unapproved" and (sensitive or rec.bytes_transferred >= 10_000_000):
        sigs.append("abnormal_outbound_data_transfer")
    if rec.destination_zone == "internal_unapproved" and sensitive:
        sigs.append("unauthorized_internal_data_movement")
    return sigs


def approved_access_context_detail(rec: DataAccessObservation) -> str | None:
    """Authorization applies to this exact access; it cannot explain another record."""
    if (rec.authorized_policy_match and rec.destination_zone in ("internal_approved", "backup_vault")
            and not supported_access_signals(rec)):
        return f"policy_approved_{rec.destination_zone}_access"
    return None


def access_claim_supported(
    claim: Mapping[str, Any], cite: str, target: str, tenant: str,
    primary: DataAccessObservation | None,
) -> bool:
    """Recompute from the primary, not from another analytical role's conclusion."""
    if (not isinstance(primary, DataAccessObservation) or primary.tenant != tenant or primary.asset != target
            or data_access_ref(primary) != cite or claim.get("category") != "suspicious_observation"
            or claim.get("citations") not in ([cite], (cite,))):
        return False
    # A true signal for another record on this asset does not qualify this claim.
    for field in ("asset", "dataset_id", "principal_hash", "data_classification", "rows_accessed", "bytes_transferred"):
        proposed, observed = claim.get(field), getattr(primary, field)
        if type(proposed) is not type(observed) or proposed != observed:
            return False
    signals = claim.get("signals")
    supported = supported_access_signals(primary)
    return (isinstance(signals, (list, tuple)) and 0 < len(signals) <= len(supported)
            and all(isinstance(item, str) and item in supported for item in signals)
            and len(set(signals)) == len(signals))
