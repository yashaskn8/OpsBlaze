"""Opt-in controls for clock-grounded runtime RCA; no operational connections."""
from datetime import UTC, datetime, timedelta
import unittest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record
from backend.probes.read_only_collectors import (
    collect_dependency_evidence,
    collect_metrics_evidence,
    collect_trace_evidence,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def clocks(period, count):
    return [NOW - timedelta(seconds=100-i*period) for i in range(count)]


def measurement(service, period, count, onset, *, domain="capture-A", supplied_clock=True):
    return collect_metrics_evidence(
        service, {"latency": ([100.] * 30, [100.] * onset + [150.] * (count-onset))},
        source_id=f"metrics-{service}", observed_at=NOW,
        post_sample_times=clocks(period, count) if supplied_clock else None,
        clock_domain=domain,
    )


def health(service):
    return build_evidence_record(
        source_kind="service_health", source_id=f"health-{service}", target_service=service,
        observed_at=NOW, ingested_at=NOW,
        payload={"status_code": 503, "healthy": False},
    )


def report(records, strict=False):
    return analyze_operational_evidence(records, now=NOW, require_measured_dependency_order=strict)


def names(result):
    return {r["service"] for r in result.root_causes}


def measured_records(a, b, *, direct=True, trace=True):
    records = [a, b, health("client"), health("store"),
               collect_dependency_evidence("client", [["client", "store"]] if direct
                                           else [["client", "middle"], ["middle", "store"]],
                                           observed_at=NOW)]
    if trace:
        records.append(collect_trace_evidence("client", [{"caller": "client", "callee": "store",
                                                         "error": True}] if direct else [],
                                              observed_at=NOW))
    return records


class DependencyClockBehavior(unittest.TestCase):
    def test_distinct_cadence_inverts_index_order_but_not_measured_detection_order(self):
        a, b = measurement("client", 1, 101, 12), measurement("store", 10, 11, 5)
        assert a.payload["earliest_onset_offset"] == 12
        assert b.payload["earliest_onset_offset"] == 5
        assert a.payload["sampled_change_window"]["retrospective_run_start_sample"] < b.payload["sampled_change_window"]["retrospective_run_start_sample"]
        records = measured_records(a, b)
        legacy = report(records)
        corrected = report(records, strict=True)
        assert names(legacy) == {"store"} and len(legacy.symptoms) == 1
        assert names(corrected) == {"client", "store"} and not corrected.symptoms
        assert not corrected.temporal_relations and not corrected.evidence_summary["root_set_complete"]

    def test_direct_failed_edge_has_cited_measured_order_but_not_complete_root_set(self):
        a, b = measurement("client", 1, 101, 42), measurement("store", 1, 101, 12)
        records = measured_records(a, b)
        corrected = report(records, strict=True)
        assert names(corrected) == {"store"}
        assert [s["service"] for s in corrected.symptoms] == ["client"]
        relation, = corrected.temporal_relations
        assert relation["claim_kind"] == "direct_retrospective_dependency_hypothesis"
        assert set(relation["supporting_evidence_ids"]) == {a.evidence_id, b.evidence_id, records[-1].evidence_id}
        assert relation["affected_caller"] == "client" and relation["root_candidate"] == "store"
        assert relation["dep_run_start_sample"] < relation["dep_run_end_sample"]
        assert relation["caller_run_start_sample"] < relation["caller_run_end_sample"]
        assert corrected.evidence_summary["root_set_complete"] is False
        assert all(rec.auto_execute is False for rec in corrected.recommendations)

    def test_missing_or_incomparable_clocks_and_unwitnessed_links_are_unresolved(self):
        a, b = measurement("client", 1, 101, 42), measurement("store", 1, 101, 12)
        variants = (
            measured_records(a, measurement("store", 1, 101, 12, supplied_clock=False)),
            measured_records(a, measurement("store", 1, 101, 12, domain="different")),
            measured_records(a, measurement("store", 1, 101, 41)),
            measured_records(a, b, direct=False),
            measured_records(a, b, trace=False),
            measured_records(a, b) + [measurement("store", 1, 101, 13)],
        )
        for records in variants:
            with self.subTest(records=len(records)):
                corrected = report(records, strict=True)
                assert corrected.decision == "ABSTAIN"
                assert corrected.root_causes == corrected.recommendations == corrected.temporal_relations == ()
                assert any(h.service == "client" and h.role == "INSUFFICIENT_EVIDENCE" for h in corrected.hypotheses)

    def test_timestamp_omission_has_no_effect_on_metric_scoring(self):
        legacy = measurement("client", 1, 101, 12, supplied_clock=False)
        malformed = clocks(1, 101)
        malformed[10] = malformed[9]
        invalid = collect_metrics_evidence(
            "client", {"latency": ([100.] * 30, [100.] * 12 + [150.] * 89)},
            observed_at=NOW, post_sample_times=malformed, clock_domain="capture-A",
        )
        assert invalid.payload == legacy.payload
        left = measurement("client", 1, 101, 0)
        assert "sampled_change_window" not in left.payload

    def test_invalid_receipt_geometry_cannot_suppress_generic_fault(self):
        a, b = measurement("client", 1, 101, 42), measurement("store", 1, 101, 12)
        payload = {**b.payload, "sampled_change_window": {**b.payload["sampled_change_window"], "offset_steps": 13}}
        bad = build_evidence_record(
            source_kind="timeseries_metrics", source_id="typed-but-invalid", target_service="store",
            observed_at=NOW, payload=payload,
        )
        corrected = report(measured_records(a, bad), strict=True)
        assert corrected.decision == "ABSTAIN" and not corrected.temporal_relations
        huge = build_evidence_record(
            source_kind="timeseries_metrics", source_id="out-of-range-number", target_service="store",
            observed_at=NOW, payload={**b.payload, "max_shift_score": 10**1000},
        )
        corrected = report(measured_records(a, huge), strict=True)
        assert corrected.decision == "ABSTAIN" and not corrected.temporal_relations
