from datetime import UTC, datetime

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record
from backend.probes.read_only_collectors import collect_log_evidence


NOW = datetime(2026, 1, 1, tzinfo=UTC)


def logs(*categories):
    return collect_log_evidence("orders", [{"level":"ERROR","category":c} for c in categories],
                                observed_at=NOW, ingested_at=NOW)


def direct():
    return build_evidence_record(source_kind="postgresql_observation", target_service="orders",
                                 source_id="pg", observed_at=NOW, ingested_at=NOW,
                                 payload={"reachable":True,"contended":True,"ungranted_locks":1})


def test_relabelling_or_repolling_same_db_symptoms_does_not_establish_lock_cause():
    single = logs("db_timeout")
    variants = ([single], [single, single], [logs("db_timeout"), logs("lock_wait")],
                [logs("db_timeout","lock_wait")], [logs("db_timeout","lock_wait","sql")])
    for recs in variants:
        out = analyze_operational_evidence(recs, now=NOW)
        assert out.decision == "ABSTAIN" and not out.recommendations
        assert not out.root_causes


def test_independent_contention_with_log_support_remains_actionable_not_authorizing():
    database = direct()
    summary = logs("db_timeout","lock_wait")
    out = analyze_operational_evidence([summary, database], now=NOW)
    assert out.root_causes and out.root_causes[0]["fault_class"] == "database_contention"
    root = next(h for h in out.hypotheses if h.role == "ROOT_CAUSE")
    assert set(root.supporting_evidence_ids) == {summary.evidence_id, database.evidence_id}
    assert root.ordinal_score == 7.5
    assert out.recommendations and not any(r.auto_execute for r in out.recommendations)


def test_unobserved_zero_count_category_does_not_corroborate_a_specific_domain():
    rec = build_evidence_record(source_kind="application_logs", target_service="orders",
                                source_id="logs", observed_at=NOW, ingested_at=NOW,
                                payload={"error_count":1, "total_lines":1, "error_ratio":1.0,
                                         "error_categories":{"config":0,"db_timeout":1}})
    out = analyze_operational_evidence([rec], now=NOW)
    assert out.decision == "ABSTAIN" and not out.root_causes


def test_collector_does_not_dilute_observed_error_rate_with_unread_tail():
    data = [{"level":"ERROR"}]*30 + [{"level":"INFO"}]*470 + [{"level":"INFO"}]*500
    out = collect_log_evidence("orders", data, observed_at=NOW, ingested_at=NOW).payload
    assert out["error_count"] == 30 and out["total_lines"] == 500
    assert out["source_line_count"] == 1000 and out["truncated"] is True
    assert out["error_ratio"] == .06


def test_partial_clean_log_sample_cannot_contradict_independent_direct_evidence():
    config = build_evidence_record(source_kind="deployment_config_change", target_service="orders",
                                    source_id="config", observed_at=NOW, ingested_at=NOW,
                                    payload={"config_mismatch":True})
    sample = collect_log_evidence("orders", [{"level":"INFO"}] * 501, observed_at=NOW, ingested_at=NOW)
    result = analyze_operational_evidence([config, sample], now=NOW)
    root = next(h for h in result.hypotheses if h.role == "ROOT_CAUSE")
    assert root.fault_class == "configuration_mismatch"
    assert sample.evidence_id not in root.contradictory_evidence_ids
