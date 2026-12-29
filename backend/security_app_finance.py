"""Workstream 2: Independent Application, Identity, and Financial Transaction Security Agents.

Implements strictly read-only, privacy-preserving defensive intelligence for:
- Agent 05: Identity Intelligence (hardened)
- Agent 13: Application and API Security (new)
- Agent 16: Financial Transaction Intelligence (new, strictly non-mutating)

Safety invariants:
- Zero live exploitation or offensive automation.
- Zero fund transfer, balance modification, or autonomous transaction blocking authority.
- Pseudonymized identifiers only; cross-tenant telemetry is rejected fail-closed.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import re
import time
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from heapq import heappop, heappush
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from backend.agent_evidence_admission import utc_instant
from backend.agentic_contracts import AgentOutput
from backend.identity_evidence import credential_pattern_times, unique_observations
from backend.security_ingest import AnySecurityEvent
from backend.supply_chain_intel import ServiceAccountRecord

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,127}$"


class ApplicationApiObservation(BaseModel):
    """Privacy-minimized application & API gateway defensive telemetry record."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)

    event_id: str = Field(pattern=_SAFE_ID)
    tenant: str = Field(pattern=_SAFE_ID)
    service: str = Field(pattern=_SAFE_ID)
    endpoint_class: Literal["public", "standard", "sensitive_account", "admin", "transfer"]
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    status_code: int = Field(ge=100, le=599)
    principal_hash: str = Field(pattern=_SAFE_ID)
    session_id: str = Field(pattern=_SAFE_ID)
    source_ip_hash: str = Field(pattern=_SAFE_ID)
    latency_ms: float = Field(ge=0.0, le=3600000.0)
    object_id_hash: str | None = Field(default=None, pattern=_SAFE_ID)
    authz_decision: Literal["allow", "deny", "policy_violation"] = "allow"
    observed_at: AwareDatetime


