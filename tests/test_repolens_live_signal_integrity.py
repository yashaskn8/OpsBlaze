"""Ordinary readiness/telemetry evidence consistency across both RCA entrypoints."""
import unittest

from backend.repolens_monitoring import (
    evaluate_repolens_live_observation, investigate_repolens_live_observation,
)


def snapshot(groups):
    return {"service_evidence": {"services": {
        service: {"signals": signals, "firing": 0}
        for service, signals in groups.items()
    }}}


def health_signal(state="WITHIN_THRESHOLD", **extra):
    return {"loki_errors": {"state": state, **extra}}


class TestLiveSignalIntegrity(unittest.TestCase):
    def _decisions(self, groups, health=(200, 503), database="migration_required", engine="sqlite"):
        telemetry = snapshot(groups)
        runtime = {"dependencies": [["backend", engine]], "database_status": database,
                   "backend_running": True, "health_transport_failed": False}
        direct = evaluate_repolens_live_observation(
            "ordinary-readiness", telemetry, health_status_code=health[0],
            readiness_status_code=health[1], runtime_evidence=runtime,
        )
        adaptive, _ = investigate_repolens_live_observation(
            "ordinary-readiness", read_health=lambda: health,
            read_telemetry=lambda: (telemetry, True, 0), read_runtime=lambda: runtime,
        )
        return direct, adaptive

    def test_actual_readiness_failure_remains_detected_but_missing_signals_cannot_attribute(self):
        # Real health and readiness HTTP statuses can differ with a reachable,
        # unmigrated SQLite database. The telemetry variants are guard controls.
        for groups in (
            {"backend": {}},
            {"sqlite": health_signal()},
            {"backend": health_signal("UNKNOWN")},
            {"backend": health_signal(complete=False)},
            {"backend": health_signal("UNAVAILABLE")},
            {"backend": health_signal(), "sqlite": {}},
        ):
            with self.subTest(groups=groups):
                for diagnosis in self._decisions(groups):
                    self.assertTrue(diagnosis["incident_detected"])
                    self.assertTrue(diagnosis["abstained"])
                    self.assertEqual(diagnosis["status"], "DEGRADED_UNCERTAIN")
                    self.assertEqual(diagnosis["root_cause_candidates"], [])
                    self.assertEqual(diagnosis["causal_basis"], {})

    def test_missing_or_nonmapping_signals_are_unavailable_not_exceptions(self):
        # The native collector constructs mappings, but local adapters can
        # provide a partially populated observation during startup.
        for group in ({}, {"signals": None}, {"signals": []}, {"signals": {"latency": None}}):
            telemetry = {"service_evidence": {"services": {"backend": group}}}
            runtime = {"dependencies": [["backend", "sqlite"]], "database_status": "migration_required"}
            direct = evaluate_repolens_live_observation(
                "ordinary-readiness", telemetry, health_status_code=200,
                readiness_status_code=503, runtime_evidence=runtime,
            )
            adaptive, _ = investigate_repolens_live_observation(
                "ordinary-readiness", read_health=lambda: (200, 503),
                read_telemetry=lambda: (telemetry, True, 0), read_runtime=lambda: runtime,
            )
            with self.subTest(group=group):
                for result in (direct, adaptive):
                    self.assertTrue(result["incident_detected"])
                    self.assertTrue(result["abstained"])
                    self.assertEqual(result["root_cause_candidates"], [])

    def test_healthy_endpoints_cannot_clear_without_measured_telemetry(self):
        for groups in ({"backend": {}}, {"sqlite": health_signal()},
                       {"backend": health_signal("UNKNOWN")}):
            with self.subTest(groups=groups):
                for diagnosis in self._decisions(groups, health=(200, 200), database="connected"):
                    self.assertFalse(diagnosis["incident_detected"])
                    self.assertTrue(diagnosis["abstained"])
                    self.assertEqual(diagnosis["status"], "ABSTAIN")

    def test_complete_current_evidence_retains_known_schema_attribution(self):
        for engine in ("sqlite", "postgres"):
            for diagnosis in self._decisions({"backend": health_signal()}, engine=engine):
                self.assertFalse(diagnosis["abstained"])
                self.assertEqual(diagnosis["root_cause_candidates"], [f"{engine}_schema"])

    def test_complete_healthy_endpoints_still_clear(self):
        for diagnosis in self._decisions({"backend": health_signal()}, health=(200, 200), database="connected"):
            self.assertFalse(diagnosis["abstained"])
            self.assertFalse(diagnosis["incident_detected"])
            self.assertEqual(diagnosis["status"], "NO_INCIDENT")

    def test_process_and_schema_are_not_confused_under_complete_observations(self):
        telemetry = snapshot({"backend": health_signal()})
        for runtime, status, root in [
            ({"backend_running": False, "health_transport_failed": True},
             (None, None), "backend"),
            ({"backend_running": True, "health_transport_failed": False,
              "database_status": "migration_required"}, (200, 503), "sqlite_schema"),
        ]:
            runtime["dependencies"] = [["backend", "sqlite"]]
            direct = evaluate_repolens_live_observation(
                "ordinary-readiness", telemetry, health_status_code=status[0],
                readiness_status_code=status[1], runtime_evidence=runtime,
            )
            adaptive, _ = investigate_repolens_live_observation(
                "ordinary-readiness", read_health=lambda: status,
                read_telemetry=lambda: (telemetry, True, 0), read_runtime=lambda: runtime,
            )
            for result in (direct, adaptive):
                self.assertEqual(result["root_cause_candidates"], [root])


if __name__ == "__main__":
    unittest.main()
