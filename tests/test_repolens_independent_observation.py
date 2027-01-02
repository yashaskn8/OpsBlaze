"""Live observation integrity: independent endpoint and metric sources."""
import unittest

from backend.repolens_monitoring import (
    evaluate_repolens_live_observation,
    investigate_repolens_live_observation,
)


def snapshot(*, backend_breached=False, dependency=None):
    def group(breached):
        return {"firing": 0, "signals": {
            "latency": {"state": "BREACHED" if breached else "WITHIN_THRESHOLD"}
        }}
    groups = {"backend": group(backend_breached)}
    if dependency is not None:
        groups["redis"] = group(dependency)
    return {"service_evidence": {"services": groups}}


class TestRepoLensIndependentObservation(unittest.TestCase):
    def _decisions(self, *, health=(200, 503), db="migration_required", telemetry=None,
                   collector=True, age=0):
        # /health 200 with database=migration_required and /health/ready 503
        # are observable simultaneously. Omitted/conflicting states test the
        # observation contract rather than model or production accuracy.
        runtime = {
            "dependencies": [["backend", "sqlite"], ["backend", "redis"]],
            "health_transport_failed": False, "backend_running": True,
            "database_status": db,
        }
        direct = evaluate_repolens_live_observation(
            "independent-observations", telemetry, health_status_code=health[0],
            readiness_status_code=health[1], collector_available=collector,
            evidence_age_seconds=age, runtime_evidence=runtime,
        )
        adaptive, _ = investigate_repolens_live_observation(
            "independent-observations", read_health=lambda: health,
            read_telemetry=lambda: (telemetry, collector, age),
            read_runtime=lambda: runtime,
        )
        return direct, adaptive

    def test_observed_database_degradation_survives_missing_readiness(self):
        for db in ("migration_required", "unhealthy"):
            for telemetry in (None, snapshot()):
                with self.subTest(db=db, telemetry=telemetry):
                    for d in self._decisions(health=(200, None), db=db, telemetry=telemetry):
                        self.assertTrue(d["incident_detected"])
                        self.assertTrue(d["abstained"])
                        self.assertEqual(d["status"], "DEGRADED_UNCERTAIN")
                        self.assertEqual(d["root_cause_candidates"], [])
                        self.assertEqual(d["anomalous_services"], ["backend"])

    def test_conflicting_ready_and_db_degradation_cannot_clear_or_attribute(self):
        for db in ("migration_required", "unhealthy"):
            with self.subTest(db=db):
                for d in self._decisions(health=(200, 200), db=db, telemetry=snapshot()):
                    self.assertTrue(d["abstained"])
                    self.assertFalse(d["incident_detected"])
                    self.assertEqual(d["status"], "ABSTAIN")
                    self.assertEqual(d["reason"], "contradictory_runtime_checks")
                    self.assertEqual(d["root_cause_candidates"], [])

    def test_fresh_dependency_only_breach_is_not_a_measured_backend_anomaly(self):
        for d in self._decisions(health=(200, 200), db="connected", telemetry=snapshot(dependency=True)):
            self.assertTrue(d["incident_detected"] and d["abstained"])
            self.assertEqual(d["anomalous_services"], ["redis"])
            self.assertEqual(d["root_cause_candidates"], [])

    def test_stale_or_unavailable_telemetry_never_claims_current_anomalies(self):
        for age, collector in ((301, True), (0, False)):
            with self.subTest(age=age, collector=collector):
                for d in self._decisions(health=(200, 503), telemetry=snapshot(dependency=True),
                                         age=age, collector=collector):
                    self.assertTrue(d["incident_detected"] and d["abstained"])
                    self.assertEqual(d["anomalous_services"], ["backend"])
                    self.assertEqual(d["root_cause_candidates"], [])

    def test_positive_and_negative_endpoints_remain_distinct(self):
        for d in self._decisions(telemetry=snapshot()):
            self.assertTrue(d["incident_detected"])
            self.assertFalse(d["abstained"])
            self.assertEqual(d["root_cause_candidates"], ["sqlite_schema"])
            self.assertEqual(d["anomalous_services"], ["backend"])
        for d in self._decisions(health=(200, 200), db="connected", telemetry=snapshot()):
            self.assertFalse(d["incident_detected"] or d["abstained"])
            self.assertEqual(d["anomalous_services"], [])
        for d in self._decisions(health=(200, None), db="connected", telemetry=snapshot()):
            self.assertFalse(d["incident_detected"])
            self.assertTrue(d["abstained"])
            self.assertEqual(d["anomalous_services"], [])


if __name__ == "__main__":
    unittest.main()
