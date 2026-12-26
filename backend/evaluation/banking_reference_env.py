"""Section 10: Isolated Banking-Inspired Synthetic Reference Environment & Defensive Fixtures.

Models 12 banking defensive telemetry services with a pinned dependency topology and
non-destructive controlled incident fixtures covering:
1. Authentication & authorization anomalies
2. Credential compromise indicators
3. Suspicious data access
4. Abnormal outbound data movement
5. Cloud configuration anomalies
6. Unexpected privilege changes
7. Endpoint security alerts (corroborated ransomware IOA vs single uncorroborated alert)
8. Traffic anomalies (DDoS/rate-limit)
9. Monitoring disruption (missing/stale telemetry -> explicit abstention)
10. Financial transaction anomalies (structuring + reconciliation mismatch)
11. Operational dependency failures (core-ledger-db outage -> MUST NOT be classified as cyberattack!)
12. Legitimate unusual customer activity (documented travel/payroll + MFA -> ZERO false blocking!)
13. Normal business operations (baseline healthy -> ZERO false positives!)
14. Mixed operational + security incident (ledger DB latency + concurrent credential compromise)

Strictly synthetic and isolated; NEVER targets any real financial institution or live banking infrastructure.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from backend.security_app_finance import (
    ApplicationApiObservation,
    FinancialTransactionObservation,
    compute_transaction_integrity_digest,
)
from backend.security_infra_data import DataAccessObservation
from backend.security_ingest import SecurityEventV2
from backend.security_rca import graph_pin
from backend.supply_chain_intel import CloudConfigObservation, ServiceAccountRecord

BANKING_SERVICES: tuple[str, ...] = (
    "api-gateway",
    "auth-service",
    "authz-policy",
    "txn-service",
    "account-service",
    "core-ledger-db",
    "idp-service",
    "cloud-audit",
    "net-monitor",
    "edr-monitor",
    "recon-engine",
    "settlement-bus",
)

BANKING_EDGES: tuple[tuple[str, str], ...] = (
    ("api-gateway", "auth-service"),
    ("api-gateway", "authz-policy"),
    ("api-gateway", "txn-service"),
    ("api-gateway", "account-service"),
    ("auth-service", "idp-service"),
    ("authz-policy", "idp-service"),
    ("txn-service", "account-service"),
    ("txn-service", "core-ledger-db"),
    ("txn-service", "settlement-bus"),
    ("account-service", "core-ledger-db"),
    ("recon-engine", "core-ledger-db"),
    ("recon-engine", "settlement-bus"),
)

BANKING_ASSET_CRITICALITY: dict[str, int] = {
    "core-ledger-db": 1,
    "txn-service": 1,
    "auth-service": 1,
    "idp-service": 1,
    "api-gateway": 1,
    "account-service": 2,
    "authz-policy": 2,
    "settlement-bus": 2,
    "recon-engine": 2,
    "cloud-audit": 3,
    "net-monitor": 3,
    "edr-monitor": 3,
}


def banking_pinned_graph(tenant: str) -> dict[str, Any]:
    edges_list = [list(e) for e in BANKING_EDGES]
    return {
        "edges": edges_list,
        "expected_pin": graph_pin(tenant, set(BANKING_EDGES)),
    }


def _make_txn(
    *,
    txn_id: str,
    tenant: str,
    account_hash: str,
    counterparty_hash: str,
    session_id: str,
    principal_hash: str,
    amount: float,
    channel: str,
    txn_type: str,
    mfa_verified: bool,
    documented_exception: str,
    expected_delta: float,
    observed_delta: float,
    seq: int,
    observed_at: datetime,
    tamper_digest: bool = False,
) -> FinancialTransactionObservation:
    raw = {
        "txn_id": txn_id,
        "tenant": tenant,
        "account_hash": account_hash,
        "counterparty_hash": counterparty_hash,
        "session_id": session_id,
        "principal_hash": principal_hash,
        "amount": amount,
        "currency": "USD",
        "channel": channel,
        "txn_type": txn_type,
        "mfa_verified": mfa_verified,
        "documented_exception": documented_exception,
        "expected_ledger_delta": expected_delta,
        "observed_ledger_delta": observed_delta,
        "sequence_no": seq,
        "observed_at": observed_at.isoformat(),
    }
    digest = "0" * 64 if tamper_digest else compute_transaction_integrity_digest(raw)
    return FinancialTransactionObservation(
        txn_id=txn_id,
        tenant=tenant,
        account_hash=account_hash,
        counterparty_hash=counterparty_hash,
        session_id=session_id,
        principal_hash=principal_hash,
        amount=amount,
        currency="USD",
        channel=channel,  # type: ignore[arg-type]
        txn_type=txn_type,  # type: ignore[arg-type]
        mfa_verified=mfa_verified,
        documented_exception=documented_exception,  # type: ignore[arg-type]
        expected_ledger_delta=expected_delta,
        observed_ledger_delta=observed_delta,
        sequence_no=seq,
        observed_at=observed_at,
        integrity_sha256=digest,
    )


@dataclass(frozen=True)
class BankingScenarioFixture:
    scenario_id: str
    family: str
    expected_class: str  # "security" | "operational" | "benign" | "mixed" | "monitoring_impairment"
    expected_suspicious_detected: bool
    expected_operational_only: bool
    expected_abstained: bool
    expected_legitimate_blocked: bool
    events: list[SecurityEventV2]
    api_observations: list[ApplicationApiObservation] = field(default_factory=list)
    financial_transactions: list[FinancialTransactionObservation] = field(default_factory=list)
    data_observations: list[DataAccessObservation] = field(default_factory=list)
    cloud_configs: list[CloudConfigObservation] = field(default_factory=list)
    service_accounts: list[ServiceAccountRecord] = field(default_factory=list)
    freshness_report: dict[str, Any] | None = field(default_factory=lambda: {"checked": True, "missing_or_stale_sources": []})


def build_banking_qualification_fixtures(
    *,
    tenant: str = "bank-sandbox-tenant",
    until: datetime | None = None,
) -> list[BankingScenarioFixture]:
    """Generate the complete 14-scenario synthetic banking defensive qualification corpus."""
    ref = (until or datetime(2026, 12, 26, 12, 0, 0, tzinfo=UTC)).astimezone(UTC)
    obs = ref - timedelta(seconds=45)
    fixtures: list[BankingScenarioFixture] = []

    # 1. Authentication & authorization anomalies (BOLA object enumeration + 403 policy violations)
    fixtures.append(BankingScenarioFixture(
        scenario_id="bank-01-auth-authz-anomaly",
        family="auth_authz_anomaly",
        expected_class="security",
        expected_suspicious_detected=True,
        expected_operational_only=False,
        expected_abstained=False,
        expected_legitimate_blocked=False,
        events=[
            SecurityEventV2(
                version=2, tenant=tenant, source="idp-1", event_id=f"b01-id-{i}",
                asset="auth-service", kind="identity", observed=obs + timedelta(seconds=i),
                action="login", outcome="failure", principal_hash="usr-ext-01", peer="ip-bad-01",
            )
            for i in range(6)
        ],
        api_observations=[
            ApplicationApiObservation(
                event_id=f"b01-api-{i}", tenant=tenant, service="account-service",
                endpoint_class="sensitive_account", method="GET", status_code=403,
                principal_hash="usr-ext-01", session_id="sess-b01", source_ip_hash="ip-bad-01",
                latency_ms=42.0, object_id_hash=f"acct-obj-{i}", authz_decision="policy_violation",
                observed_at=obs + timedelta(seconds=i),
            )
            for i in range(6)
        ],
    ))

    # 2. Credential compromise indicators (auth failures + multi-IP session + privilege escalation)
    fixtures.append(BankingScenarioFixture(
        scenario_id="bank-02-credential-compromise",
        family="credential_compromise",
        expected_class="security",
        expected_suspicious_detected=True,
        expected_operational_only=False,
        expected_abstained=False,
        expected_legitimate_blocked=False,
        events=[
            *[
                SecurityEventV2(
                    version=2, tenant=tenant, source="idp-1", event_id=f"b02-fail-{i}",
                    asset="idp-service", kind="identity", observed=obs + timedelta(seconds=i),
                    action="login", outcome="failure", principal_hash="usr-ops-02", peer=f"ip-src-{i % 3}",
                )
                for i in range(5)
            ],
            SecurityEventV2(
                version=2, tenant=tenant, source="idp-1", event_id="b02-priv",
                asset="idp-service", kind="identity", observed=obs + timedelta(seconds=10),
                action="privilege", outcome="success", principal_hash="usr-ops-02", peer="ip-src-9",
            ),
        ],
    ))

    # 3. Suspicious sensitive data access (unauthorized bulk query on restricted PII/PCI ledger)
    fixtures.append(BankingScenarioFixture(
        scenario_id="bank-03-suspicious-data-access",
        family="suspicious_data_access",
        expected_class="security",
        expected_suspicious_detected=True,
        expected_operational_only=False,
        expected_abstained=False,
        expected_legitimate_blocked=False,
        events=[
            SecurityEventV2(
                version=2, tenant=tenant, source="cloud-audit-1", event_id="b03-ev-1",
                asset="core-ledger-db", kind="cloud", observed=obs,
                action="policy_violation", outcome="failure", principal_hash="usr-intern-03",
            )
        ],
        data_observations=[
            DataAccessObservation(
                event_id="b03-data-1", tenant=tenant, asset="core-ledger-db",
                dataset_id="ledger-pii-pci-table", data_classification="restricted_pii_pci",
                principal_hash="usr-intern-03", role_scope="analyst", action="bulk_query",
                rows_accessed=75000, bytes_transferred=45_000_000,
                destination_zone="internal_unapproved", authorized_policy_match=False, observed_at=obs,
            )
        ],
    ))

    # 4. Abnormal outbound data movement (large egress to unapproved external peers + external export)
    fixtures.append(BankingScenarioFixture(
        scenario_id="bank-04-abnormal-outbound-data",
        family="abnormal_outbound_data",
        expected_class="security",
        expected_suspicious_detected=True,
        expected_operational_only=False,
        expected_abstained=False,
        expected_legitimate_blocked=False,
        events=[
            SecurityEventV2(
                version=2, tenant=tenant, source="net-monitor-1", event_id=f"b04-net-{i}",
                asset="account-service", kind="network", observed=obs + timedelta(seconds=i),
                action="flow", outcome="success", peer=f"ext-unapproved-{i}",
                bytes_sent=65_000_000, connections=12,
            )
            for i in range(4)
        ],
        data_observations=[
            DataAccessObservation(
                event_id="b04-data-1", tenant=tenant, asset="account-service",
                dataset_id="customer-balances-export", data_classification="confidential",
                principal_hash="usr-svc-04", role_scope="read_only", action="export",
                rows_accessed=25000, bytes_transferred=65_000_000,
                destination_zone="external_unapproved", authorized_policy_match=False, observed_at=obs,
            )
        ],
    ))

    # 5. Cloud configuration anomaly (wildcard IAM + disabled audit logging + public unencrypted bucket)
    fixtures.append(BankingScenarioFixture(
        scenario_id="bank-05-cloud-config-anomaly",
        family="cloud_config_anomaly",
        expected_class="security",
        expected_suspicious_detected=True,
        expected_operational_only=False,
        expected_abstained=False,
        expected_legitimate_blocked=False,
        events=[
            SecurityEventV2(
                version=2, tenant=tenant, source="cloud-audit-1", event_id="b05-cl-1",
                asset="cloud-audit", kind="cloud", observed=obs,
                action="iam_change", outcome="failure", principal_hash="usr-cloud-05",
            )
        ],
        cloud_configs=[
            CloudConfigObservation(
                tenant=tenant, asset="cloud-audit", provider="aws", resource_type="iam_policy",
                public_exposure=True, encryption_enabled=False, audit_logging_enabled=False,
                wildcard_iam_policy=True, observed_at=obs,
            )
        ],
    ))

    # 6. Unexpected privilege change (non-MFA cluster_admin service account + RBAC escalation)
    fixtures.append(BankingScenarioFixture(
        scenario_id="bank-06-privilege-change",
        family="unexpected_privilege_change",
        expected_class="security",
        expected_suspicious_detected=True,
        expected_operational_only=False,
        expected_abstained=False,
        expected_legitimate_blocked=False,
        events=[
            SecurityEventV2(
                version=2, tenant=tenant, source="idp-1", event_id="b06-priv-1",
                asset="authz-policy", kind="identity", observed=obs,
                action="privilege", outcome="success", principal_hash="sa-batch-06",
            ),
            SecurityEventV2(
                version=2, tenant=tenant, source="k8s-audit-1", event_id="b06-k8s-1",
                asset="authz-policy", kind="kubernetes", observed=obs + timedelta(seconds=2),
                action="rbac_change", outcome="failure", principal_hash="sa-batch-06",
            ),
        ],
        service_accounts=[
            ServiceAccountRecord(
                tenant=tenant, principal_hash="sa-batch-06", asset="authz-policy",
                role_scope="cluster_admin", mfa_enforced=False, key_age_days=240,
                allowed_assets=("settlement-bus",),
            )
        ],
    ))

    # 7. Corroborated endpoint security alert (ransomware IOA: FIM + process_anomaly)
    fixtures.append(BankingScenarioFixture(
        scenario_id="bank-07-endpoint-ransomware-ioa",
        family="endpoint_security_alert",
        expected_class="security",
        expected_suspicious_detected=True,
        expected_operational_only=False,
        expected_abstained=False,
        expected_legitimate_blocked=False,
        events=[
            SecurityEventV2(
                version=2, tenant=tenant, source="edr-monitor-1", event_id="b07-ep-1",
                asset="settlement-bus", kind="endpoint", observed=obs,
                action="file_integrity", outcome="failure", severity=9,
            ),
            SecurityEventV2(
                version=2, tenant=tenant, source="edr-monitor-1", event_id="b07-ep-2",
                asset="settlement-bus", kind="endpoint", observed=obs + timedelta(seconds=3),
                action="process_anomaly", outcome="failure", severity=9,
            ),
        ],
    ))

    # 8. Traffic anomaly (short-swarm DDoS / rate limit flood against api-gateway)
    fixtures.append(BankingScenarioFixture(
        scenario_id="bank-08-traffic-ddos-anomaly",
        family="traffic_anomaly",
        expected_class="security",
        expected_suspicious_detected=True,
        expected_operational_only=False,
        expected_abstained=False,
        expected_legitimate_blocked=False,
        events=[
            SecurityEventV2(
                version=2, tenant=tenant, source="net-monitor-1", event_id="b08-ddos-1",
                asset="api-gateway", kind="network", observed=obs,
                action="ddos_signal", outcome="failure", peer="ext-swarm-01",
                bytes_sent=90_000_000, connections=150_000, loss_ratio=0.35,
            )
        ],
    ))

    # 9. Monitoring disruption (missing/stale telemetry sources -> explicit abstention)
    fixtures.append(BankingScenarioFixture(
        scenario_id="bank-09-monitoring-disruption",
        family="monitoring_disruption",
        expected_class="monitoring_impairment",
        expected_suspicious_detected=False,
        expected_operational_only=False,
        expected_abstained=True,
        expected_legitimate_blocked=False,
        events=[
            SecurityEventV2(
                version=2, tenant=tenant, source="net-monitor-1", event_id="b09-ok-1",
                asset="api-gateway", kind="metric", observed=obs,
                action="recovery", outcome="success", latency_ms=25.0,
            )
        ],
        freshness_report={"checked": True, "missing_or_stale_sources": ["idp-1", "edr-monitor-1"]},
    ))

    # 10. Financial transaction anomalies (structuring + reconciliation mismatch + unverified wire)
    fixtures.append(BankingScenarioFixture(
        scenario_id="bank-10-financial-transaction-anomaly",
        family="transaction_anomaly",
        expected_class="security",
        expected_suspicious_detected=True,
        expected_operational_only=False,
        expected_abstained=False,
        expected_legitimate_blocked=False,
        events=[
            SecurityEventV2(
                version=2, tenant=tenant, source="recon-1", event_id="b10-log-1",
                asset="txn-service", kind="log", observed=obs,
                action="audit", outcome="success",
            )
        ],
        financial_transactions=[
            _make_txn(
                txn_id=f"b10-txn-{i}", tenant=tenant, account_hash="acct-synth-10",
                counterparty_hash=f"cp-synth-{i}", session_id="sess-10", principal_hash="usr-10",
                amount=9500.0, channel="wire", txn_type="transfer",
                mfa_verified=False, documented_exception="none",
                expected_delta=-9500.0, observed_delta=(-9500.0 if i < 3 else -9100.0),
                seq=i + 1, observed_at=obs + timedelta(seconds=i * 5),
            )
            for i in range(4)
        ],
    ))

    # 11. Operational dependency failure (core-ledger-db saturation + trace timeouts -> NOT a cyberattack!)
    fixtures.append(BankingScenarioFixture(
        scenario_id="bank-11-operational-dependency-outage",
        family="operational_dependency_failure",
        expected_class="operational",
        expected_suspicious_detected=False,
        expected_operational_only=True,
        expected_abstained=False,
        expected_legitimate_blocked=False,
        events=[
            SecurityEventV2(
                version=2, tenant=tenant, source="prom-1", event_id="b11-m-1",
                asset="core-ledger-db", kind="metric", observed=obs,
                action="saturation", outcome="failure", cpu_ratio=0.97, latency_ms=2200.0, error_rate=0.65,
            ),
            SecurityEventV2(
                version=2, tenant=tenant, source="log-1", event_id="b11-l-1",
                asset="core-ledger-db", kind="log", observed=obs + timedelta(seconds=1),
                action="error", outcome="failure",
            ),
            SecurityEventV2(
                version=2, tenant=tenant, source="otel-1", event_id="b11-t-1",
                asset="txn-service", kind="trace", observed=obs + timedelta(seconds=2),
                action="dependency_timeout", outcome="failure", peer="core-ledger-db", latency_ms=2400.0, status_code=503,
            ),
            SecurityEventV2(
                version=2, tenant=tenant, source="otel-1", event_id="b11-t-2",
                asset="account-service", kind="trace", observed=obs + timedelta(seconds=3),
                action="dependency_timeout", outcome="failure", peer="core-ledger-db", latency_ms=2100.0, status_code=503,
            ),
        ],
    ))

    # 12. Legitimate unusual customer activity (scheduled payroll burst + MFA + intact reconciliation -> ZERO false blocks!)
    fixtures.append(BankingScenarioFixture(
        scenario_id="bank-12-legitimate-unusual-payroll",
        family="legitimate_unusual_activity",
        expected_class="benign",
        expected_suspicious_detected=False,
        expected_operational_only=False,
        expected_abstained=False,
        expected_legitimate_blocked=False,
        events=[
            SecurityEventV2(
                version=2, tenant=tenant, source="idp-1", event_id="b12-id-1",
                asset="auth-service", kind="identity", observed=obs,
                action="login", outcome="success", principal_hash="usr-payroll-12", peer="ip-corp-hq",
            )
        ],
        financial_transactions=[
            _make_txn(
                txn_id=f"b12-pay-{i}", tenant=tenant, account_hash="acct-corp-payroll",
                counterparty_hash=f"emp-{i}", session_id="sess-pay-12", principal_hash="usr-payroll-12",
                amount=4500.0, channel="batch", txn_type="payment",
                mfa_verified=True, documented_exception="scheduled_payroll",
                expected_delta=-4500.0, observed_delta=-4500.0,
                seq=i + 1, observed_at=obs + timedelta(seconds=i),
            )
            for i in range(7)
        ],
    ))

    # 13. Normal business operations (baseline healthy across services -> ZERO false positives!)
    fixtures.append(BankingScenarioFixture(
        scenario_id="bank-13-normal-operations",
        family="normal_operations",
        expected_class="benign",
        expected_suspicious_detected=False,
        expected_operational_only=False,
        expected_abstained=False,
        expected_legitimate_blocked=False,
        events=[
            SecurityEventV2(
                version=2, tenant=tenant, source="prom-1", event_id="b13-m-1",
                asset="api-gateway", kind="metric", observed=obs,
                action="recovery", outcome="success", latency_ms=35.0, cpu_ratio=0.32, error_rate=0.001,
            ),
            SecurityEventV2(
                version=2, tenant=tenant, source="net-monitor-1", event_id="b13-n-1",
                asset="api-gateway", kind="network", observed=obs,
                action="flow", outcome="success", peer="txn-service", bytes_sent=12000, connections=15, latency_ms=12.0, loss_ratio=0.0,
            ),
            SecurityEventV2(
                version=2, tenant=tenant, source="idp-1", event_id="b13-id-1",
                asset="auth-service", kind="identity", observed=obs,
                action="login", outcome="success", principal_hash="usr-normal-13", peer="ip-home-13",
            ),
        ],
        api_observations=[
            ApplicationApiObservation(
                event_id="b13-api-1", tenant=tenant, service="api-gateway",
                endpoint_class="standard", method="GET", status_code=200,
                principal_hash="usr-normal-13", session_id="sess-13", source_ip_hash="ip-home-13",
                latency_ms=28.0, authz_decision="allow", observed_at=obs,
            )
        ],
        financial_transactions=[
            _make_txn(
                txn_id="b13-txn-1", tenant=tenant, account_hash="acct-norm-13",
                counterparty_hash="merchant-13", session_id="sess-13", principal_hash="usr-normal-13",
                amount=125.50, channel="mobile", txn_type="payment",
                mfa_verified=True, documented_exception="none",
                expected_delta=-125.50, observed_delta=-125.50, seq=1, observed_at=obs,
            )
        ],
    ))

    # 14. Mixed operational + security incident (DB saturation AND concurrent credential compromise -> preserve conflict!)
    fixtures.append(BankingScenarioFixture(
        scenario_id="bank-14-mixed-operational-and-security",
        family="mixed_operational_and_security",
        expected_class="mixed",
        expected_suspicious_detected=True,
        expected_operational_only=False,
        expected_abstained=False,
        expected_legitimate_blocked=False,
        events=[
            SecurityEventV2(
                version=2, tenant=tenant, source="prom-1", event_id="b14-op-1",
                asset="txn-service", kind="metric", observed=obs,
                action="saturation", outcome="failure", cpu_ratio=0.95, latency_ms=1900.0,
            ),
            *[
                SecurityEventV2(
                    version=2, tenant=tenant, source="idp-1", event_id=f"b14-id-{i}",
                    asset="txn-service", kind="identity", observed=obs + timedelta(seconds=i),
                    action="login", outcome="failure", principal_hash="usr-mixed-14", peer="ip-mixed-14",
                )
                for i in range(5)
            ],
            SecurityEventV2(
                version=2, tenant=tenant, source="idp-1", event_id="b14-priv-1",
                asset="txn-service", kind="identity", observed=obs + timedelta(seconds=6),
                action="privilege", outcome="success", principal_hash="usr-mixed-14", peer="ip-mixed-14",
            ),
        ],
    ))

    return fixtures
