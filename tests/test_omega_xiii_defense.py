"""Offline behavioral controls. No service, banking account or production effects."""

from datetime import UTC, datetime, timedelta

import pytest

from backend.archived_auth import auth_outcome
from backend.historical_incident_engine import (
    CompromiseAssessmentInput,
    classify_compromise_authority,
    detect_historical_log_window_anomaly,
)
from backend.identity_evidence import credential_pattern_assets
from backend.security_analytics import _detect_defensive_signals
from backend.security_app_finance import analyze_identity_domain
from backend.security_ingest import SecurityEventV2
from backend.vulnerability_intelligence import (
    DependencyQuery,
    OsvAffectedRange,
    PublishedAdvisorySpec,
    evaluate_advisory_applicability,
    evaluate_single_range,
)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("pam_unix(sshd:auth): authentication failure; synthetic details", "failure"),
        ("Failed publickey for example from synthetic address", "failure"),
        (
            "Disconnecting: Too many authentication failures for example",
            "failure_summary",
        ),
        (
            "message repeated 3 times: [ Failed password for example from local ]",
            "failure_summary",
        ),
        ("PAM 3 more authentication failures; sample", "failure_summary"),
        ("Invalid user example from sample", "unclassified"),
        (
            "reverse mapping checking getaddrinfo for sample failed - POSSIBLE BREAK-IN ATTEMPT!",
            "unclassified",
        ),
        ("Did not receive identification string from sample", "unclassified"),
        ("Debug log quotes the text Failed password for example", "unclassified"),
        ("Accepted publickey for example from local", "success"),
        ("a" * 16500, "unclassified"),
    ],
)
def test_archived_message_evidence(body, expected):
    assert auth_outcome(body) == expected


@pytest.mark.parametrize(
    ("shape", "pattern"),
    [
        ("linked", True),
        ("unrelated_subject", False),
        ("different_asset", False),
        ("prior_change", False),
        ("outside_window", False),
        ("revocation", False),
        ("denied_change", False),
        ("missing_subject", False),
        ("duplicate_evidence", False),
    ],
)
def test_inert_banking_identity_event_evidence(shape, pattern):
    base = datetime(2025, 1, 1, tzinfo=UTC)

    def event(eid, offset, **args):
        return SecurityEventV2(
            **(
                {
                    "version": 2,
                    "tenant": "fixture",
                    "asset": "payment-simulation",
                    "source": "idp-simulation",
                    "event_id": eid,
                    "observed": base + timedelta(seconds=offset),
                    "kind": "identity",
                    "action": "login",
                    "outcome": "failure",
                    "principal_hash": "subject-a",
                }
                | args
            )
        )

    failures = [event(f"f{i}", i) for i in range(5)]
    if shape == "duplicate_evidence":
        failures = [failures[0]] * 5
    change = event(
        "change",
        {"prior_change": -1, "outside_window": 305}.get(shape, 10),
        action="token_revoke" if shape == "revocation" else "privilege",
        outcome="failure" if shape == "denied_change" else "success",
        asset="other" if shape == "different_asset" else "payment-simulation",
        principal_hash={"unrelated_subject": "subject-b", "missing_subject": None}.get(
            shape, "subject-a"
        ),
    )
    sequence = failures + [change]
    match = credential_pattern_assets(sequence)
    assert bool(match) == pattern
    assert (
        "credential_compromise_pattern"
        in _detect_defensive_signals("identity", sequence, {}, {}, None)
    ) == pattern
    domain, _ = analyze_identity_domain(
        tenant="fixture", investigation_id="simulation", events=sequence
    )
    found = any(
        "credential_compromise_pattern" in r["signals"] for r in domain["signals"]
    )
    assert found == pattern


@pytest.mark.parametrize(
    ("delta", "expected"),
    [
        ({"distinct_domains_corroborating": 1}, "LEVEL_2_SUSPICIOUS_OBSERVATION"),
        ({"ground_truth_source": "   ", "freshness_status": "UNKNOWN"}, "UNKNOWN"),
        ({"contradictory_benign_evidence": True}, "LEVEL_2_SUSPICIOUS_OBSERVATION"),
        ({}, "LEVEL_4_INDEPENDENTLY_ESTABLISHED_COMPROMISE"),
    ],
)
def test_compromise_is_not_derivable_from_unresolved_or_single_domain_claims(
    delta, expected
):
    obs = CompromiseAssessmentInput(
        **(
            {
                "case_id": "fixture-case",
                "tenant": "test",
                "freshness_status": "FRESH",
                "authoritative_historical_ground_truth": True,
                "ground_truth_source": "adjudicated_record",
                "independent_source_count": 2,
                "distinct_domains_corroborating": 2,
                "security_signals": (
                    "privilege_change",
                    "abnormal_outbound_data_transfer",
                ),
            }
            | delta
        )
    )
    result = classify_compromise_authority(obs)
    assert result["evidence_level"] == expected
    assert not result["effect_authorized"] and not result["promotion_eligible"]