class FinancialTransactionObservation(BaseModel):
    """Anonymized/synthetic financial transaction telemetry record (read-only analysis)."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)

    txn_id: str = Field(pattern=_SAFE_ID)
    tenant: str = Field(pattern=_SAFE_ID)
    account_hash: str = Field(pattern=_SAFE_ID)
    counterparty_hash: str | None = Field(default=None, pattern=_SAFE_ID)
    session_id: str | None = Field(default=None, pattern=_SAFE_ID)
    principal_hash: str | None = Field(default=None, pattern=_SAFE_ID)
    amount: float = Field(ge=-1e12, le=1e12)
    currency: str | None = Field(default=None, min_length=3, max_length=8)
    channel: Literal["api", "mobile", "batch", "atm", "wire"] | None = None
    txn_type: Literal["payment", "transfer", "withdrawal", "reversal", "settlement"] | None = None
    # Absent verification is not a verified session or absence of exception.
    mfa_verified: bool | None = None
    documented_exception: Literal[
        "none", "approved_travel", "scheduled_payroll", "merchant_settlement"
    ] | None = None
    expected_ledger_delta: float | None = Field(default=None, ge=-1e15, le=1e15)
    observed_ledger_delta: float | None = Field(default=None, ge=-1e15, le=1e15)
    sequence_no: int | None = Field(default=None, ge=1)
    # Optional source observation granularity (interval ending at observed_at).
    # Retain the original precise timestamp contract when legacy senders omit it.
    time_precision_seconds: int | None = Field(default=None, ge=1, le=31 * 86400)
    observed_at: AwareDatetime
    integrity_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def compute_transaction_integrity_digest(raw: dict[str, Any]) -> str:
    """Hash the existing wire representation, independent of the host timezone.

    Keep the stated offset (and UTC's established Z spelling) just as the
    FinancialTransactionObservation JSON serializer does. Reinterpreting a
    valid aware value in the machine's local timezone produces false mismatches
    between the creation and review of otherwise unchanged observations.
    """
    body: dict[str, Any] = {}
    for k, v in sorted(raw.items()):
        if k == "integrity_sha256" or (k == "time_precision_seconds" and v is None):
            continue
        if isinstance(v, datetime):
            if v.tzinfo is None or v.utcoffset() is None:
                raise ValueError("financial observation timestamp requires a timezone")
            body[k] = v.isoformat().replace("+00:00", "Z")
        elif k == "observed_at" and isinstance(v, str):
            body[k] = v.replace("+00:00", "Z")
        else:
            body[k] = v
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


@dataclass(frozen=True)
class FinancialAdmission:
    """Digest-checked behavioral population and separate integrity receipt.

    Exact duplicates include equivalent time encodings of the same digest-checked
    observation; every other field, including the UTC instant, must agree.
    """
    valid: tuple[FinancialTransactionObservation, ...]
    integrity_failures: tuple[str, ...]
    received: int
    unique_identities_inspected: int
    exact_duplicates_collapsed: int
    quarantined_deliveries: int
    ambiguous_references: int


def transaction_ref(record: FinancialTransactionObservation) -> str:
    return f"txn:{record.account_hash}:{record.txn_id}"


def _financial_utc(value: object) -> datetime:
    """Use elapsed UTC time, not local wall-clock equality or ordering."""
    instant = utc_instant(value)
    if instant is None:
        raise ValueError("financial observation timestamp requires a representable timezone-aware instant")
    return instant


def admit_financial_observations(
    records: list[FinancialTransactionObservation] | None, tenant: str,
) -> FinancialAdmission:
    """Do not let re-delivery, altered checksums or ambiguous wire IDs become activity.

    A transaction identity is scoped to tenant and observed account. The same
    ID may legitimately be visible on two account ledgers. A conflicting
    version of one identity disqualifies its whole group, not whichever row
    happens to be last. Equivalent offset encodings may collapse only after
    each original wire digest has been verified. Bad receipts remain auditable.
    """
    rows = records or []
    if len(rows) > 50_000:
        raise ValueError("financial evidence exceeds 50,000 observations")
    groups: dict[tuple[str, str], dict[str, FinancialTransactionObservation]] = defaultdict(dict)
    group_sizes: Counter[tuple[str, str]] = Counter()
    bad: set[tuple[str, str]] = set()
    ambiguous: set[tuple[str, str]] = set()
    failures: set[str] = set()
    wire_owners: dict[str, tuple[str, str]] = {}
    invalid_shape = 0
    invalid_identity = 0
    known_identities: set[tuple[str, str]] = set()
    duplicates = 0
    for incoming in rows:
        if not isinstance(incoming, FinancialTransactionObservation):
            raise ValueError("invalid financial transaction record type")
        if incoming.tenant != tenant:
            raise PermissionError("ASI03: cross-tenant financial transaction rejected")
        raw_key = None
        if (isinstance(incoming.account_hash, str) and isinstance(incoming.txn_id, str)
                and re.fullmatch(_SAFE_ID, incoming.account_hash) and re.fullmatch(_SAFE_ID, incoming.txn_id)):
            raw_key = (incoming.account_hash, incoming.txn_id)
            known_identities.add(raw_key)
            ref = transaction_ref(incoming)
            owner = wire_owners.setdefault(ref, raw_key)
            if owner != raw_key:
                ambiguous.update((owner, raw_key))
        # model_copy/construct bypass the ordinary Pydantic validation route.
        try:
            row = FinancialTransactionObservation.model_validate(incoming.model_dump(mode="python"))
            instant = _financial_utc(row.observed_at)
            wire = row.model_dump(mode="json")
            # The digest must bind the instant actually used in analysis. Some
            # datetime serializers lose subminute offset precision; a valid
            # checksum on a different UTC instant cannot bind its analysis time.
            if utc_instant(wire["observed_at"]) != instant:
                raise ValueError("serialized financial timestamp changes its UTC instant")
        except (ValueError, TypeError):
            invalid_shape += 1
            if raw_key is not None:
                bad.add(raw_key)
                failures.add(raw_key[1])
            else:
                invalid_identity += 1
                failures.add("invalid_financial_record_shape")
            continue
        key = (row.account_hash, row.txn_id)
        group_sizes[key] += 1
        digest_valid = compute_transaction_integrity_digest(wire) == row.integrity_sha256
        if not digest_valid:
            bad.add(key)
            failures.add(row.txn_id)
        else:
            # Fingerprint the verified semantic row, not its offset spelling.
            # Leave the actual admitted row and its verified wire digest intact.
            wire.pop("integrity_sha256")
            wire["observed_at"] = instant.isoformat()
        canonical = json.dumps(wire, sort_keys=True, separators=(",", ":"), allow_nan=False)
        fingerprint = ("valid:" if digest_valid else "invalid:") + hashlib.sha256(canonical.encode()).hexdigest()
        prior = groups[key].get(fingerprint)
        if prior is not None:
            duplicates += 1
            # Retain one deterministic original wire receipt, irrespective of
            # delivery order. A corrupt alternate encoding is never absorbed.
            if digest_valid and row.integrity_sha256 < prior.integrity_sha256:
                groups[key][fingerprint] = row
            continue
        groups[key][fingerprint] = row
    for key, variants in groups.items():
        if len(variants) > 1:
            bad.add(key)
            failures.add(f"duplicate_conflict:{key[1]}")
    for key in ambiguous:
        bad.add(key)
        failures.add(f"ambiguous_reference:{key[1]}")
    valid = tuple(sorted((next(iter(group.values())) for key, group in groups.items() if key not in bad),
                         key=lambda r: (_financial_utc(r.observed_at), r.account_hash, r.txn_id)))
    return FinancialAdmission(
        valid, tuple(sorted(failures)), len(rows), len(known_identities) + invalid_identity,
        duplicates, invalid_shape + sum(group_sizes[k] for k in bad), len(ambiguous),
    )


def _unique_api_observations(records: list[ApplicationApiObservation], tenant: str):
    if len(records) > 50_000:
        raise ValueError("API evidence exceeds 50,000 observations")
    unique: dict[str, ApplicationApiObservation] = {}
    for record in records:
        if record.tenant != tenant:
            raise PermissionError("cross-tenant API observation rejected")
        ref = f"{record.service}:{record.event_id}"
        if ref in unique:
            prior = unique[ref]
            if (prior.service, prior.event_id) != (record.service, record.event_id):
                raise ValueError("ambiguous serialized API evidence reference")
            if prior != record:
                raise ValueError("conflicting observations for one API evidence reference")
            continue
        unique[ref] = record
    return list(unique.values())


def analyze_identity_domain(
    *,
    tenant: str,
    investigation_id: str,
    events: list[AnySecurityEvent],
    service_accounts: list[ServiceAccountRecord] | None = None,
    api_observations: list[ApplicationApiObservation] | None = None,
    missing_sources: list[str] | None = None,
    audit_id: str = "audit-identity",
) -> tuple[dict[str, Any], AgentOutput]:
    """Agent 05: Independent identity, session, privilege, and service-account analyzer."""
    started = time.perf_counter()
    events = list(unique_observations(events, tenant=tenant))
    sa_list = service_accounts or []
    api_list = api_observations or []
    if len(sa_list) > 50_000 or len(api_list) > 50_000:
        raise ValueError("identity auxiliary input exceeds 50,000 observations")
    if any(s.tenant != tenant for s in sa_list) or any(a.tenant != tenant for a in api_list):
        raise PermissionError("ASI03: cross-tenant identity/API record rejected")

    id_events = [e for e in events if e.kind == "identity"]
    iam_cloud_events = [
        e for e in events
        if e.kind in ("cloud", "kubernetes")
        and e.action in ("iam_change", "rbac_change", "policy_violation", "config_change")
    ]
    all_relevant = id_events + iam_cloud_events
    refs = {f"event:{e.source}:{e.event_id}" for e in all_relevant}

    by_asset: dict[str, list[AnySecurityEvent]] = defaultdict(list)
    by_principal: dict[str, list[AnySecurityEvent]] = defaultdict(list)
    for ev in all_relevant:
        by_asset[ev.asset].append(ev)
        ph = getattr(ev, "principal_hash", None)
        if ph:
            by_principal[ph].append(ev)

    findings: list[dict[str, Any]] = []
    hypotheses: list[dict[str, Any]] = []
    counterevidence: list[dict[str, Any]] = []
    missing_info: list[str] = []
    conf_lims: list[str] = []

    if missing_sources:
        id_missing = [s for s in missing_sources if "idp" in s.lower() or "auth" in s.lower() or "identity" in s.lower()]
        if id_missing:
            missing_info.append(f"identity_telemetry_gap:{','.join(sorted(id_missing))}")
            conf_lims.append("missing_or_stale_identity_sources")
    if not id_events and api_list:
        missing_info.append("identity_provider_events_absent_while_api_active")
        conf_lims.append("no_direct_idp_corroboration")

    pattern_times = credential_pattern_times(all_relevant)
    pattern_assets = {asset for asset, _ in pattern_times}
    pattern_principals = {principal for _, principal in pattern_times}
    risk_since: dict[str, datetime] = {}
    for (_, principal), observed in pattern_times.items():
        risk_since[principal] = min(observed, risk_since.get(principal, observed))
    revoked_principals: set[str] = set()

    # Denials (including ordinary 401/403) are not authorization inconsistencies.
    # Index once: an alert must cite an explicit violation at or after a
    # successful authentication by that principal. Only the referenced API
    # service may receive the corresponding asset-level attribution.
    violations_by_principal: dict[str, list[ApplicationApiObservation]] = defaultdict(list)
    for record in _unique_api_observations(api_list, tenant):
        if record.authz_decision == "policy_violation":
            violations_by_principal[record.principal_hash].append(record)
    violation_refs_by_asset: dict[str, set[str]] = defaultdict(set)

    # Principal-centric session & multi-IP anomaly analysis
    for principal, pevs in sorted(by_principal.items()):
        ordered = sorted(pevs, key=lambda e: e.observed)
        ips = {e.peer for e in ordered if e.peer}
        auth_fails = [e for e in ordered if e.action in ("login", "mfa_challenge") and e.outcome == "failure"]
        auth_ok = [e for e in ordered if e.action in ("login", "mfa_challenge") and e.outcome == "success"]
        priv_changes = [e for e in ordered if e.action in ("privilege", "iam_change", "rbac_change")]
        revokes = [e for e in ordered if e.action == "token_revoke" and e.outcome == "success"]
        if revokes:
            revoked_principals.add(principal)

        p_signals: list[str] = []
        p_cites = sorted({f"event:{e.source}:{e.event_id}" for e in ordered})
        if len(auth_fails) >= 5 or (len(auth_fails) + len(auth_ok) >= 4 and len(auth_fails) / (len(auth_fails) + len(auth_ok)) >= 0.5):
            p_signals.append("authentication_anomaly")
        if any(e.outcome == "success" for e in priv_changes):
            p_signals.append("privilege_change")
        if len(ips) >= 3:
            p_signals.append("session_anomaly")
        if revokes:
            # A v2 IDP event identifies the principal, not the revoked token or
            # session. A later login or payment can belong to a new session.
            counterevidence.append({
                "subject": principal,
                "detail": "token_revocation_observed_no_session_reuse_established",
                "citations": sorted({f"event:{e.source}:{e.event_id}" for e in revokes}),
            })
        if principal in pattern_principals:
            p_signals.append("credential_compromise_pattern")

        # Cross-correlate with API authorization violations for this principal
        if auth_ok:
            first_success = auth_ok[0].observed
            violations = sorted(
                (a for a in violations_by_principal.get(principal, ())
                 if a.observed_at >= first_success),
                key=lambda a: (a.observed_at, a.service, a.event_id),
            )
            if violations:
                p_signals.append("authorization_inconsistency")
                api_citations = {f"api:{a.service}:{a.event_id}" for a in violations}
                refs.update(api_citations)
                p_cites.extend(sorted(api_citations)[:5])
                asset_success = {}
                for login in auth_ok:
                    asset_success.setdefault(login.asset, login.observed)
                for a in violations:
                    at = asset_success.get(a.service)
                    if at is not None and at <= a.observed_at:
                        violation_refs_by_asset[a.service].add(f"api:{a.service}:{a.event_id}")

        if p_signals:
            hypotheses.append({
                "hypothesis_id": f"hyp-id-{principal}",
                "subject": principal,
                "category": "suspicious_observation",
                "signals": p_signals,
                "citations": p_cites,
                "corroboration_sources": sorted({e.source for e in ordered}),
            })
        elif auth_ok and not auth_fails and len(ips) <= 1:
            counterevidence.append({
                "subject": principal,
                "detail": "consistent_single_source_successful_authentication",
                "citations": p_cites[:3],
            })

    # Asset-level aggregation (compatible with OMEGA IV-IX shape while genuinely independent)
    for asset, aevs in sorted(by_asset.items()):
        signals: list[str] = []
        auth_fails = [e for e in aevs if e.kind == "identity" and e.action in ("login", "mfa_challenge") and e.outcome == "failure"]
        id_only = [e for e in aevs if e.kind == "identity"]
        has_priv = any(e.action == "privilege" and e.outcome == "success" for e in id_only)
        if has_priv:
            signals.append("privilege_change")
        if len(auth_fails) >= 5 or (len(id_only) >= 4 and len(auth_fails) / len(id_only) >= 0.5):
            signals.append("authentication_anomaly")
        if asset in pattern_assets:
            signals.append("credential_compromise_pattern")
        if any(e.action in ("iam_change", "rbac_change", "config_change") for e in aevs):
            signals.append("unusual_config_change")
        if any(e.kind in ("cloud", "kubernetes") and (e.action == "policy_violation" or (e.action in ("iam_change", "rbac_change") and e.outcome == "failure")) for e in aevs):
            signals.append("cloud_security_anomaly")
        # A principal may use many assets. Principal-wide hypotheses do not
        # make each of them anomalous. Require local supporting observations.
        local_peers: dict[str, set[str]] = defaultdict(set)
        for event in aevs:
            principal = getattr(event, "principal_hash", None)
            if principal and event.peer:
                local_peers[principal].add(event.peer)
        if any(len(peers) >= 3 for peers in local_peers.values()):
            signals.append("session_anomaly")
        if any(e.action in ("iam_change", "rbac_change") and e.outcome == "success" for e in aevs):
            signals.append("privilege_change")
        asset_api_refs = violation_refs_by_asset.get(asset, set())
        if asset_api_refs:
            signals.append("authorization_inconsistency")
        if signals:
            findings.append({
                "asset": asset,
                "source": min({e.source for e in aevs}),
                "sources": sorted({e.source for e in aevs}),
                "category": "suspicious_observation",
                "signals": signals,
                "citations": sorted({f"event:{e.source}:{e.event_id}" for e in aevs} | asset_api_refs),
            })

    # No version/time or separate key ID: duplicate inventory deliveries carry
    # no new evidence. Normalize the unordered asset allow-list only.
    inventory: dict[str, ServiceAccountRecord] = {}
    for sa in sa_list:
        key = f"{sa.principal_hash}:{sa.asset}"
        normalized = sa.model_copy(update={"allowed_assets": tuple(sorted(set(sa.allowed_assets)))})
        if key in inventory:
            prior_sa = inventory[key]
            if (prior_sa.principal_hash, prior_sa.asset) != (sa.principal_hash, sa.asset):
                raise ValueError("ambiguous serialized service-account inventory reference")
            if prior_sa != normalized:
                raise ValueError("conflicting observations for one service-account inventory reference")
        inventory[key] = normalized

    access_by_principal: dict[str, dict[str, str]] = defaultdict(dict)
    if inventory:
        for principal, pevs in by_principal.items():
            destinations = {}
            for e in pevs:
                if e.outcome == "success" and e.action in ("login", "privilege", "iam_change", "rbac_change"):
                    ref = f"event:{e.source}:{e.event_id}"
                    destinations[e.asset] = min(ref, destinations.get(e.asset, ref))
            access_by_principal[principal] = dict(sorted(destinations.items()))
    sa_alerts: list[dict[str, Any]] = []
    for sa in inventory.values():
        issues: list[str] = []
        citations = [f"sa:{sa.principal_hash}:{sa.asset}"]
        if sa.role_scope in ("admin", "cluster_admin") and not sa.mfa_enforced:
            issues.append("privileged_service_account_without_mfa")
        if sa.key_age_days >= 180:
            issues.append(f"stale_service_account_key_{sa.key_age_days}d")
        omitted = 0
        if sa.allowed_assets:
            approved = set(sa.allowed_assets)
            access = access_by_principal.get(sa.principal_hash, {})
            n_outside = len(access) - sum(a in access for a in approved)
            # At most 64 allowed assets plus 5 examples are visited per record.
            examples = list(itertools.islice((a for a in access if a not in approved), 5))
            if examples:
                issues.append(f"service_account_out_of_scope_access:{','.join(examples)}")
                citations.extend(access[a] for a in examples)
                omitted = n_outside - len(examples)
        if issues:
            refs.update(citations)
            sa_alerts.append({
                "asset": sa.asset,
                "principal_hash": sa.principal_hash,
                "role_scope": sa.role_scope,
                "signals": ["service_account_misuse", *issues],
                "additional_out_of_scope_assets": omitted,
                "category": "suspicious_observation",
            })
            findings.append({
                "asset": sa.asset,
                "source": "service-account-inventory",
                "sources": ["service-account-inventory"],
                "category": "suspicious_observation",
                "signals": ["service_account_misuse"],
                "citations": citations,
            })

    if not all_relevant and not sa_list:
        status: Literal["completed", "abstained"] = "abstained"
        conf = 0.0
        conf_lims.append("no_identity_observations_in_window")
    else:
        status = "completed"
        conf = min(0.92, round(0.45 + 0.15 * min(3, len(findings)) - (0.20 if missing_info else 0.0), 3))
        if len(findings) == 0:
            conf = 0.75 if not missing_info else 0.35

    duration_ms = (time.perf_counter() - started) * 1000.0
    payload = {
        "signals": findings,
        "service_account_alerts": sa_alerts,
        # An observed pattern is a lead, never a confirmed identity compromise.
        "compromised_principals": [],
        "credential_risk_principals": sorted(pattern_principals),
        "identity_risk_since": {p: t.isoformat() for p, t in sorted(risk_since.items())},
        "revoked_principals": sorted(revoked_principals),
        "identity_telemetry_gaps": missing_info,
        "effect_authorized": False,
    }
    output = AgentOutput(
        agent_id="identity_intelligence",
        investigation_id=investigation_id,
        tenant=tenant,
        input_evidence_refs=tuple(sorted(refs)),
        observations=tuple(findings),
        hypotheses=tuple(hypotheses),
        counterevidence=tuple(counterevidence),
        confidence=max(0.0, conf),
        confidence_limitations=tuple(conf_lims),
        missing_information=tuple(missing_info),
        recommended_next_step=(
            "Correlate flagged principals with application API and financial transaction telemetry."
            if findings else "Maintain baseline identity telemetry monitoring."
        ),
        execution_status=status,
        audit_id=audit_id,
        duration_ms=round(duration_ms, 3),
    )
    return payload, output


def analyze_application_api_security(
    *,
    tenant: str,
    investigation_id: str,
    events: list[AnySecurityEvent],
    api_observations: list[ApplicationApiObservation] | None = None,
    audit_id: str = "audit-app-api",
) -> tuple[dict[str, Any], AgentOutput]:
    """Agent 13: Independent Application & API defensive intelligence."""
    started = time.perf_counter()
    events = list(unique_observations(events, tenant=tenant))
    api_obs = _unique_api_observations(api_observations or [], tenant)

    # Also inspect HTTP/WAF/log/trace events from canonical stream for seamless integration
    fallback_events = [
        e for e in events
        if (e.kind in ("firewall", "log", "trace") and getattr(e, "status_code", None) is not None)
        or (e.kind == "firewall" and e.action in ("rate_limit", "deny"))
    ]
    refs = tuple(sorted(
        {f"api:{a.service}:{a.event_id}" for a in api_obs}
        | {f"event:{e.source}:{e.event_id}" for e in fallback_events}
    ))

    findings: list[dict[str, Any]] = []
    hypotheses: list[dict[str, Any]] = []
    counterevidence: list[dict[str, Any]] = []
    missing_info: list[str] = []
    conf_lims: list[str] = []

    by_service: dict[str, list[ApplicationApiObservation]] = defaultdict(list)
    by_subject_service: dict[tuple[str, str], list[ApplicationApiObservation]] = defaultdict(list)
    for obs in api_obs:
        by_service[obs.service].append(obs)
        by_subject_service[obs.principal_hash, obs.service].append(obs)

    # 1. Require local, explicit evidence. A refused request cannot establish
    # granted access, and denial frequency is an observational risk cue only.
    for (principal, service), pobs in sorted(by_subject_service.items()):
        def ref(row):
            return f"api:{row.service}:{row.event_id}"

        p_cites = sorted(ref(o) for o in pobs)
        policy_viols = [o for o in pobs if o.authz_decision == "policy_violation"]
        authz_denies = [o for o in pobs if o.status_code in (401, 403) or o.authz_decision == "deny"]
        sensitive = {"sensitive_account", "transfer", "admin"}
        denied_objects = {}
        for o in pobs:
            if (o.object_id_hash and o.endpoint_class in sensitive
                    and (o.authz_decision in ("deny", "policy_violation") or o.status_code in (401, 403))):
                cite = ref(o)
                denied_objects[o.object_id_hash] = min(cite, denied_objects.get(o.object_id_hash, cite))
        sensitive_access = [
            o for o in policy_viols if o.endpoint_class in sensitive and 200 <= o.status_code < 300
        ]
        signal_citations: dict[str, list[str]] = {}
        if policy_viols:
            signal_citations["authorization_policy_violation"] = sorted(ref(o) for o in policy_viols)[:5]
        if len(denied_objects) >= 5:
            signal_citations["bola_object_enumeration_indicator"] = sorted(denied_objects.values())[:5]
        if sensitive_access:
            signal_citations["unexpected_sensitive_resource_access"] = sorted(ref(o) for o in sensitive_access)[:5]
        if len(authz_denies) >= 4:
            signal_citations["abnormal_api_usage"] = sorted(ref(o) for o in authz_denies)[:5]
        if signal_citations:
            cites = sorted({c for witnesses in signal_citations.values() for c in witnesses})
            p_sigs = list(signal_citations)
            finding = {
                "asset": service,
                "services": [service],
                "principal_hash": principal,
                "category": "suspicious_observation",
                "signals": p_sigs,
                "citations": cites,
                "signal_citations": signal_citations,
                "unique_observation_count": len(pobs),
                "denied_observation_count": len(authz_denies),
                "distinct_sensitive_denied_objects": len(denied_objects),
            }
            findings.append(finding)
            hypotheses.append({
                "hypothesis_id": f"hyp-api-{principal}-{service}",
                "subject": principal,
                **finding,
            })
        elif all(200 <= o.status_code < 400 and o.authz_decision == "allow" for o in pobs):
            counterevidence.append({
                "subject": principal,
                "service": service,
                "detail": "authorized_api_access_observed",
                "citations": p_cites[:3],
            })

    # 2. Service-level API availability vs security discrimination
    for svc, sobs in sorted(by_service.items()):
        s_cites = sorted(f"api:{o.service}:{o.event_id}" for o in sobs)
        n = len(sobs)
        server_errs = [o for o in sobs if o.status_code >= 500]
        lats = sorted(o.latency_ms for o in sobs)
        # Nearest-rank 95th percentile, 1-based. floor(0.95*n) as an
        # array index overstates tail latency for sample sizes divisible by 20.
        p95 = lats[(95 * n + 99) // 100 - 1] if n else 0.0
        if (n >= 4 and len(server_errs) / n >= 0.25) or p95 >= 1500.0:
            # Co-occurrence with authz evidence isn't an identified causal
            # link. Availability and security facts remain separate findings.
            cat = "operational_failure"
            findings.append({
                "asset": svc,
                "category": cat,
                "signals": ["api_availability_risk"],
                "p95_latency_ms": round(p95, 2),
                "server_error_ratio": round(len(server_errs) / n, 4),
                "citations": s_cites[:20],
            })
            if cat == "operational_failure":
                counterevidence.append({
                    "subject": svc,
                    "detail": "5xx_or_latency_establishes_availability_symptom_not_attack_cause",
                    "citations": s_cites[:5],
                })

    # 3. Fallback canonical WAF/gateway events if no structured API records for that asset
    covered_assets = set(by_service)
    by_fb: dict[str, list[AnySecurityEvent]] = defaultdict(list)
    for ev in fallback_events:
        by_fb[ev.asset].append(ev)
    for asset, fevs in sorted(by_fb.items()):
        if asset in covered_assets:
            continue
        denies = [e for e in fevs if e.action in ("deny", "rate_limit") or (getattr(e, "status_code", None) or 0) in (401, 403, 429)]
        errs5xx = [e for e in fevs if (getattr(e, "status_code", None) or 0) >= 500]
        sigs: list[str] = []
        if len(denies) >= 3 or any(e.action == "rate_limit" and (e.connections or 0) >= 200 for e in fevs):
            sigs.append("abnormal_api_usage")
        if errs5xx and not sigs:
            sigs.append("api_availability_risk")
        if sigs:
            cat = "suspicious_observation" if "abnormal_api_usage" in sigs else "operational_failure"
            findings.append({
                "asset": asset,
                "category": cat,
                "signals": sigs,
                "citations": sorted(f"event:{e.source}:{e.event_id}" for e in fevs[:20]),
            })

    if not api_obs and not fallback_events:
        status: Literal["completed", "abstained"] = "abstained"
        conf = 0.0
        missing_info.append("no_application_or_api_telemetry_in_window")
        conf_lims.append("application_api_telemetry_absent")
    else:
        status = "completed"
        if not api_obs:
            conf_lims.append("derived_from_edge_gateway_events_only_no_app_level_records")
        conf = min(0.92, round(0.50 + 0.14 * min(3, len(findings)), 3)) if findings else 0.72

    duration_ms = (time.perf_counter() - started) * 1000.0
    payload = {
        "findings": findings,
        "api_records_evaluated": len(api_obs),
        "gateway_fallback_events": len(fallback_events),
        "effect_authorized": False,
    }
    output = AgentOutput(
        agent_id="application_api_security",
        investigation_id=investigation_id,
        tenant=tenant,
        input_evidence_refs=refs,
        observations=tuple(findings),
        hypotheses=tuple(hypotheses),
        counterevidence=tuple(counterevidence),
        confidence=conf,
        confidence_limitations=tuple(conf_lims),
        missing_information=tuple(missing_info),
        recommended_next_step=(
            "Cross-check API authorization violations against identity sessions and backend dependencies."
            if findings else "No abnormal API usage observed; continue read-only monitoring."
        ),
        execution_status=status,
        audit_id=audit_id,
        duration_ms=round(duration_ms, 3),
    )
    return payload, output


# The incumbent numeric policy was qualified only on USD reference inputs.
# No cross-currency conversion or legal/payment compliance claim is inferred.
_FINANCE_WINDOW = timedelta(minutes=5)
_USD_RECON_TOLERANCE = Decimal("0.01")
_USD_WIRE_REVIEW = Decimal(10000)
_USD_PATTERN_LOW = Decimal(8000)
_USD_PATTERN_HIGH = Decimal(10000)
_USD_WINDOW_TOTAL = Decimal(50000)
_MAX_FINANCE_WITNESSES = 25


def _currency_label(value: str | None) -> str | None:
    return value if value is not None and len(value) == 3 and value.isascii() and value.isalpha() and value.isupper() else None


def _reconciled(record: FinancialTransactionObservation) -> bool | None:
    if (record.currency != "USD" or record.expected_ledger_delta is None
            or record.observed_ledger_delta is None):
        return None
    delta = Decimal(str(record.observed_ledger_delta)) - Decimal(str(record.expected_ledger_delta))
    return abs(delta) <= _USD_RECON_TOLERANCE


def _bounded_window_witness(rows: list[FinancialTransactionObservation]) -> list[str]:
    """A deterministic bounded extract; a chosen subset must actually satisfy its predicate."""
    return sorted({transaction_ref(row) for row in rows})


@dataclass(frozen=True, slots=True)
class _DescendingAmount:
    """Heap entry preserving the original descending amount/reference tie-break."""
    key: tuple[Decimal, str]
    row: FinancialTransactionObservation

    def __lt__(self, other: _DescendingAmount) -> bool:
        return self.key > other.key


def _largest_current_amounts(
    heap: list[_DescendingAmount], now: datetime, limit: int,
) -> list[FinancialTransactionObservation]:
    """At most ``limit`` highest live rows, with amortized expiry pruning.

    A failed early witness must not permanently disable later valid windows.
    The heap retains at most the bounded input size, expired elements can be
    removed only once, and each check examines at most 25 live heap entries.
    """
    chosen: list[_DescendingAmount] = []
    while heap and len(chosen) < limit:
        entry = heappop(heap)
        if now - _financial_utc(entry.row.observed_at) <= _FINANCE_WINDOW:
            chosen.append(entry)
    for entry in chosen:
        heappush(heap, entry)
    return [entry.row for entry in chosen]


def _activity_windows(rows: list[FinancialTransactionObservation]) -> tuple[
    dict[str, list[str]], list[str], bool
]:
    """One short, chronological scan per currency. Do not merge currencies or distant periods."""
    supported: dict[str, list[str]] = {}
    legitimate: list[str] = []
    unqualified_velocity = False
    by_currency: dict[str | None, list[FinancialTransactionObservation]] = defaultdict(list)
    for row in rows:
        by_currency[_currency_label(row.currency)].append(row)

    for currency, ordered in sorted(by_currency.items(), key=lambda item: item[0] or ""):
        ordered.sort(key=lambda row: (_financial_utc(row.observed_at), row.account_hash, row.txn_id))
        recent: deque[FinancialTransactionObservation] = deque()
        counterparties: Counter[str] = Counter()
        positive_total = Decimal(0)
        denied_mfa = 0
        structure_candidates = 0
        verified_documented = 0
        considered_amount = False
        considered_velocity = False
        amounts: list[_DescendingAmount] = []
        denied_rows: deque[FinancialTransactionObservation] = deque()
        denied_amounts: list[_DescendingAmount] = []
        # Monotone ceilings from the last failed, fully populated top-25
        # check: smallest top-25 amount and largest live denied amount.
        failed_amount_bound: tuple[Decimal, Decimal] | None = None
        # Same monotone argument for a legitimate amount-only witness: if
        # the highest 25 live positive amounts cannot establish the volume,
        # evictions and arrivals no larger than that old kth amount cannot
        # establish it either.
        failed_legitimate_floor: Decimal | None = None

        def qualifies_structure(row: FinancialTransactionObservation, bucket_currency: str | None) -> bool:
            return (
                bucket_currency == "USD" and row.txn_type in ("payment", "transfer", "withdrawal")
                and _USD_PATTERN_LOW <= Decimal(str(row.amount)) < _USD_PATTERN_HIGH
                and row.documented_exception == "none" and row.mfa_verified is False
            )

        def legit(row: FinancialTransactionObservation) -> bool:
            return row.documented_exception not in (None, "none") and row.mfa_verified is True and _reconciled(row) is True

        def update(row: FinancialTransactionObservation, sign: int,
                   bucket_currency: str | None, peer_counts: Counter[str]) -> None:
            nonlocal positive_total, denied_mfa, structure_candidates, verified_documented
            if row.counterparty_hash is not None:
                peer_counts[row.counterparty_hash] += sign
                if not peer_counts[row.counterparty_hash]:
                    del peer_counts[row.counterparty_hash]
            positive_total += sign * Decimal(str(row.amount))
            denied_mfa += sign * int(row.mfa_verified is False)
            structure_candidates += sign * int(qualifies_structure(row, bucket_currency))
            verified_documented += sign * int(legit(row))

        for row in ordered:
            # A signed reversal/unknown transaction type cannot be assumed to be a payment.
            # Report it as a data/semantic limitation, not a dollar-velocity contribution.
            if (row.time_precision_seconds is not None and row.time_precision_seconds > 1) or (
                    row.txn_type not in ("payment", "transfer", "withdrawal", "settlement") or row.amount <= 0):
                continue
            now = _financial_utc(row.observed_at)
            recent.append(row)
            update(row, 1, currency, counterparties)
            while recent and now - _financial_utc(recent[0].observed_at) > _FINANCE_WINDOW:
                update(recent.popleft(), -1, currency, counterparties)
            if currency == "USD" and not considered_amount:
                # Keep the amount proof index until an exact bounded monetary
                # witness has actually succeeded, not merely been attempted.
                amount = Decimal(str(row.amount))
                if failed_legitimate_floor is not None and amount > failed_legitimate_floor:
                    failed_legitimate_floor = None
                if failed_amount_bound is not None and (
                    amount > failed_amount_bound[0]
                    or (row.mfa_verified is False and amount > failed_amount_bound[1])
                ):
                    # A new denial may improve the constrained optimum without
                    # entering the overall top 25. Track both ceilings, even
                    # outside a currently qualifying total-volume window.
                    failed_amount_bound = None
                entry = _DescendingAmount((amount, transaction_ref(row)), row)
                heappush(amounts, entry)
                if row.mfa_verified is False:
                    denied_rows.append(row)
                    heappush(denied_amounts, entry)
                while denied_rows and now - _financial_utc(denied_rows[0].observed_at) > _FINANCE_WINDOW:
                    denied_rows.popleft()

            if structure_candidates >= 4 and "transaction_structuring_indicator" not in supported:
                witness = [item for item in recent if qualifies_structure(item, currency)][:4]
                supported["transaction_structuring_indicator"] = _bounded_window_witness(witness)
            count_velocity = len(recent) >= 6 and len(counterparties) >= 4
            total_velocity = currency == "USD" and positive_total >= _USD_WINDOW_TOTAL
            if (count_velocity or total_velocity) and verified_documented == len(recent) and not legitimate and not supported:
                # A legitimate unusual-window citation is still a claim about
                # actual observed behavior. Preserve the old prefix if it
                # establishes either qualifying predicate; otherwise find a
                # bounded witness that really does.
                if count_velocity or failed_legitimate_floor is None:
                    prefix = list(itertools.islice(recent, _MAX_FINANCE_WITNESSES))
                    prefix_count = len(prefix) >= 6 and len({
                        item.counterparty_hash for item in prefix if item.counterparty_hash is not None
                    }) >= 4
                    prefix_total = total_velocity and sum(
                        (Decimal(str(item.amount)) for item in prefix), Decimal(0)
                    ) >= _USD_WINDOW_TOTAL
                    if prefix_count or prefix_total:
                        legitimate = _bounded_window_witness(prefix)
                    elif count_velocity:
                        peers: dict[str, FinancialTransactionObservation] = {}
                        for item in recent:
                            if item.counterparty_hash is not None:
                                peers.setdefault(item.counterparty_hash, item)
                            if len(peers) == 4:
                                break
                        chosen_legitimate = {transaction_ref(item): item for item in peers.values()}
                        for item in recent:
                            chosen_legitimate.setdefault(transaction_ref(item), item)
                            if len(chosen_legitimate) >= 6:
                                break
                        legitimate = _bounded_window_witness(list(chosen_legitimate.values()))
                    elif total_velocity:
                        # No prior supported signal means the existing USD
                        # proof index has not been stopped/cleared. The highest
                        # 25 are the exact maximum positive bounded sum.
                        largest_legitimate = _largest_current_amounts(amounts, now, _MAX_FINANCE_WITNESSES)
                        if sum((Decimal(str(item.amount)) for item in largest_legitimate), Decimal(0)) >= _USD_WINDOW_TOTAL:
                            legitimate = _bounded_window_witness(largest_legitimate)
                        elif len(largest_legitimate) == _MAX_FINANCE_WITNESSES:
                            failed_legitimate_floor = Decimal(str(largest_legitimate[-1].amount))
                if not legitimate:
                    # Do not classify an unsupported bounded witness as
                    # evidence of legitimate unusual activity.
                    unqualified_velocity = True
            if total_velocity and not denied_mfa and verified_documented != len(recent):
                # Monetary-only unusual volume without denied MFA or documented
                # reconciled context is just as unresolved as count-velocity.
                # Do not emit fraud or quietly label the activity consistent.
                unqualified_velocity = True
            if count_velocity and not considered_velocity:
                if denied_mfa:
                    # Select four actually different counterparties, at least six actual
                    # observations, and one explicitly unverified-MFA transaction.
                    first_by_cp: dict[str, FinancialTransactionObservation] = {}
                    for item in recent:
                        if item.counterparty_hash is not None:
                            first_by_cp.setdefault(item.counterparty_hash, item)
                        if len(first_by_cp) == 4:
                            break
                    chosen = {transaction_ref(item): item for item in first_by_cp.values()}
                    failed = next(item for item in recent if item.mfa_verified is False)
                    chosen[transaction_ref(failed)] = failed
                    for item in recent:
                        chosen.setdefault(transaction_ref(item), item)
                        if len(chosen) >= 6:
                            break
                    supported.setdefault("abnormal_transaction_velocity", _bounded_window_witness(list(chosen.values())))
                    considered_velocity = True
                elif verified_documented != len(recent):
                    unqualified_velocity = True
            if total_velocity and denied_mfa and not considered_amount:
                # Limit the emitted witness to a subset which really establishes the
                # monetary predicate. Suppress the claim if that evidence cannot fit.
                if failed_amount_bound is not None:
                    # Neither the top-25 sum, top-24 sum, nor largest denied
                    # amount can exceed its failed-proof value under the
                    # guarded arrivals/evictions above. No new proof is possible.
                    continue
                largest = _largest_current_amounts(amounts, now, _MAX_FINANCE_WITNESSES)
                # Retain an already valid legacy witness and its ordering.
                oldest_failed = denied_rows[0]
                chosen = {transaction_ref(item): item for item in largest[:_MAX_FINANCE_WITNESSES - 1]}
                chosen[transaction_ref(oldest_failed)] = oldest_failed
                total = sum((Decimal(str(item.amount)) for item in chosen.values()), Decimal(0))
                if total < _USD_WINDOW_TOTAL:
                    # For positive amounts, the exact maximum over all subsets
                    # of <=25 rows containing a denial is the overall top 25
                    # if it includes a denial; otherwise top 24 plus the largest
                    # live denial. The oldest denial need not achieve this bound.
                    highest_failed, = _largest_current_amounts(denied_amounts, now, 1)
                    if any(item.mfa_verified is False for item in largest):
                        chosen = {transaction_ref(item): item for item in largest}
                    else:
                        chosen = {transaction_ref(item): item for item in largest[:_MAX_FINANCE_WITNESSES - 1]}
                        chosen[transaction_ref(highest_failed)] = highest_failed
                    total = sum((Decimal(str(item.amount)) for item in chosen.values()), Decimal(0))
                    if total < _USD_WINDOW_TOTAL and len(largest) == _MAX_FINANCE_WITNESSES:
                        failed_amount_bound = (Decimal(str(largest[-1].amount)), Decimal(str(highest_failed.amount)))
                if total >= _USD_WINDOW_TOTAL:
                    supported.setdefault("abnormal_transaction_velocity", _bounded_window_witness(list(chosen.values())))
                    considered_amount = True
                    amounts.clear()
                    denied_rows.clear()
                    denied_amounts.clear()
                else:
                    # This window could not establish the bounded monetary
                    # predicate. A later window with stronger evidence may.
                    unqualified_velocity = True
    return supported, legitimate, unqualified_velocity


def analyze_financial_transactions(
    *,
    tenant: str,
    investigation_id: str,
    transactions: list[FinancialTransactionObservation] | None = None,
    compromised_principals: set[str] | None = None,
    revoked_principals: set[str] | None = None,
    identity_risk_since: dict[str, str] | None = None,
    audit_id: str = "audit-financial-txn",
) -> tuple[dict[str, Any], AgentOutput]:
    """Agent 16: Read-only transaction integrity, operational reconciliation and supported behavioral review."""
    started = time.perf_counter()
    admission = admit_financial_observations(transactions, tenant)
    txns = list(admission.valid)
    if identity_risk_since is not None and len(identity_risk_since) > 50_000:
        raise ValueError("too many identity risk indicators")
    risk_times: dict[str, datetime] = {}
    for principal, text in (identity_risk_since or {}).items():
        if not isinstance(principal, str) or not 0 < len(principal) <= 128 or not isinstance(text, str) or len(text) > 64:
            raise ValueError("invalid identity risk indicator")
        instant = utc_instant(text)
        if instant is None:
            raise ValueError("identity risk timestamps require a representable timezone-aware instant")
        risk_times[principal] = instant
    refs = tuple(sorted(transaction_ref(t) for t in txns))

    findings: list[dict[str, Any]] = []
    hypotheses: list[dict[str, Any]] = []
    counterevidence: list[dict[str, Any]] = []
    missing: set[str] = set()
    limits: set[str] = {"rule_score_is_not_calibrated_probability"}
    legitimate_unusual_preserved: list[str] = []
    assessments: list[dict[str, Any]] = []
    if compromised_principals or revoked_principals:
        limits.add("unversioned_principal_claims_not_session_or_compromise_confirmation")
    if not admission.received:
        missing.add("financial_transaction_stream_absent")
        limits.add("no_financial_transaction_telemetry_in_window")
    if admission.integrity_failures or admission.quarantined_deliveries:
        limits.add("bad_or_ambiguous_transaction_receipts_quarantined")
        findings.append({
            "asset": "txn-service", "category": "monitoring_impairment",
            "signals": ["transaction_integrity_anomaly"], "citations": [],
            "quarantined_deliveries": admission.quarantined_deliveries,
            "can_block_transactions": False, "effect_authorized": False,
        })
        missing.add("reliable_transaction_receipts")

    by_account: dict[str, list[FinancialTransactionObservation]] = defaultdict(list)
    for txn in txns:
        by_account[txn.account_hash].append(txn)
    for account, ordered in sorted(by_account.items()):
        by_signal: dict[str, list[str]] = {}
        account_missing: set[str] = set()
        totals: dict[str, Decimal] = defaultdict(Decimal)
        for row in ordered:
            currency = _currency_label(row.currency)
            if currency is None:
                account_missing.add("currency_unit_unknown")
            else:
                totals[currency] += Decimal(str(row.amount))
            if currency != "USD":
                account_missing.add("qualified_currency_rule_absent")
            if row.mfa_verified is None:
                account_missing.add("mfa_evidence_absent")
            if row.documented_exception is None:
                account_missing.add("documented_exception_state_absent")
            if row.session_id is None or row.principal_hash is None:
                account_missing.add("session_or_principal_evidence_absent")
            if row.counterparty_hash is None:
                account_missing.add("counterparty_identity_absent")
            if row.channel is None or row.txn_type is None:
                account_missing.add("transaction_type_or_channel_absent")
            if _reconciled(row) is None:
                account_missing.add("qualified_reconciliation_evidence_absent")
            if row.sequence_no is None:
                account_missing.add("sequence_coverage_absent")
            if row.time_precision_seconds is not None and row.time_precision_seconds > 1:
                account_missing.add("source_time_resolution_insufficient_for_precise_behavioral_window")

        # A gap in a partial ledger window is not evidence of tampering.
        seqs = sorted({t.sequence_no for t in ordered if t.sequence_no is not None})
        if any(b - a > 1 for a, b in itertools.pairwise(seqs)):
            account_missing.add("sequence_gap_requires_complete_ledger")
        recon_bad = [t for t in ordered if _reconciled(t) is False]
        if recon_bad:
            # Verified arithmetic mismatch is an operational observation, not a fraud label.
            by_signal["reconciliation_anomaly"] = _bounded_window_witness(recon_bad[:_MAX_FINANCE_WITNESSES])

        contextual = [
            t for t in ordered if t.principal_hash in risk_times
            and _financial_utc(t.observed_at) - risk_times[t.principal_hash] >= timedelta(seconds=t.time_precision_seconds or 0)
        ]
        if contextual:
            by_signal["account_session_inconsistency"] = _bounded_window_witness(contextual[:_MAX_FINANCE_WITNESSES])
            limits.add("time_qualified_principal_risk_is_not_same_session_reuse_or_confirmed_compromise")
        # A qualified USD rule requires explicit MFA failure, not a missing MFA value.
        wires = [t for t in ordered if t.currency == "USD" and t.channel == "wire"
                 and t.amount >= float(_USD_WIRE_REVIEW) and t.mfa_verified is False
                 and t.txn_type in ("payment", "transfer", "withdrawal")]
        if wires:
            by_signal["financial_business_rule_violation"] = _bounded_window_witness(wires[:_MAX_FINANCE_WITNESSES])
        if any(t.txn_type == "reversal" or t.amount <= 0 for t in ordered):
            limits.add("signed_amount_or_reversal_requires_transaction_semantics_not_automatic_suspicion")
        window_signals, legitimate, unqualified_velocity = _activity_windows(ordered)
        by_signal.update(window_signals)
        if unqualified_velocity:
            limits.add("unusual_volume_without_sufficient_corroboration")
            account_missing.add("activity_baseline_or_complete_corroboration_absent")
        if legitimate and not by_signal:
            legitimate_unusual_preserved.append(account)
            counterevidence.append({
                "subject": account, "detail": "documented_legitimate_activity_with_mfa_and_reconciliation",
                "citations": legitimate,
            })

        # Separate operational and behavioral evidence. Do not lend an unrelated
        # reconciled transaction or mere amount count to a security hypothesis.
        total = float(next(iter(totals.values()))) if len(totals) == 1 and all(_currency_label(t.currency) for t in ordered) else None
        monetary = {currency: str(value) for currency, value in sorted(totals.items())}
        for category, signal_names in (
            ("suspicious_observation", sorted(set(by_signal) - {"reconciliation_anomaly"})),
            ("operational_failure", ["reconciliation_anomaly"] if recon_bad else []),
        ):
            if not signal_names:
                continue
            cite_map = {sig: by_signal[sig] for sig in signal_names}
            cites = sorted({cite for sig in signal_names for cite in cite_map[sig]})
            item = {
                "asset": "txn-service", "account_hash": account, "category": category,
                "signals": signal_names, "signal_evidence_refs": cite_map,
                "transaction_count": len(ordered), "total_amount": total,
                "total_amount_by_currency": monetary, "citations": cites,
                "can_block_transactions": False, "effect_authorized": False,
            }
            findings.append(item)
            if category == "suspicious_observation":
                hypotheses.append({"hypothesis_id": f"hyp-fin-{account}", "subject": account,
                                   "asset": "txn-service", "category": category,
                                   "signals": signal_names, "signal_evidence_refs": cite_map, "citations": cites})
        if not by_signal and not legitimate and not account_missing:
            counterevidence.append({"subject": account, "detail": "consistent_reconciliation_observations_no_supported_behavioral_anomaly",
                                    "citations": sorted(transaction_ref(t) for t in ordered[:3])})
        assessments.append({"account_hash": account, "valid_transaction_count": len(ordered),
                            "total_amount": total, "total_amount_by_currency": monetary,
                            "missing_information": sorted(account_missing)})
        missing.update(account_missing)

    substantive_findings = [f for f in findings if f["category"] in ("suspicious_observation", "operational_failure")]
    status: Literal["completed", "abstained"] = "completed" if txns and (substantive_findings or not missing) else "abstained"
    conf = min(0.93, round(0.55 + 0.12 * min(3, len(substantive_findings)), 3)) if substantive_findings else (0.80 if status == "completed" else 0.0)
    duration_ms = (time.perf_counter() - started) * 1000.0
    payload = {
        "findings": findings,
        "transactions_received": admission.received,
        "transactions_evaluated": admission.unique_identities_inspected,
        "behavioral_transactions_evaluated": len(txns),
        "exact_duplicates_collapsed": admission.exact_duplicates_collapsed,
        "quarantined_deliveries": admission.quarantined_deliveries,
        "ambiguous_references": admission.ambiguous_references,
        "account_assessments": assessments,
        "assessment_state": "abstained" if status == "abstained" else "partial" if missing else "complete_within_supplied_contract",
        "legitimate_unusual_preserved": legitimate_unusual_preserved,
        "integrity_failures": list(admission.integrity_failures),
        "can_transfer_funds": False, "can_modify_balances": False,
        "can_block_transactions": False, "effect_authorized": False,
    }
    out = AgentOutput(
        agent_id="financial_transaction_intelligence", investigation_id=investigation_id, tenant=tenant,
        input_evidence_refs=refs, observations=tuple(findings), hypotheses=tuple(hypotheses),
        counterevidence=tuple(counterevidence), confidence=conf,
        confidence_limitations=tuple(sorted(limits)), missing_information=tuple(sorted(missing)),
        recommended_next_step=(
            "Escalate supported financial or reconciliation observations for human review (no autonomous blocking)."
            if substantive_findings else "Collect missing or unreliable transaction evidence before drawing conclusions."
            if status == "abstained" else "Continue read-only monitoring; no supported anomaly in assessed records."
        ),
        execution_status=status, audit_id=audit_id, duration_ms=round(duration_ms, 3),
    )
    return payload, out
