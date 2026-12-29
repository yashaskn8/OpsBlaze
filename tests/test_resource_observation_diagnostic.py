"""Local controlled behavior checks; no external targets or response actions."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from backend import live_collector
from backend.resource_observation_diagnostic import resource_observation_diagnostic
from backend.security_analytics import analyze
from backend.security_ingest import SecurityEventV2, canonical

END = datetime(2026, 12, 28, 12, tzinfo=UTC)
START = END - timedelta(hours=4)
DECLARATIONS = {
    "cpu_ratio": "processor_utilization_fraction",
    "memory_ratio": "host_memory_usage_fraction",
    "disk_ratio": "filesystem_used_fraction",
    "queue_depth": "queued_items_count",
    "error_rate": "requests_error_fraction",
}


def metric_rows(*, changed: bool = False) -> list[SecurityEventV2]:
    rows = []
    for index in range(48):
        is_change = index == 47 and changed
        rows.append(SecurityEventV2(
            version=2, tenant="tenant", source="metric-source", event_id=f"obs-{index}",
            asset="asset", kind="metric", observed=START + timedelta(minutes=5 * index),
            action="recovery", outcome="success", cpu_ratio=0.8 if is_change else 0.1,
            memory_ratio=0.8 if is_change else 0.1, disk_ratio=0.2,
            queue_depth=1000 if is_change else 1, error_rate=0.4 if is_change else 0.0,
        ))
    return rows


def diagnostic(rows, *, meaning=DECLARATIONS, receipts=None):
    return resource_observation_diagnostic(
        rows, tenant="tenant", source="metric-source", asset="asset", until=END,
        measurement_semantics=meaning, receipt_times=receipts,
    )


def proc_fixture(content: str):
    if content.endswith("/statm"):
        return "100 20"
    if content.endswith("/meminfo"):
        return "MemTotal:  102400 kB\n"
    raise AssertionError("unexpected proc read")


def host_snapshot(load: float):
    state = live_collector.CollectorState()
    linux = SimpleNamespace(
        name="posix", getloadavg=lambda: (load, 0., 0.), cpu_count=lambda: 4, sysconf=lambda _: 4096,
    )
    with (
        patch.object(live_collector, "os", linux),
        patch.object(live_collector.Path, "read_text", autospec=True, side_effect=lambda p, **_: proc_fixture(p.as_posix())),
        patch.object(live_collector, "_read_local_tcp_connections", return_value={"established": 1, "listen": 1}),
    ):
        m1, n1, _ = live_collector.collect_host_and_network_observations(
            tenant="tenant", metric_source="metric-source", net_source="net-source", state=state,
            pids=[10], now=END - timedelta(minutes=5),
        )
        m2, n2, snapshot = live_collector.collect_host_and_network_observations(
            tenant="tenant", metric_source="metric-source", net_source="net-source", state=state,
            pids=[10], now=END,
        )
    return [*m1, *n1, *m2, *n2], snapshot


class TestResourceObservationDiagnostic(TestCase):
    def test_uncensored_local_load_preserves_legacy_signed_events(self):
        samples = [host_snapshot(load) for load in (5., 20., 200.)]
        self.assertEqual([snap["proc"]["load1_per_logical_cpu"] for _, snap in samples], [1.25, 5., 50.])
        self.assertTrue(all(snap["proc"]["load_ratio_censored"] for _, snap in samples))
        self.assertTrue(all(snap["proc"]["cpu_ratio"] == 1.0 for _, snap in samples))
        payloads = [[canonical(event) for event in events] for events, _ in samples]
        self.assertEqual(payloads[0], payloads[1])
        self.assertEqual(payloads[1], payloads[2])
        self.assertTrue(any(event.action == "saturation" for event in samples[0][0]))
        _, boundary = host_snapshot(4.)
        self.assertEqual(boundary["proc"]["load1_per_logical_cpu"], 1.)
        self.assertIs(boundary["proc"]["load_ratio_censored"], False)

    def test_unavailable_load_keeps_unknown(self):
        linux = SimpleNamespace(name="posix", getloadavg=Mock(side_effect=OSError))
        with patch.object(live_collector, "os", linux):
            snapshot = live_collector._read_proc_metrics([])
        linux.getloadavg.assert_called_once_with()
        self.assertIsNone(snapshot["cpu_ratio"])
        self.assertIsNone(snapshot["load1_per_logical_cpu"])
        self.assertIsNone(snapshot["load_ratio_censored"])

    def test_non_posix_host_cannot_report_linux_recovery_or_freshness(self):
        state = live_collector.CollectorState(consecutive_high_load=1)
        with patch.object(live_collector, "os", SimpleNamespace(name="nt")):
            metrics, network, snapshot = live_collector.collect_host_and_network_observations(
                tenant="tenant", metric_source="host", net_source="net", state=state, now=END,
            )
        self.assertEqual((metrics, network), ([], []))
        self.assertIsNone(snapshot["proc"]["cpu_ratio"])
        self.assertIsNone(snapshot["proc"]["memory_ratio"])
        self.assertIsNone(snapshot["proc"]["load_ratio_censored"])
        self.assertEqual(snapshot["tcp"], {"established": None, "listen": None})
        self.assertEqual(state.last_success_by_source, {})
        self.assertEqual(state.consecutive_failures, {"host": 1, "net": 1})
        self.assertEqual(state.consecutive_high_load, 0)

    def test_retains_resource_change_without_altering_primary_alerts(self):
        normal, changed = metric_rows(), metric_rows(changed=True)
        old_normal = analyze(normal, "tenant", END)
        old_changed = analyze(changed, "tenant", END)
        self.assertEqual(old_normal, old_changed)
        self.assertEqual(old_normal["reports"][0]["signals"], [])
        normal_details, changed_details = diagnostic(normal), diagnostic(changed)
        for field in ("cpu_ratio", "memory_ratio", "queue_depth", "error_rate"):
            self.assertEqual(normal_details["fields"][field]["descriptive_signed_deviation"], 0.)
            self.assertGreater(changed_details["fields"][field]["descriptive_signed_deviation"], 0.)
        self.assertFalse(changed_details["effect_authorized"])
        self.assertFalse(changed_details["reference_verified_normal"])
        self.assertEqual(changed_details["classification"], "not_assessed")
        self.assertEqual(analyze(changed, "tenant", END), old_changed)
        json.dumps(changed_details, allow_nan=False)

    def test_unknown_dimension_and_invalid_receipt_abstain(self):
        rows = metric_rows(changed=True)
        rows[5] = rows[5].model_copy(update={"error_rate": None})
        details = diagnostic(rows, meaning={"cpu_ratio": "processor_utilization_fraction",
                                           "error_rate": "requests_error_fraction"})
        self.assertEqual(details["fields"]["error_rate"]["known_windows"], 47)
        self.assertIsNone(details["fields"]["error_rate"]["descriptive_signed_deviation"])
        self.assertEqual(details["fields"]["memory_ratio"]["state"], "measurement_semantics_unknown")
        receipts = {event.event_id: event.observed for event in rows}
        receipts[rows[12].event_id] = END + timedelta(seconds=1)
        late = diagnostic(rows, receipts=receipts)
        self.assertEqual(late["windows_with_missing_or_invalid_receipt"], 1)
        self.assertIsNone(late["fields"]["cpu_ratio"]["descriptive_signed_deviation"])
        self.assertEqual(late["clock_basis"], "caller_declared_receipt_time")

    def test_maximum_not_sum_and_legacy_cap_uncertainty(self):
        rows = metric_rows()
        rows[-1] = rows[-1].model_copy(update={"cpu_ratio": 1.0})
        rows.append(rows[-1].model_copy(update={"event_id": "extra", "queue_depth": 2}))
        details = diagnostic(rows, meaning={**DECLARATIONS, "cpu_ratio": "host_1m_load_per_logical_cpu_clamped"})
        self.assertEqual(details["fields"]["queue_depth"]["latest_maximum"], 2.)
        self.assertIs(details["fields"]["cpu_ratio"]["at_upper_bound"], True)
        self.assertEqual(details["fields"]["cpu_ratio"]["censoring"], "possible")
        self.assertIn("resource_saturation", analyze(rows, "tenant", END)["reports"][0]["signals"])

    def test_duplicate_and_cross_scope_rejected(self):
        rows = metric_rows()
        with self.assertRaises(ValueError):
            diagnostic([*rows, rows[0]])
        with self.assertRaises(ValueError):
            diagnostic([*rows[:-1], rows[-1].model_copy(update={"tenant": "other"})])

    def test_unchecked_event_construction_does_not_fake_resource_values(self):
        for field, value in (("cpu_ratio", float("nan")), ("queue_depth", -1), ("error_rate", True)):
            rows = metric_rows()
            rows[-1] = rows[-1].model_copy(update={field: value})
            with self.assertRaises(ValueError):
                diagnostic(rows)

    def test_top_coded_reference_is_not_mistaken_for_uncensored_history(self):
        rows = [event.model_copy(update={"cpu_ratio": 1.0}) for event in metric_rows()]
        rows[-1] = rows[-1].model_copy(update={"cpu_ratio": 0.8})
        details = diagnostic(rows, meaning={**DECLARATIONS, "cpu_ratio": "host_1m_load_per_logical_cpu_clamped"})
        field = details["fields"]["cpu_ratio"]
        self.assertEqual(field["censoring"], "not_at_cap")
        self.assertEqual(field["reference_windows_at_upper_bound"], 47)
        self.assertEqual(field["reference_censoring"], "possible")
        self.assertFalse(details["sampling_completeness_verified"])

    def test_scope_identifier_validation_includes_empty_batch(self):
        with self.assertRaises(ValueError):
            resource_observation_diagnostic([], tenant="", source="metric-source", asset="asset",
                                            until=END, measurement_semantics=DECLARATIONS)
        self.assertEqual(diagnostic([])["fields"]["cpu_ratio"]["known_windows"], 0)
        rows = metric_rows()
        for malformed_id in ("x y", []):
            rows[-1] = rows[-1].model_copy(update={"event_id": malformed_id})
            with self.assertRaises(ValueError):
                diagnostic(rows)
