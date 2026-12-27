"""Causal and attribution contracts for offline identity analysis; no effect adapter."""

from datetime import UTC, datetime, timedelta

import pytest

from backend.identity_evidence import credential_pattern_times
from backend.security_app_finance import (
    ApplicationApiObservation,
    analyze_identity_domain,
)
from backend.security_ingest import SecurityEventV2

T = datetime(2025, 1, 1, tzinfo=UTC)


def login(event_id, asset="alpha", when=0, **fields):
    fields = {"kind": "identity", "action": "login", "outcome": "failure", **fields}
    return SecurityEventV2(
        tenant="sample",
        source="directory",
        version=2,
        asset=asset,
        event_id=event_id,
        observed=T + timedelta(seconds=when),
        principal_hash="person",
        **fields,
    )


def api(when, service="alpha", decision="policy_violation", code=403):
    return ApplicationApiObservation(
        tenant="sample",
        event_id="policy",
        service=service,
        endpoint_class="admin",
        method="GET",
        status_code=code,
        principal_hash="person",
        session_id="session",
        source_ip_hash="client",
        latency_ms=10.0,
        authz_decision=decision,
        observed_at=T + timedelta(seconds=when),
    )


def domain(rows, apis=None):
    return analyze_identity_domain(
        tenant="sample", investigation_id="case", events=rows, api_observations=apis
    )


def flags(payload):
    return {r["asset"]: set(r["signals"]) for r in payload["signals"]}


def test_repeated_capture_is_not_repeated_authentication():
    event = login("one-failure")
    a, _ = domain([event] * 7)
    assert a == domain([event])[0] and not flags(a)
    b, _ = domain([login(str(i)) for i in range(5)])
    assert "authentication_anomaly" in flags(b)["alpha"]


@pytest.mark.parametrize(
    "difference",
    [
        {"outcome": "success"},
        {"principal_hash": None},
        {"peer": "different"},
        {"asset": "other"},
    ],
)
@pytest.mark.parametrize("reverse", [True, False])
def test_contradictory_identity_reference_rejected_in_either_order(difference, reverse):
    e = login("same")
    batch = [e, e.model_copy(update=difference)]
    if reverse:
        batch.reverse()
    with pytest.raises(ValueError, match="conflicting"):
        domain(batch)
    with pytest.raises(ValueError, match="conflicting"):
        credential_pattern_times(batch)


def test_shared_subject_does_not_transfer_an_alert_or_citations():
    e = [login(str(n), peer=f"peer{n}") for n in range(5)]
    e += [
        login("changed", when=1, action="privilege", outcome="success"),
        login("ordinary", asset="beta", when=2, outcome="success"),
    ]
    result, out = domain(e)
    assert {
        "credential_compromise_pattern",
        "privilege_change",
        "session_anomaly",
        "authentication_anomaly",
    } <= flags(result)["alpha"]
    assert "beta" not in flags(result)
    assert (
        result["compromised_principals"] == [] and result["effect_authorized"] is False
    )
    assert out.execution_status == "completed"


@pytest.mark.parametrize(
    ("observation", "expected"),
    [
        (api(-1), False),
        (api(2, decision="deny", code=401), False),
        (api(2, decision="deny"), False),
        (api(2), True),
    ],
)
def test_api_attribution_requires_prior_success_and_explicit_policy_evidence(
    observation, expected
):
    results, output = domain(
        [
            login("ok", outcome="success"),
            login("also-ok", asset="beta", outcome="success"),
        ],
        [observation],
    )
    assert (
        "authorization_inconsistency" in flags(results).get("alpha", set())
    ) == expected
    assert "beta" not in flags(results)
    assert (
        any("authorization_inconsistency" in h["signals"] for h in output.hypotheses)
        == expected
    )
    if expected:
        assert "api:alpha:policy" in results["signals"][0]["citations"]
        assert "api:alpha:policy" in output.input_evidence_refs


def test_api_service_not_attributed_from_other_principals_or_future_login():
    e = [
        login("old", asset="beta", outcome="success"),
        login("late", asset="alpha", when=10, outcome="success"),
    ]
    results, _ = domain(e, [api(3)])
    assert not flags(results)


def test_same_api_reference_cannot_change_its_policy_outcome():
    rows = [login("ok", outcome="success")]
    policy = api(1)
    assert domain(rows, [policy, policy])[0] == domain(rows, [policy])[0]
    with pytest.raises(ValueError, match="conflicting"):
        domain(rows, [api(1, decision="deny"), policy])


def test_integrated_control_plane_does_not_blame_bystander_asset():
    from backend.agent_execution_budget import ExecutionBudget
    from backend.agentic_defense import AgenticDefenseControlPlane

    events = [login(f"failure{i}", when=i) for i in range(3)]
    events += [
        login("grant", when=4, action="privilege", outcome="success"),
        login("clean", asset="beta", when=5, outcome="success"),
    ]
    result = AgenticDefenseControlPlane().investigate_omega_x(
        tenant="sample",
        investigation_id="identity-boundary",
        until=T + timedelta(seconds=10),
        events=events,
        api_observations=[api(6, service="beta", decision="deny")],
        budget=ExecutionBudget(max_concurrency=1, max_steps=64),
    )
    entry = result["agent_outputs"]["identity_intelligence"]
    assert entry["execution_status"] == "completed"
    found = {r["asset"]: set(r["signals"]) for r in entry["observations"]}
    assert "credential_compromise_pattern" in found["alpha"] and "beta" not in found
    assert not result["effect_authorized"] and not result["promotion_eligible"]