def test_error_volume_alone_never_becomes_incident():
    out = detect_historical_log_window_anomaly(
        {"lines": 240, "levels": {"ERROR": 15}}, dataset="openstack"
    )
    assert out["predicted_anomaly"] and not out["predicted_security_incident"]


@pytest.mark.parametrize(
    ("ecosystem", "package", "installed", "expected"),
    [
        ("PyPI", "demo---lib", "Demo._Lib", "AFFECTED"),
        ("npm", "demo_lib", "demo-lib", "CORRECTED_OR_UNAFFECTED"),
        ("Go", "example.com/Upper", "example.com/upper", "CORRECTED_OR_UNAFFECTED"),
    ],
)
def test_package_identity_uses_appropriate_ecosystem(
    ecosystem, package, installed, expected
):
    adv = PublishedAdvisorySpec(
        advisory_id="fixture-advisory",
        ecosystem=ecosystem,
        source="osv",
        package=package,
        severity_score=2.0,
        published_at="2025-05-05",
        provenance_sha256="a" * 64,
        ranges=(OsvAffectedRange(introduced="0", fixed="2"),),
    )
    q = DependencyQuery(
        query_id="fixture-q",
        repository_id="ops",
        ecosystem=ecosystem,
        package=installed,
        installed_version="1",
    )
    out = evaluate_advisory_applicability(q, [adv])
    assert out["verdict"] == expected and not out["compromise_claimed"]


@pytest.mark.parametrize(
    "bounds",
    [
        {"introduced": "2", "fixed": "1"},
        {"introduced": "1", "fixed": "1"},
        {"introduced": "1", "fixed": "3", "last_affected": "2"},
    ],
)
def test_invalid_published_ranges_abstain(bounds):
    assert (
        evaluate_single_range("1.2", OsvAffectedRange(**bounds))
        == "UNKNOWN_APPLICABILITY"
    )


def test_identity_evidence_rejects_conflicting_refs_and_mixed_tenants():
    t = datetime(2025, 1, 1, tzinfo=UTC)
    e = SecurityEventV2(
        version=2,
        tenant="one",
        asset="bank-fixture",
        source="idp",
        event_id="one",
        observed=t,
        kind="identity",
        action="login",
        outcome="failure",
        principal_hash="user-a",
    )
    with pytest.raises(ValueError, match="conflicting"):
        credential_pattern_assets(
            [e, e.model_copy(update={"principal_hash": "different"})]
        )
    with pytest.raises(PermissionError, match="cross-tenant"):
        credential_pattern_assets([e, e.model_copy(update={"tenant": "other"})])
    with pytest.raises(ValueError, match="50,000"):
        credential_pattern_assets(e for _ in range(50001))


def test_unmapped_observations_cannot_establish_confirmed_compromise():
    a = CompromiseAssessmentInput(
        case_id="demo",
        tenant="demo",
        freshness_status="FRESH",
        security_signals=("not-a-reviewed-signal", "repeat-unverified-claim"),
        independent_source_count=12,
        distinct_domains_corroborating=4,
        authoritative_historical_ground_truth=True,
        ground_truth_source="document",
    )
    assert (
        classify_compromise_authority(a)["evidence_level"]
        == "LEVEL_3_CORROBORATED_SECURITY_INCIDENT"
    )


