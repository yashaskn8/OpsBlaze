from dataclasses import replace
from datetime import UTC, datetime

import pytest

from backend.agentic_contracts import ALL_ANALYTICAL_AGENT_CONTRACTS, AgentOutput
from backend.controlled_response import assess_business_impact
from backend.evaluation.security_model import FEATURES
from backend.security_analytics import _detect_defensive_signals
from backend.security_infra_data import (
    analyze_endpoint_domain,
    validate_telemetry_integrity,
)
from backend.security_ingest import SecurityEventV2
from backend.security_rca import graph_pin
from backend.verified_learning import (
    AdjudicatedOutcomeSample,
    LearningGovernanceError,
    validate_training_corpus,
)

NOW = datetime(2026, 12, 1, tzinfo=UTC)
EVENT = SecurityEventV2(
    version=2, tenant="demo", source="edr", event_id="ep1", asset="app", kind="endpoint",
    observed=NOW, action="file_integrity", outcome="failure", severity=9,
)


def integrity(*events):
    return validate_telemetry_integrity(
        events=list(events), tenant="demo", investigation_id="inv1", until=NOW,
        freshness_report={"checked": True}, quarantined_notes=[],
    )


def test_retry_is_one_observation_and_conflicting_content_remains_untrusted():
    payload, out = integrity(EVENT, EVENT)
    assert payload["duplicate_events"] == ["edr:ep1"]
    assert payload["corrupted_event_count"] == 0
    assert out.input_evidence_refs == ("event:edr:ep1",)
    other = EVENT.model_copy(update={"severity": 7})
    for rows in ((EVENT, other, EVENT), (other, EVENT, EVENT)):
        payload, out = integrity(*rows)
        assert payload["corrupted_event_count"] == 1
        assert payload["conflicting_events"] == ["edr:ep1"]
        assert not out.input_evidence_refs
    with pytest.raises(PermissionError):
        integrity(EVENT.model_copy(update={"tenant": "foreign"}))


@pytest.mark.parametrize("action,expected", [("file_integrity", False), ("process_anomaly", True)])
def test_endpoint_requires_complementary_observations_in_both_readers(action, expected):
    second = EVENT.model_copy(update={"action": action, "event_id": "ep2"})
    for rows in ([EVENT, second], [second, EVENT, EVENT]):
        payload, out = analyze_endpoint_domain(tenant="demo", investigation_id="inv1", events=rows)
        assert len(out.input_evidence_refs) == 2
        signals = payload["signals"][0]["signals"]
        triage = _detect_defensive_signals("endpoint", rows, {"severity": 9}, {}, None)
        for result in (signals, triage):
            assert "suspicious_endpoint" in result
            assert ("ransomware_ioa" in result) is expected


def corpus():
    return [
        AdjudicatedOutcomeSample(str(i), "demo", dict.fromkeys(FEATURES, float(i)), i % 2,
                                  "reviewer", True, False, f"{i + 1:064x}")
        for i in range(10)
    ]


def digest(rows):
    return validate_training_corpus(rows, tenant="demo", protected_holdout_ids=set())[1]


def test_corpus_identity_binds_inputs_and_reviewer_and_is_order_invariant():
    rows = corpus()
    original = digest(rows)
    assert digest(rows[::-1]) == original
    for change in ({"adjudicated_by": "other"}, {"features": dict.fromkeys(FEATURES, 4.0)}):
        assert digest([replace(rows[0], **change), *rows[1:]]) != original


@pytest.mark.parametrize("change", [
    {"adjudicated_by": "  "}, {"adjudicated_by": " Agent:one"},
    {"outcome_provenance_sha256": "unbound"}, {"label": True}, {"outcome_verified": 1},
    {"features": dict.fromkeys(FEATURES, 10**400)},
])
def test_invalid_training_facts_are_rejected(change):
    rows = corpus()
    with pytest.raises((ValueError, LearningGovernanceError)):
        digest([replace(rows[0], **change), *rows[1:]])


@pytest.mark.parametrize("role", sorted(ALL_ANALYTICAL_AGENT_CONTRACTS))
def test_role_publication_deduplicates_references_and_requires_finite_timing(role):
    record = integrity(EVENT)[1].model_dump()
    record.update(agent_id=role, input_evidence_refs=("event:a:1", "event:b:2", "event:a:1"))
    assert AgentOutput(**record).input_evidence_refs == ("event:a:1", "event:b:2")
    record["duration_ms"] = float("inf")
    with pytest.raises(ValueError):
        AgentOutput(**record)


def test_business_impact_needs_the_same_pinned_topology_as_triage():
    args = {"tenant": "demo", "investigation_id": "inv1", "affected_assets": ["db"]}
    edges = [["app", "db"]]
    for bad in ({"edges": edges}, {"edges": edges, "expected_pin": graph_pin("other", edges)},
                {"edges": [["app", 123]], "expected_pin": "bad"}):
        with pytest.raises(ValueError):
            assess_business_impact(**args, graph=bad)
    result, out = assess_business_impact(
        **args, graph={"edges": edges, "expected_pin": graph_pin("demo", edges)}
    )
    assert result["assessments"][0]["dependency_blast_radius"] == 2
    assert out.effect_authorized is False


def test_fixture_coverage_does_not_infer_freshness_from_surviving_rows():
    from datetime import timedelta

    from backend.agent_ablation_audit import _fixture_freshness

    expected = ["edr", "other"]
    other = EVENT.model_copy(update={"source": "other"})
    assert _fixture_freshness([EVENT, other], expected, NOW)["all_fresh"]
    for rows in ([EVENT], [EVENT, other.model_copy(update={"observed": NOW - timedelta(seconds=121)})],
                 [EVENT, other.model_copy(update={"observed": NOW + timedelta(seconds=1)})]):
        assert _fixture_freshness(rows, expected, NOW)["missing_or_stale_sources"] == ["other"]
    assert not _fixture_freshness([], [], NOW)["checked"]