def test_inventory_duplicates_do_not_raise_confidence_or_turn_denials_into_access():
    from backend.supply_chain_intel import ServiceAccountRecord

    account = ServiceAccountRecord(
        tenant="sample",
        asset="alpha",
        principal_hash="person",
        role_scope="operator",
        key_age_days=10,
        allowed_assets=("alpha",),
    )
    bad = account.model_copy(update={"key_age_days": 200})
    denied = login("denied", asset="beta")

    def evaluate(records, events):
        return analyze_identity_domain(
            tenant="sample",
            investigation_id="case",
            events=events,
            service_accounts=records,
        )

    assert not evaluate([account], [denied])[0]["service_account_alerts"]
    singleton, single_output = evaluate([bad], [denied])
    repeated, repeat_output = evaluate([bad, bad], [denied])
    assert (
        repeated == singleton and repeat_output.confidence == single_output.confidence
    )
    with pytest.raises(ValueError, match="conflicting"):
        evaluate([bad, account], [])
    got, _ = evaluate([account], [login("ok", asset="beta", outcome="success")])
    assert (
        "service_account_out_of_scope_access:beta"
        in got["service_account_alerts"][0]["signals"]
    )


def test_out_of_scope_access_examples_are_bounded_and_cited_with_full_count():
    from backend.supply_chain_intel import ServiceAccountRecord

    sa = ServiceAccountRecord(
        tenant="sample",
        asset="alpha",
        principal_hash="person",
        role_scope="operator",
        key_age_days=5,
        allowed_assets=("alpha", "beta"),
    )
    reordered = sa.model_copy(update={"allowed_assets": ("beta", "alpha")})
    events = [
        login(f"login{i}", asset=f"other{i}", outcome="success") for i in range(12)
    ]
    payload, output = analyze_identity_domain(
        tenant="sample",
        investigation_id="bounded-access",
        events=events,
        service_accounts=[sa, reordered],
    )
    alerts = payload["service_account_alerts"]
    assert len(alerts) == 1 and alerts[0]["additional_out_of_scope_assets"] == 7
    refs = payload["signals"][0]["citations"]
    assert len(refs) == 6 and set(refs) <= set(output.input_evidence_refs)


def test_compound_citation_cannot_resolve_to_two_distinct_typed_records():
    first = login("x:y")
    second = login("y").model_copy(update={"source": "directory:x"})
    with pytest.raises(ValueError, match="ambiguous"):
        domain([first, second])
    # A colon in a single unambiguous reference remains valid.
    assert domain([first])[1].input_evidence_refs == ("event:directory:x:y",)
    a = api(2, service="alpha").model_copy(update={"event_id": "segment:policy"})
    b = api(2, service="alpha:segment")
    with pytest.raises(ValueError, match="ambiguous"):
        domain([login("ok", outcome="success")], [a, b])


def test_service_account_compound_reference_ambiguity_fails_closed():
    from backend.supply_chain_intel import ServiceAccountRecord

    a = ServiceAccountRecord(
        tenant="sample",
        asset="alpha:one",
        principal_hash="user",
        role_scope="operator",
        key_age_days=2,
    )
    b = a.model_copy(update={"principal_hash": "user:alpha", "asset": "one"})
    with pytest.raises(ValueError, match="ambiguous"):
        analyze_identity_domain(
            tenant="sample", investigation_id="case", events=[], service_accounts=[a, b]
        )


@pytest.mark.parametrize("offset", ["+05:30", "-07:00", "+00:00"])
def test_financial_observation_digest_matches_wire_in_every_represented_offset(offset):
    from backend.security_app_finance import (
        FinancialTransactionObservation,
        analyze_financial_transactions,
        compute_transaction_integrity_digest,
    )

    at = datetime.fromisoformat("2025-06-10T10:15:00.123456" + offset)
    row = FinancialTransactionObservation(
        txn_id="txn",
        tenant="sample",
        account_hash="a",
        counterparty_hash="b",
        session_id="s",
        principal_hash="p",
        amount=10.0,
        currency="USD",
        channel="mobile",
        txn_type="payment",
        expected_ledger_delta=10.0,
        observed_ledger_delta=10.0,
        sequence_no=1,
        observed_at=at,
        integrity_sha256="a" * 64,
    )
    raw, wire = row.model_dump(mode="python"), row.model_dump(mode="json")
    checksum = compute_transaction_integrity_digest(raw)
    assert checksum == compute_transaction_integrity_digest(wire)
    parsed = row.model_copy(update={"integrity_sha256": checksum})
    out, _ = analyze_financial_transactions(
        tenant="sample", investigation_id="timezone", transactions=[parsed]
    )
    assert not out["effect_authorized"] and not out["findings"]
    with pytest.raises(ValueError, match="timezone"):
        compute_transaction_integrity_digest(
            {**raw, "observed_at": at.replace(tzinfo=None)}
        )
