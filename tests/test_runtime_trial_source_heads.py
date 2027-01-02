"""Current runtime receipt normalization must retain the observed source cell."""
import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from backend.investigator.direct_fault_evidence import direct_failure_witnesses
from backend.investigator.runtime_causal import _evidence_rows_to_records
from backend.models import Evidence
from backend.probes.operational_gateway import OPS_SOURCE_VERSION, _build_excerpt
from backend.probes.operational_targets import (
    OperationalTargetConfig,
    RuntimeDiagnosticsSource,
    RuntimeFunctionalContract,
)


def test_newer_sparse_runtime_receipt_blocks_older_functional_mismatch():
    now = datetime.now(UTC)
    incident_id = uuid4()
    source = RuntimeDiagnosticsSource(
        "api", "http://127.0.0.1:1/runtime", None, None,
        RuntimeFunctionalContract("sum-op", "sum", (2, 3), 5),
    )
    cfg = OperationalTargetConfig(
        "t", "target", "generic", {"api": "http://127.0.0.1:1/health"},
        (), revision="a"*12, runtime_diagnostics=source,
    )

    def measured(age, running, trial):
        when = now - timedelta(seconds=age)
        excerpt, ok = _build_excerpt({
            "kind": "runtime_diagnostics", "service": "api",
            "process_running": running, "schema_present": None, "database_engine": None,
            "trial": trial,
        }, catalog_id="ops.runtime", target_id="target",
            revision=cfg.revision, observed=when, collected=when, max_bytes=512)
        assert ok
        return Evidence(
            id=uuid4(), tenant_id="t", incident_id=incident_id, target_id="target",
            source="ops.runtime", source_version=OPS_SOURCE_VERSION,
            observed_at=when, captured_at=when,
            redacted_excerpt=excerpt, sha256=hashlib.sha256(excerpt.encode()).hexdigest(),
            classification="INTERNAL", validity="VALID",
        )

    older = measured(5, True, {"id": "trial", "actual": 2})
    sparse = measured(1, None, None)
    args = {"expected_revision": cfg.revision, "expected_target_id": cfg.target_id, "expected_target_config": cfg}
    old_records, bad = _evidence_rows_to_records([older], **args)
    assert not bad
    assert set(direct_failure_witnesses(old_records, old_records, now=now, request_origins=None)["confirmed"]) == {"api"}
    rows, bad = _evidence_rows_to_records([older, sparse], **args)
    assert not bad
    admitted = [r for r in rows if r.freshness(now) == "FRESH"]
    result = direct_failure_witnesses(admitted, rows, now=now, request_origins=None)
    assert not result["confirmed"]
    assert rows[-1].target_service == "api"
    assert rows[-1].target_version == rows[0].target_version == cfg.revision
    assert rows[-1].availability == "UNAVAILABLE"


def test_collector_and_receipt_reader_share_exact_trial_shape():
    from backend.probes.operational_gateway import _runtime_trial
    from backend.probes.operational_targets import parse_compact_runtime_trial

    source = RuntimeDiagnosticsSource(
        "api", "http://127.0.0.1:1/runtime", None, None,
        RuntimeFunctionalContract("sum-op", "sum", (2, 3), 5),
    )
    # These values exercise both sides of the same producer/receipt contract.
    for ident, actual, accepted in (
        ("trial-1", 0, True), ("T." * 16, 2**53 - 1, True), ("x", -(2**53 - 1), True),
        ("", 1, False), ("x" * 33, 3, False), ("trial/1", 1, False),
        ("trial", True, False), ("trial", 1.0, False), ("trial", 2**53, False),
        ("trial", -(2**53), False), ("trial", "3", False),
    ):
        compact = {"id": ident, "actual": actual}
        upstream = {"trial_id": ident, "actual": actual, "operation": "sum-op",
                    "operator": "sum", "operands": [2, 3]}
        projected = _runtime_trial({"functional_observation": upstream}, source)
        parsed = parse_compact_runtime_trial(compact)
        assert (projected is not None) == (parsed is not None) == accepted
        if accepted:
            assert projected == compact
            assert parsed.trial_id == ident and parsed.actual == actual


def test_local_operation_and_database_failures_project_scoped_not_actionable():
    from backend.investigator.causal_engine import (
        CompetingHypothesis,
        InvestigationReport,
    )
    from backend.investigator.runtime_causal import _report_to_workbench_hypotheses

    for cause, precedence, scope in (
        ("application_failure", "verified_conditional_local_operation_failure",
         "observed_operation_given_realized_inputs"),
        ("database_contention", "verified_local_database_concurrency_failure",
         "observed_local_database_concurrency_failure"),
    ):
        proof_id = str(uuid4())
        hyp = CompetingHypothesis(
            hypothesis_id="local", service="api", fault_class=cause, role="ROOT_CAUSE",
            ordinal_score=4.5, supporting_evidence_ids=(proof_id,), contradictory_evidence_ids=(),
            missing_evidence_kinds=(), temporal_precedence=precedence, rationale="local measured condition only",
        )
        report = InvestigationReport(
            decision="RECOMMEND_RECOVERY", root_causes=(), contributing_factors=(), symptoms=(),
            hypotheses=(hyp,), recommendations=(), multi_fault_detected=False,
            abstention_reasons=(), evidence_summary={}, temporal_relations=(), dependency_edges=(),
        )
        projected = _report_to_workbench_hypotheses(report, target_id="target", allow_recommendations=True)
        assert len(projected) == 1
        assert projected[0]["role"] == "SYMPTOM" and projected[0]["status"] == "SUPPORTED"
        assert projected[0]["scope"] == scope and projected[0]["incident_cause_certificate"] is False
        assert projected[0]["supporting_evidence_ids"] == [proof_id]
        assert "recommendation" not in projected[0]
        invalidated = _report_to_workbench_hypotheses(
            report, target_id="target", allow_recommendations=False, assessment_invalidated=True,
        )
        assert invalidated[0]["status"] == "INSUFFICIENT_EVIDENCE"
        assert "scope" not in invalidated[0] and "recommendation" not in invalidated[0]
