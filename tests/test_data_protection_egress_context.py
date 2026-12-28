"""Agent15 attribution controls. No field detection accuracy claims."""
from datetime import UTC, datetime

import pytest

from backend.agentic_defense import AgenticDefenseControlPlane, ExecutionBudget
from backend.evaluation.banking_reference_env import (
    build_banking_qualification_fixtures,
)
from backend.security_infra_data import DataAccessObservation, analyze_data_protection
from backend.security_ingest import SecurityEventV2

NOW = datetime(2026, 12, 26, tzinfo=UTC)


def flow():
    return SecurityEventV2(version=2, tenant="scope", source="net-sensor", event_id="flow-1",
                           asset="service", kind="network", observed=NOW,
                           action="flow", outcome="success", peer="peer-1",
                           bytes_sent=65_000_000, connections=1)


def access(*, authorized=True):
    return DataAccessObservation(
        event_id="access-1", tenant="scope", asset="service", dataset_id="pseudonymized-dataset",
        data_classification="restricted_pii_pci", principal_hash="pseudonymous-account",
        role_scope="service" if authorized else "read_only", action="export", rows_accessed=65_000,
        bytes_transferred=65_000_000, destination_zone="backup_vault" if authorized else "external_unapproved",
        authorized_policy_match=authorized, observed_at=NOW)


def analyze(events, records=None):
    report, out = analyze_data_protection(tenant="scope", investigation_id="inv-dlp",
                                         events=events, data_observations=records)
    assert not out.effect_authorized and not report["effect_authorized"]
    return report, out


def test_raw_volume_cannot_establish_sensitive_or_unauthorized_transfer():
    report, out = analyze([flow()])
    assert report["findings"] == []
    ctx, = report["unattributed_egress_context"]
    assert ctx["category"] == "insufficient_evidence"
    assert ctx["destination_authorization"] == "unknown" and ctx["dataset_classification"] == "unknown"
    assert ctx["data_access_flow_link"] == "not_established"
    assert ctx["bytes_sent_reported"] == 65_000_000 and ctx["citations"] == ["event:net-sensor:flow-1"]
    assert out.execution_status == "abstained" and out.confidence == 0.0
    assert "flow_to_data_access_destination_authorization_link_absent" in out.missing_information


def test_authorized_backup_is_preserved_but_not_alleged_to_explain_unlinked_flow():
    report, out = analyze([flow()], [access()])
    assert not report["findings"]
    assert out.execution_status == "abstained"
    assert out.counterevidence[0]["detail"] == "policy_approved_backup_vault_access"
    assert report["unattributed_egress_context"][0]["data_access_flow_link"] == "not_established"
    actual, done = analyze([], [access()])
    assert not actual["findings"] and done.execution_status == "completed"


def test_actual_structured_unapproved_export_retains_specific_evidence():
    report, out = analyze([flow()], [access(authorized=False)])
    finding, = report["findings"]
    assert finding["category"] == "suspicious_observation"
    assert "abnormal_outbound_data_transfer" in finding["signals"]
    assert finding["citations"] == ["data:service:access-1"]
    assert report["unattributed_egress_context"][0]["citations"] == ["event:net-sensor:flow-1"]
    assert out.execution_status == "completed"


def test_duplicate_delivery_cannot_inflate_observed_volume_context():
    event = flow()
    single, first = analyze([event])
    duplicate, second = analyze([event]*3)
    assert single == duplicate
    assert second.input_evidence_refs == first.input_evidence_refs
    conflict = event.model_copy(update={"bytes_sent": 1})
    with pytest.raises(ValueError, match="conflicting"):
        analyze([event, conflict])


def test_integrated_read_only_control_plane_does_not_author_dlp_review_from_unlinked_volume():
    report = AgenticDefenseControlPlane().investigate_omega_x(
        tenant="scope", investigation_id="inv-dlp-control", events=[flow()], until=NOW,
        data_observations=[access()], freshness_report={"checked":True},
        budget=ExecutionBudget(max_steps=64, max_concurrency=1, deadline_seconds=120))
    assert not report["data_protection"]["findings"]
    assert not any(r["action_type"] == "data_access_policy_review" for r in report["recommendations"])
    assert report["effect_authorized"] is False


def test_existing_structured_banking_data_cases_preserve_positive_witnesses():
    fixtures = build_banking_qualification_fixtures(tenant="scope", until=NOW)
    cases = [f for f in fixtures if f.family in ("suspicious_data_access", "abnormal_outbound_data")]
    assert len(cases) == 2
    for case in cases:
        actual, out = analyze(case.events, case.data_observations)
        assert actual["findings"] and all(f["category"] == "suspicious_observation" for f in actual["findings"])
        assert all(ref.startswith("data:") for item in actual["findings"] for ref in item["citations"])
        assert out.execution_status == "completed"