def test_financial_risk_is_not_applied_to_a_past_transaction():
    from pydantic import ValidationError

    from backend.security_app_finance import (
        FinancialTransactionObservation,
        analyze_financial_transactions,
        compute_transaction_integrity_digest,
    )

    t = datetime(2025, 1, 1, tzinfo=UTC)
    record = {
        "txn_id": "demo",
        "tenant": "tenant",
        "account_hash": "account",
        "counterparty_hash": "counterparty",
        "session_id": "session",
        "principal_hash": "actor",
        "amount": 10.0,
        "currency": "USD",
        "channel": "wire",
        "txn_type": "payment",
        "mfa_verified": True,
        "expected_ledger_delta": 10.0,
        "observed_ledger_delta": 10.0,
        "sequence_no": 1,
        "observed_at": t,
        "integrity_sha256": "a" * 64,
    }
    tx = FinancialTransactionObservation(**record)
    tx = tx.model_copy(
        update={
            "integrity_sha256": compute_transaction_integrity_digest(
                tx.model_dump(mode="json")
            )
        }
    )
    for offset, flag in ((-5, True), (5, False)):
        out, _ = analyze_financial_transactions(
            tenant="tenant",
            investigation_id="fixture",
            transactions=[tx],
            identity_risk_since={"actor": (t + timedelta(seconds=offset)).isoformat()},
        )
        assert (
            any(
                "account_session_inconsistency" in x["signals"] for x in out["findings"]
            )
            == flag
        )
        assert not out["effect_authorized"]
    with pytest.raises(ValueError, match="timezone"):
        analyze_financial_transactions(
            tenant="tenant",
            investigation_id="fixture",
            transactions=[tx],
            identity_risk_since={"actor": "2025-01-01"},
        )
    for invalid in (
        {"expected_ledger_delta": float("nan")},
        {"observed_ledger_delta": float("inf")},
        {"observed_at": t.replace(tzinfo=None)},
    ):
        with pytest.raises(ValidationError):
            FinancialTransactionObservation(**(record | invalid))


def test_permission_denial_is_distinct_from_credential_failure():
    from backend.archived_auth import reported_access_outcome

    assert reported_access_outcome("Invalid user demo from sample") == "failure"
    assert auth_outcome("Invalid user demo from sample") == "unclassified"
    assert (
        reported_access_outcome(
            "error: maximum authentication attempts exceeded for demo"
        )
        == "failure"
    )
    assert (
        reported_access_outcome(
            "previous report mentioned maximum authentication attempts exceeded"
        )
        == "unclassified"
    )
    assert auth_outcome("couldnXt authenticate user") == "unclassified"
    assert auth_outcome("couldn't authenticate user") == "failure"


def test_revocation_without_session_identity_does_not_flag_subsequent_payment():
    """Regression at the actual finance handoff, not only the identity helper."""
    from backend.agentic_defense import AgenticDefenseControlPlane, ExecutionBudget
    from backend.security_app_finance import (
        FinancialTransactionObservation,
        compute_transaction_integrity_digest,
    )

    t = datetime(2025, 1, 1, tzinfo=UTC)
    common = {
        "version": 2,
        "tenant": "fixture",
        "asset": "bank",
        "source": "fixture-idp",
        "principal_hash": "acct-one",
        "kind": "identity",
        "outcome": "success",
    }
    observations = [
        SecurityEventV2(**common, event_id="revoke", action="token_revoke", observed=t),
        SecurityEventV2(
            **common,
            event_id="new-login",
            action="login",
            observed=t + timedelta(seconds=10),
        ),
    ]
    txn = FinancialTransactionObservation(
        txn_id="payment",
        tenant="fixture",
        account_hash="one",
        counterparty_hash="other",
        session_id="fresh-session",
        principal_hash="acct-one",
        amount=10.0,
        currency="USD",
        channel="mobile",
        txn_type="payment",
        mfa_verified=True,
        expected_ledger_delta=10.0,
        observed_ledger_delta=10.0,
        sequence_no=1,
        observed_at=t + timedelta(seconds=15),
        integrity_sha256="a" * 64,
    )
    txn = txn.model_copy(
        update={
            "integrity_sha256": compute_transaction_integrity_digest(
                txn.model_dump(mode="json")
            )
        }
    )
    result = AgenticDefenseControlPlane().investigate_omega_x(
        tenant="fixture",
        investigation_id="revocation-review",
        until=t + timedelta(seconds=30),
        events=observations,
        financial_transactions=[txn],
        budget=ExecutionBudget(max_concurrency=1, max_steps=64),
    )
    identity = result["agent_outputs"]["identity_intelligence"]
    assert identity["execution_status"] == "completed"
    assert any(
        c["detail"] == "token_revocation_observed_no_session_reuse_established"
        for c in identity["counterevidence"]
    )
    assert all(
        "session_reuse_after_revocation" not in h["signals"]
        for h in identity["hypotheses"]
    )
    finance = result["financial_transaction_intelligence"]
    assert finance["transactions_evaluated"] == 1
    assert not any(
        "account_session_inconsistency" in f["signals"] for f in finance["findings"]
    )
    assert not result["effect_authorized"] and not result["promotion_eligible"]
