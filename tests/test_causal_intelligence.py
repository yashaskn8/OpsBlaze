"""Unit tests for normalized provenance evidence and causal operational intelligence engine."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from backend.investigator.causal_engine import (
    ValidatedExperiencePrior,
    analyze_operational_evidence,
    run_evidence_driven_investigation,
)
from backend.investigator.evidence_model import (
    OperationalEvidenceRecord,
    build_evidence_record,
)
from backend.probes.read_only_collectors import (
    collect_change_evidence,
    collect_dependency_evidence,
    collect_log_evidence,
    collect_metrics_evidence,
    collect_resource_queue_evidence,
    collect_trace_evidence,
)


def test_evidence_record_redacts_secrets_and_verifies_sha256():
    now = datetime.now(UTC)
    rec = build_evidence_record(
        source_kind="application_logs",
        target_service="orders",
        source_id="log-1",
        observed_at=now,
        payload={"msg": "Authorization: Bearer supersecretvalue12345 api_key=sk-1234567890abcd"},
    )
    assert rec.verify_integrity() is True
    assert rec.freshness(now) == "FRESH"
    assert rec.redaction_count >= 2
    assert "supersecretvalue12345" not in rec.payload["msg"]
    assert "sk-1234567890abcd" not in rec.payload["msg"]

    tampered = OperationalEvidenceRecord(
        **{**rec.__dict__, "payload": {"msg": "tampered"}},
    )
    assert tampered.verify_integrity() is False
    assert tampered.freshness(now) == "CORRUPTED"


def test_missing_observations_never_become_negative_evidence():
    now = datetime.now(UTC)
    missing_db = build_evidence_record(
        source_kind="postgresql_observation",
        target_service="postgres",
        source_id="pg-1",
        observed_at=now,
        availability="MISSING",
        payload={},
    )
    degraded_app = build_evidence_record(
        source_kind="service_health",
        target_service="orders",
        source_id="h-1",
        observed_at=now,
        payload={"status_code": 500, "healthy": False, "latency_ms": 120.0, "transport_error": None, "body_fields": {}},
    )
    report = analyze_operational_evidence([missing_db, degraded_app], now=now)
    assert report.decision == "RECOMMEND_RECOVERY"
    for hyp in report.hypotheses:
        assert missing_db.evidence_id not in hyp.contradictory_evidence_ids
    assert report.evidence_summary["missing"] == 1


def test_stale_primary_telemetry_abstains_fail_closed():
    now = datetime.now(UTC)
    stale_health = build_evidence_record(
        source_kind="service_health",
        target_service="orders",
        source_id="h-stale",
        observed_at=now - timedelta(minutes=15),
        freshness_window_seconds=300,
        payload={"status_code": 500, "healthy": False, "latency_ms": 10.0, "transport_error": None, "body_fields": {}},
    )
    report = analyze_operational_evidence([stale_health], now=now)
    assert report.decision == "ABSTAIN"
    assert "ALL_EVIDENCE_STALE" in report.abstention_reasons
    assert report.recommendations == ()
    assert report.is_calibrated_probability is False


def test_dependency_aware_causal_reasoning_separates_root_cause_from_symptom():
    now = datetime.now(UTC)
    deps = collect_dependency_evidence("gateway", [["gateway", "orders"], ["orders", "postgres"]], observed_at=now)
    gw_health = build_evidence_record(
        source_kind="service_health", target_service="gateway", source_id="h-gw", observed_at=now,
        payload={"status_code": 503, "healthy": False, "latency_ms": 950.0, "transport_error": None, "body_fields": {}},
    )
    ord_health = build_evidence_record(
        source_kind="service_health", target_service="orders", source_id="h-ord", observed_at=now,
        payload={"status_code": 503, "healthy": False, "latency_ms": 920.0, "transport_error": None, "body_fields": {"database": "contended"}},
    )
    pg_obs = build_evidence_record(
        source_kind="postgresql_observation", target_service="postgres", source_id="pg-1", observed_at=now,
        payload={
            "reachable": True, "total_connections": 42, "active_connections": 18, "max_connections": 100,
            "connection_utilization": 0.42, "lock_waiting_queries": 9, "ungranted_locks": 9,
            "max_lock_wait_seconds": 6.2, "contended": True,
        },
    )
    traces = collect_trace_evidence(
        "gateway",
        [
            {"caller": "gateway", "callee": "orders", "error": True, "latency_ms": 940.0},
            {"caller": "orders", "callee": "postgres", "error": True, "latency_ms": 900.0},
        ],
        observed_at=now,
    )
    report = analyze_operational_evidence([deps, gw_health, ord_health, pg_obs, traces], now=now)
    assert report.decision == "RECOMMEND_RECOVERY"
    assert report.multi_fault_detected is False
    assert [rc["service"] for rc in report.root_causes] == ["postgres"]
    assert report.root_causes[0]["fault_class"] == "database_contention"
    symptom_svcs = {s["service"] for s in report.symptoms}
    assert "gateway" in symptom_svcs
    assert report.recommendations[0].target_service == "postgres"
    assert report.recommendations[0].auto_execute is False
    assert pg_obs.evidence_id in report.recommendations[0].supporting_evidence_ids


def test_simultaneous_multi_fault_detection_preserves_independent_causes():
    now = datetime.now(UTC)
    deps = collect_dependency_evidence("gateway", [["gateway", "orders"], ["gateway", "payments"]], observed_at=now)
    cfg = collect_change_evidence(
        "orders", change_detected=True, change_type="config",
        from_version="v1", to_version="v2-bad", config_mismatch=True,
        changed_at=now - timedelta(minutes=2), observed_at=now,
    )
    pay_down = build_evidence_record(
        source_kind="service_health", target_service="payments", source_id="h-pay", observed_at=now,
        payload={"status_code": None, "healthy": False, "latency_ms": 2000.0, "transport_error": "ConnectError", "body_fields": {}},
    )
    gw_503 = build_evidence_record(
        source_kind="service_health", target_service="gateway", source_id="h-gw", observed_at=now,
        payload={"status_code": 503, "healthy": False, "latency_ms": 1500.0, "transport_error": None, "body_fields": {}},
    )
    report = analyze_operational_evidence([deps, cfg, pay_down, gw_503], now=now, onset_time=now)
    assert report.decision == "RECOMMEND_RECOVERY"
    assert report.multi_fault_detected is True
    found = {(rc["service"], rc["fault_class"]) for rc in report.root_causes}
    assert found == {("orders", "configuration_mismatch"), ("payments", "dependency_unavailable")}
    assert {s["service"] for s in report.symptoms} == {"gateway"}


def test_contributing_factor_identified_alongside_primary_fault():
    now = datetime.now(UTC)
    pg_obs = build_evidence_record(
        source_kind="postgresql_observation", target_service="postgres", source_id="pg-1", observed_at=now,
        payload={"reachable": True, "lock_waiting_queries": 5, "ungranted_locks": 5, "max_lock_wait_seconds": 4.0, "contended": True},
    )
    res_q = collect_resource_queue_evidence(
        "postgres", cpu_utilization=0.92, pool_utilization=0.90, queue_depth=80, queue_wait_ms=3500.0, observed_at=now,
    )
    report = analyze_operational_evidence([pg_obs, res_q], now=now)
    assert report.decision == "RECOMMEND_RECOVERY"
    assert report.root_causes[0]["fault_class"] == "database_contention"
    assert any(cf["fault_class"] == "resource_pressure" for cf in report.contributing_factors)


def test_memory_prior_helps_unseen_related_case_and_excludes_revoked_or_expired():
    now = datetime.now(UTC)
    available = {
        "service_health": [
            build_evidence_record(
                source_kind="service_health", target_service="billing-v2", source_id="h-b", observed_at=now,
                payload={"status_code": 500, "healthy": False, "latency_ms": 80.0, "transport_error": None, "body_fields": {}},
            ),
        ],
        "service_dependencies": [collect_dependency_evidence("billing-v2", [["billing-v2", "ledger-db"]], observed_at=now)],
        "application_logs": [collect_log_evidence("billing-v2", [{"level": "INFO", "msg": "ok"}], observed_at=now)],
        "timeseries_metrics": [collect_metrics_evidence("billing-v2", {"latency": ([10.0] * 10, [11.0] * 5)}, observed_at=now)],
        "resource_queue_metrics": [collect_resource_queue_evidence("billing-v2", cpu_utilization=0.3, observed_at=now)],
        "deployment_config_change": [collect_change_evidence("billing-v2", change_detected=False, observed_at=now)],
        "postgresql_observation": [
            build_evidence_record(
                source_kind="postgresql_observation", target_service="ledger-db", source_id="pg-l", observed_at=now,
                payload={"reachable": True, "lock_waiting_queries": 6, "ungranted_locks": 6, "max_lock_wait_seconds": 3.5, "contended": True},
            ),
        ],
    }

    valid_prior = ValidatedExperiencePrior(
        memory_id="mem-valid", tenant_id="t1", service_archetype="ledger-tier",
        fault_class="database_contention", recommended_first_probes=("postgresql_observation", "service_dependencies"),
        expires_at=now + timedelta(days=3),
    )
    expired_prior = ValidatedExperiencePrior(
        memory_id="mem-exp", tenant_id="t1", service_archetype="ledger-tier",
        fault_class="configuration_mismatch", recommended_first_probes=("deployment_config_change",),
        expires_at=now - timedelta(minutes=1),
    )
    disputed_prior = ValidatedExperiencePrior(
        memory_id="mem-disp", tenant_id="t1", service_archetype="ledger-tier",
        fault_class="resource_pressure", recommended_first_probes=("resource_queue_metrics",),
        disputed=True,
    )
    other_tenant_prior = ValidatedExperiencePrior(
        memory_id="mem-other", tenant_id="t2", service_archetype="ledger-tier",
        fault_class="database_contention", recommended_first_probes=("postgresql_observation",),
    )

    fixed = run_evidence_driven_investigation(
        available_probes=available, strategy="FIXED_RUNBOOK", max_probes=3, max_cost_units=6,
        tenant_id="t1", service_archetype="ledger-tier", now=now,
    )
    with_mem = run_evidence_driven_investigation(
        available_probes=available, strategy="ADAPTIVE_WITH_MEMORY", max_probes=3, max_cost_units=6,
        tenant_id="t1", service_archetype="ledger-tier",
        memory_priors=[valid_prior, expired_prior, disputed_prior, other_tenant_prior],
        now=now,
    )
    assert with_mem["eligible_memory_ids"] == ["mem-valid"]
    assert set(with_mem["rejected_memory_ids"]) == {"mem-exp", "mem-disp", "mem-other"}
    assert with_mem["report"].decision == "RECOMMEND_RECOVERY"
    assert with_mem["report"].root_causes[0]["service"] == "ledger-db"
    # Fixed runbook never reaches postgresql_observation under max_probes=3!
    assert "postgresql_observation" not in fixed["probed_kinds"]


def test_correlation_alone_without_corroboration_abstains():
    now = datetime.now(UTC)
    # A recent deployment occurred, but service_health is completely unavailable and no errors observed.
    change_only = collect_change_evidence(
        "checkout", change_detected=True, change_type="deploy",
        from_version="v1", to_version="v2", config_mismatch=False,
        changed_at=now - timedelta(seconds=60), observed_at=now,
    )
    unavail_health = build_evidence_record(
        source_kind="service_health", target_service="checkout", source_id="h-c",
        observed_at=now, availability="UNAVAILABLE", payload={},
    )
    report = analyze_operational_evidence([change_only, unavail_health], now=now, onset_time=now)
    assert report.decision == "ABSTAIN"
    assert report.recommendations == ()


def test_healthy_cpu_and_database_metrics_do_not_explain_latency_spike():
    now = datetime.now(UTC)
    metrics = collect_metrics_evidence(
        "orders",
        {"cpu_utilization": ([0.30] * 10, [0.30] * 5),
         "db_query_time": ([10.0] * 10, [10.0] * 5),
         "request_latency": ([10.0] * 10, [400.0] * 5)},
        observed_at=now,
    )
    report = analyze_operational_evidence([metrics], now=now)
    assert metrics.payload["anomalous"] is True
    assert report.decision == "ABSTAIN"
    assert not report.recommendations
    assert all(h.fault_class not in {"resource_pressure", "database_contention"}
               for h in report.hypotheses)


def test_anomalous_cpu_is_preserved_as_positive_resource_evidence():
    now = datetime.now(UTC)
    metrics = collect_metrics_evidence(
        "orders",
        {"cpu_utilization": ([0.15] * 10, [0.95] * 5),
         "db_query_time": ([10.0] * 10, [10.0] * 5)},
        observed_at=now,
    )
    report = analyze_operational_evidence([metrics], now=now)
    assert any(h.fault_class == "resource_pressure" and metrics.evidence_id in h.supporting_evidence_ids
               for h in report.hypotheses)
    assert all(h.fault_class != "database_contention" for h in report.hypotheses)


def test_unrelated_latency_cannot_amplify_weak_resource_evidence():
    now = datetime.now(UTC)
    metrics = build_evidence_record(
        source_kind="timeseries_metrics", target_service="orders", source_id="metrics",
        observed_at=now,
        payload={"anomalous": True, "max_shift_score": 25.0, "indicator_scores": {
            "request_latency": {"score": 25.0},
            "cpu_utilization": {"score": 3.0},
        }},
    )
    report = analyze_operational_evidence([metrics], now=now)
    assert report.decision == "ABSTAIN"
    assert not report.recommendations


def _cyclic_application_evidence(now, *, other_down=False, offsets=None):
    evidence = [collect_dependency_evidence(
        "orders", [["orders", "gateway"], ["gateway", "orders"]], observed_at=now,
    )]
    for service, degraded in [("orders", True), ("gateway", other_down)]:
        evidence.append(build_evidence_record(
            source_kind="service_health", target_service=service, source_id=f"health-{service}",
            observed_at=now, payload={"status_code": 503 if degraded else 200, "healthy": not degraded},
        ))
        if offsets is not None:
            evidence.append(build_evidence_record(
                source_kind="timeseries_metrics", target_service=service, source_id=f"metrics-{service}",
                observed_at=now, payload={"anomalous": True, "max_shift_score": 3.0,
                                          "earliest_onset_offset": offsets[service]},
            ))
    return evidence


def test_dependency_cycle_cannot_make_a_service_its_own_symptom():
    now = datetime.now(UTC)
    report = analyze_operational_evidence(_cyclic_application_evidence(now), now=now)
    assert [row["service"] for row in report.root_causes] == ["orders"]
    assert report.symptoms == ()
    assert all(row["root_candidate"] != row["affected_caller"]
               for row in report.temporal_relations if row["relation"] == "DEPENDENCY_PROPAGATION")


def test_dependency_cycle_uses_clear_observed_order_without_reverse_propagation():
    now = datetime.now(UTC)
    report = analyze_operational_evidence(_cyclic_application_evidence(
        now, other_down=True, offsets={"orders": 1, "gateway": 12},
    ), now=now)
    assert [row["service"] for row in report.root_causes] == ["orders"]
    assert [row["service"] for row in report.symptoms] == ["gateway"]
    assert [(row["root_candidate"], row["affected_caller"]) for row in report.temporal_relations
            if row["relation"] == "DEPENDENCY_PROPAGATION"] == [("orders", "gateway")]


def test_dependency_cycle_does_not_recommend_recovery_without_directional_evidence():
    now = datetime.now(UTC)
    for offsets in (None, {"orders": 1, "gateway": 3}):
        report = analyze_operational_evidence(_cyclic_application_evidence(
            now, other_down=True, offsets=offsets,
        ), now=now)
        assert report.decision == "ABSTAIN"
        assert report.recommendations == ()
        assert not report.temporal_relations
        assert {hyp.role for hyp in report.hypotheses} == {"INSUFFICIENT_EVIDENCE"}


def test_metrics_collector_does_not_report_exhausted_search_as_an_observed_onset():
    rec = collect_metrics_evidence("shop", {"latency": ([100.0] * 10, [116.0] * 10)})
    assert rec.payload["anomalous"] is True
    assert rec.payload["indicator_scores"]["latency"]["onset_offset_steps"] is None
    assert rec.payload["earliest_onset_offset"] is None


def test_metrics_collector_uses_the_earliest_supported_shift_not_a_weaker_series():
    rec = collect_metrics_evidence("shop", {
        "weak": ([100.0] * 10, [108.0] * 8),
        "strong": ([100.0] * 10, [100.0] * 12 + [150.0] * 12),
    })
    assert rec.payload["earliest_onset_offset"] == 12


def test_non_anomalous_metrics_cannot_choose_a_root_in_a_dependency_cycle():
    now = datetime.now(UTC)
    evidence = _cyclic_application_evidence(now, other_down=True)
    for service, shift, flag, offset in [
        ("orders", 2.4, False, 1),
        ("gateway", 6.0, True, 12),
    ]:
        evidence.append(build_evidence_record(
            source_kind="timeseries_metrics", target_service=service,
            source_id=f"metrics-{service}", observed_at=now,
            payload={"max_shift_score": shift, "anomalous": flag, "earliest_onset_offset": offset},
        ))
    report = analyze_operational_evidence(evidence, now=now)
    assert report.decision == "ABSTAIN"
    assert report.recommendations == ()
    assert report.temporal_relations == ()


def test_missing_primary_observation_blocks_all_clear_until_replaced():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    health = {"status_code": 200, "healthy": True}
    gateway = build_evidence_record(
        source_kind="service_health", target_service="gateway", source_id="h-gw",
        observed_at=now, payload=health,
    )
    missing_orders = build_evidence_record(
        source_kind="service_health", target_service="orders", source_id="h-orders",
        observed_at=now, availability="MISSING", payload={},
    )
    report = analyze_operational_evidence([gateway, missing_orders], now=now)
    assert report.decision == "ABSTAIN"
    assert "MISSING_PRIMARY_TELEMETRY" in report.abstention_reasons
    assert report.recommendations == ()
    assert report.evidence_summary["missing"] == 1

    fresh_orders = build_evidence_record(
        source_kind="service_health", target_service="orders", source_id="h-orders",
        observed_at=now, payload=health,
    )
    assert analyze_operational_evidence([gateway, missing_orders, fresh_orders], now=now).decision == "NO_FAULT_CONFIRMED"


def test_overlapping_trace_snapshots_do_not_change_root_order_when_reordered():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    health = [
        build_evidence_record(
            source_kind="service_health", target_service=service, source_id=f"h-{service}",
            observed_at=now, payload={"status_code": 500, "healthy": False},
        )
        for service in ("orders", "payments")
    ]

    def traces(callee, errors):
        return collect_trace_evidence(
            "gateway", [{"caller": "gateway", "callee": callee, "error": True}] * errors,
            observed_at=now,
        )

    orders_small = traces("orders", 1)
    orders_large = traces("orders", 4)
    payments = traces("payments", 2)
    expected = analyze_operational_evidence([*health, orders_large, payments], now=now)
    assert [root["service"] for root in expected.root_causes] == ["orders", "payments"]
    for snapshots in ([orders_small, orders_large], [orders_large, orders_small]):
        report = analyze_operational_evidence([*health, *snapshots, payments], now=now)
        assert report.root_causes == expected.root_causes

    orders_tied = traces("orders", 4)
    left = analyze_operational_evidence([*health, orders_large, orders_tied, payments], now=now)
    right = analyze_operational_evidence([*health, orders_tied, orders_large, payments], now=now)
    assert left.root_causes == right.root_causes
    assert left.root_causes[0]["ordinal_score"] == expected.root_causes[0]["ordinal_score"]
    snapshots = {orders_large.evidence_id, orders_tied.evidence_id}
    assert len(snapshots.intersection(left.root_causes[0]["supporting_evidence_ids"])) == 1


def test_metric_collector_distinguishes_no_measurement_from_measured_normal():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    healthy_gateway = build_evidence_record(
        source_kind="service_health", target_service="gateway", source_id="h-gateway",
        observed_at=now, payload={"status_code": 200, "healthy": True},
    )
    for data in ({}, {"latency": ([10.0, 10.0], [10.0])}, {"latency": ([10.0] * 5, [])}):
        empty = collect_metrics_evidence("orders", data, observed_at=now)
        report = analyze_operational_evidence([healthy_gateway, empty], now=now)
        assert report.decision == "ABSTAIN"
        assert "MISSING_PRIMARY_TELEMETRY" in report.abstention_reasons
        assert empty.availability == "MISSING"
        assert "anomalous" not in empty.payload

    measured = collect_metrics_evidence("orders", {
        "latency": ([10.0] * 5, [10.0] * 5),
        "insufficient": ([10.0], []),
    }, observed_at=now)
    assert measured.availability == "OBSERVED"
    assert measured.payload["anomalous"] is False
    assert set(measured.payload["indicator_scores"]) == {"latency"}
    assert analyze_operational_evidence([healthy_gateway, measured], now=now).decision == "NO_FAULT_CONFIRMED"


def test_runtime_metric_overflow_preserves_valid_anomalous_evidence():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    overflow = ([-1e308] * 5, [1e308] * 5)
    latency = ([10.0] * 5, [50.0] * 5)
    expected = collect_metrics_evidence("orders", {"latency": latency}, observed_at=now)
    result = collect_metrics_evidence("orders", {"big_counter": overflow, "latency": latency}, observed_at=now)
    assert result.availability == "OBSERVED"
    assert result.payload["indicator_scores"] == expected.payload["indicator_scores"]
    assert result.payload["anomalous"] is True
    assert result.payload["out_of_range_indicator_count"] == 1


def test_runtime_metric_overflow_cannot_clear_incident_using_partial_normal_data():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    healthy = build_evidence_record(
        source_kind="service_health", target_service="orders", source_id="h-orders",
        observed_at=now, payload={"status_code": 200, "healthy": True},
    )
    overflow = ([-1e308] * 5, [1e308] * 5)
    for data in ({"big_counter": overflow}, {"big_counter": overflow, "latency": ([10.0] * 5, [10.0] * 5)}):
        result = collect_metrics_evidence("orders", data, observed_at=now)
        assert result.availability == "UNAVAILABLE"
        assert result.payload["out_of_range_indicator_count"] == 1
        assert "anomalous" not in result.payload
        report = analyze_operational_evidence([healthy, result], now=now)
        assert report.decision == "ABSTAIN"


def test_trace_collector_does_not_turn_ambiguous_flags_into_positive_error_evidence():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    health = [
        build_evidence_record(
            source_kind="service_health", target_service=service, source_id=f"h-{service}",
            observed_at=now, payload={"status_code": 500, "healthy": False},
        )
        for service in ("orders", "payments")
    ]
    traces = collect_trace_evidence(
        "gateway",
        [
            {"caller": "gateway", "callee": "orders", "error": flag}
            for flag in ("false", "unknown", "true", 1, False, None)
        ] + [{"caller": "gateway", "callee": "payments", "error": True}],
        observed_at=now,
    )
    report = analyze_operational_evidence([*health, traces], now=now)
    assert report.root_causes[0]["service"] == "payments"
    assert traces.evidence_id in report.root_causes[0]["supporting_evidence_ids"]
    assert traces.evidence_id not in report.root_causes[1]["supporting_evidence_ids"]
    assert traces.payload["edge_stats"]["gateway->orders"]["errors"] == 0
    assert traces.payload["edge_stats"]["gateway->orders"]["calls"] == 6


def test_trace_collector_retains_failure_evidence_with_unavailable_latency():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    for unavailable in (None, "", "n/a", float("inf"), float("nan"), -2, True):
        result = collect_trace_evidence(
            "gateway",
            [
                {"caller": "gateway", "callee": "orders", "error": True, "latency_ms": unavailable},
                {"caller": "gateway", "callee": "orders", "latency_ms": 0},
                {"caller": "gateway", "callee": "orders", "latency_ms": "5.25"},
                {"caller": "gateway", "callee": "payments", "error": True, "latency_ms": unavailable},
            ],
            observed_at=now,
        )
        assert result.verify_integrity()
        assert result.payload["edge_stats"] == {
            "gateway->orders": {"calls": 3, "errors": 1, "max_latency_ms": 5.25},
            "gateway->payments": {"calls": 1, "errors": 1, "max_latency_ms": None},
        }


def test_runtime_trace_requires_named_service_endpoints():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    traces = collect_trace_evidence(
        "gateway",
        [
            {"caller": None, "callee": "orders", "error": True},
            {"caller": "gateway", "callee": 23, "error": True},
            {"caller": False, "callee": "payments", "error": True},
            {"caller": "gateway", "callee": " ", "error": True},
            {"caller": " gateway ", "callee": "orders", "error": True, "latency_ms": 3},
        ],
        observed_at=now,
    )
    assert traces.payload["edges"] == [["gateway", "orders"]]
    assert traces.payload["edge_stats"] == {
        "gateway->orders": {"calls": 1, "errors": 1, "max_latency_ms": 3.0},
    }


def test_imported_trace_statistics_require_the_same_record_to_observe_the_edge():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    health = build_evidence_record(
        source_kind="service_health", target_service="orders", source_id="health",
        observed_at=now, payload={"status_code": 500, "healthy": False},
    )
    deps = collect_dependency_evidence("gateway", [["gateway", "orders"]], observed_at=now)
    baseline = analyze_operational_evidence([health, deps], now=now)

    for edges, stats in (
        ([["gateway", "inventory"]], {"errors": 4, "calls": 4}),
        ([["gateway", "orders"]], {"errors": True, "calls": 4}),
        ([["gateway", "orders"]], {"errors": "4", "calls": 4}),
        ([["gateway", "orders"]], {"errors": 5, "calls": 4}),
        ([["gateway", "orders"]], {"errors": None, "calls": 4}),
    ):
        trace = build_evidence_record(
            source_kind="distributed_traces", target_service="gateway", source_id="trace-import",
            observed_at=now, payload={"edges": edges, "edge_stats": {"gateway->orders": stats}},
        )
        report = analyze_operational_evidence([health, deps, trace], now=now)
        assert report.root_causes == baseline.root_causes

    valid = collect_trace_evidence(
        "gateway", [{"caller": "gateway", "callee": "orders", "error": True}] * 4,
        observed_at=now,
    )
    report = analyze_operational_evidence([health, deps, valid], now=now)
    assert valid.evidence_id in report.root_causes[0]["supporting_evidence_ids"]
    assert report.root_causes[0]["ordinal_score"] > baseline.root_causes[0]["ordinal_score"]


def test_dependency_graph_does_not_coerce_unnamed_endpoints():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    pairs = [[25, "orders"], ["gateway", None], ["  ", "cache"], ["gateway", "orders"]]
    legacy = build_evidence_record(
        source_kind="service_dependencies", target_service="gateway", source_id="old-catalog",
        observed_at=now, payload={"edges": pairs},
    )
    collected = collect_dependency_evidence("gateway", pairs, observed_at=now)
    for record in (legacy, collected):
        report = analyze_operational_evidence([record], now=now)
        assert report.dependency_edges == (["gateway", "orders"],)
    assert collected.payload["edges"] == [["gateway", "orders"]]


def test_trace_summary_with_ambiguous_edge_key_keeps_topology_but_not_corroboration():
    now = datetime(2026, 1, 1, tzinfo=UTC)
    health = build_evidence_record(
        source_kind="service_health", target_service="cache->primary", source_id="health",
        observed_at=now, payload={"status_code": 500, "healthy": False},
    )
    trace = collect_trace_evidence(
        "gateway",
        [
            {"caller": "gateway", "callee": "cache->primary", "error": False},
            {"caller": "gateway->cache", "callee": "primary", "error": True},
        ],
        observed_at=now,
    )
    report = analyze_operational_evidence([health, trace], now=now)
    assert len(report.dependency_edges) == 2
    assert trace.evidence_id not in report.root_causes[0]["supporting_evidence_ids"]
