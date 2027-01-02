"""Expose exact withheld log corroboration without claiming native recovery."""
from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record
from tests.test_native_postgres_terminal_detection import NOW, aggregate, healthy, metric, returned


def test_unresolved_native_attempt_log_scope_remains_visible_in_report():
    mixed = aggregate(metric(("55P03", "LockNotAvailableError")), returned(tid="retry"))
    logs = build_evidence_record(
        source_kind="application_logs", source_id="owned-diagnostic-logs", target_service="store",
        payload={"error_categories": {"LockNotAvailableError": 1}, "error_count": 1,
                 "total_lines": 2, "error_ratio": 0.5},
        evidence_id="matching-logs", observed_at=NOW, ingested_at=NOW,
    )
    report = analyze_operational_evidence([mixed, logs, healthy()], now=NOW)
    assert report.decision == "ABSTAIN"
    assert not report.root_causes and not report.recommendations
    assert report.evidence_summary["unresolved_postgresql_attempts"]
    assert not report.evidence_summary.get("recovered_postgresql_attempts")
    scopes = report.evidence_summary["recovered_postgresql_log_scopes"]
    assert len(scopes) == 1
    scope = scopes[0]
    assert scope["scope"] == "unresolved_native_attempt_logs_not_terminal_local_cause"
    assert scope["recovered_trial_ids"] == []
    assert scope["unresolved_trial_ids"] == ["tx"]
    assert scope["log_evidence_ids"] == ["matching-logs"]
    assert scope["supporting_evidence_ids"] == ["matching-logs", "mixed"]
