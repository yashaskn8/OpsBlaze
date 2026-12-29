"""The actual native read-only paths must not forecast unknowns as zero."""

from datetime import UTC, datetime, timedelta
import json
import unittest

from backend.agentic_defense import AgenticDefenseControlPlane
from backend.collaborative_intelligence import forecast_observable_escalation
from backend.outcome_counts import count_outcomes
from backend.security_analytics import analyze, features
from backend.security_ingest import SecurityEventV2

NOW = datetime(2026, 1, 1, tzinfo=UTC)
SCOPE = {"tenant": "w5", "investigation_id": "outcome-forecast", "until": NOW}
KEY = "s:h"


def observation(slot, row=0, outcome="success"):
    return SecurityEventV2(
        version=2, tenant="w5", source="h", asset="s", event_id=f"s{slot}-{row}",
        kind="metric", observed=NOW-timedelta(seconds=(47-slot)*300+1),
        action="recovery", outcome=outcome,
    )


def constant_volume(outcomes):
    return [observation(slot, row, outcomes[slot]) for slot in range(48) for row in range(6)]


class TestOutcomeCompleteness(unittest.TestCase):
    def test_native_extended_role_no_zero_forecast_for_unknown_outcomes(self):
        rows = [observation(slot, outcome="unknown") for slot in range(48)]
        report = AgenticDefenseControlPlane().investigate_omega_x(tenant="w5", events=rows, until=NOW)
        series = report["predictive_intelligence"][KEY]
        self.assertEqual(series["records"]["state"], "empirical")
        self.assertEqual(series["failures"]["state"], "insufficient_data")
        self.assertEqual(series["failures"]["observed_points"], 0)
        self.assertFalse(series["failures"]["horizons"])
        self.assertEqual(series["failure_observation_coverage"]["outcome_incomplete_observed_buckets"], 48)
        agent = report["agent_outputs"]["predictive_intelligence"]
        self.assertEqual(agent["confidence"], .4)
        self.assertIn("unresolved_outcomes_prevent_complete_failure_counts", agent["missing_information"])
        self.assertFalse(report["effect_authorized"])
        self.assertFalse(report["promotion_eligible"])

    def test_exact_known_zero_and_measured_failure_preserved(self):
        for outcome, expected in (("success", 0.), ("failure", 1.)):
            with self.subTest(outcome=outcome):
                rows = [observation(i, outcome=outcome) for i in range(48)]
                data, agent = forecast_observable_escalation(**SCOPE, events=rows)
                result = data[KEY]
                self.assertEqual(result["records"]["state"], "empirical")
                self.assertEqual(result["failures"]["horizons"]["300s"]["estimate"], expected)
                self.assertEqual(result["failures"]["observed_points"], 48)
                self.assertNotIn("failure_observation_coverage", result)
                self.assertEqual(agent.confidence, .8)
                self.assertEqual(agent.missing_information, ())

    def test_mixed_bucket_preserves_known_lower_bound_and_clock_dedup(self):
        rows = [observation(i) for i in range(48)]
        unknown = observation(47, 1, "unknown")
        failed = observation(47, 2, "failure")
        reports, out = forecast_observable_escalation(**SCOPE, events=rows + [unknown, failed])
        duplicate, duplicate_out = forecast_observable_escalation(
            **SCOPE, events=rows + [unknown, failed, unknown, observation(-1, outcome="unknown"),
                                  observation(49, outcome="unknown")],
        )
        expected = reports[KEY]
        self.assertEqual(reports, duplicate)
        self.assertEqual(out.confidence, duplicate_out.confidence)
        self.assertEqual(expected["failures"]["observed_points"], 47)
        self.assertEqual(expected["failures"]["last_observation_age_steps"], 1)
        self.assertEqual(expected["failure_observation_coverage"]["known_failure_observations_lower_bound"], 1)
        self.assertEqual(expected["failure_observation_coverage"]["complete_failure_count_buckets"], 47)
        tally = count_outcomes([unknown, failed])
        self.assertEqual(tally.known_failures, 1)
        self.assertIsNone(tally.complete_failures)
        self.assertNotIn("failures", features([unknown, failed]))
        self.assertEqual(features([]), {})
        with self.assertRaises(ValueError):
            forecast_observable_escalation(**SCOPE, events=rows + [unknown, unknown.model_copy(update={"outcome": "success"})])

    def test_missing_history_has_no_invented_anomaly_but_known_baseline_still_fires(self):
        unknown_history = constant_volume(["unknown"]*47 + ["failure"])
        exact_history = constant_volume(["success"]*47 + ["failure"])
        report = analyze(unknown_history, "w5", NOW)["reports"][0]
        self.assertNotIn("failures", report["signals"])
        self.assertNotIn("failures", report["validated_forecast"])
        self.assertNotIn("failures", report["forecast"])
        self.assertEqual(report["current"]["failures"], 6)
        self.assertEqual(report["failure_observation_coverage"]["current_known_failure_lower_bound"], 6)
        self.assertEqual(report["failure_observation_coverage"]["outcome_incomplete_observed_windows"], 47)
        self.assertEqual(report["classification"], "unknown")
        exact = analyze(exact_history, "w5", NOW)["reports"][0]
        self.assertIn("failures", exact["signals"])
        self.assertEqual(exact["deviation"]["failures"], 6)
        self.assertIn("failures", exact["validated_forecast"])
        self.assertNotIn("failure_observation_coverage", exact)
        mixed_now = exact_history[:-2] + [observation(47, 4, "unknown"), observation(47, 5, "unknown")]
        partial = analyze(mixed_now, "w5", NOW)["reports"][0]
        self.assertNotIn("failures", partial["current"])
        self.assertEqual(partial["failure_observation_coverage"]["current_known_failure_lower_bound"], 4)
        self.assertFalse(partial["failure_observation_coverage"]["current_failure_count_complete"])
        # An independently typed directly observed failure still supports its
        # own fact even when an exact aggregate count cannot be established.
        typed = mixed_now[:-3] + [observation(47, 3, "failure").model_copy(update={"action": "degradation"})] + mixed_now[-2:]
        direct = analyze(typed, "w5", NOW)["reports"][0]
        self.assertIn("service_degradation", direct["signals"])
        self.assertNotIn("failures", direct["current"])


class TestAuthenticatedCentralCoverage(unittest.IsolatedAsyncioTestCase):
    async def test_real_route_reports_outcome_uncertainty_without_effect_authority(self):
        from httpx import ASGITransport, AsyncClient
        from backend.api import app
        from backend.settings import Settings, get_settings

        rows = constant_volume(["unknown"]*47 + ["failure"])
        payload = {"as_of": NOW.isoformat(), "events": [r.model_dump(mode="json", exclude_none=True) for r in rows]}
        app.dependency_overrides[get_settings] = lambda: Settings(
            database_url="sqlite+aiosqlite:///:memory:", local_token="outcome-fixture-local", environment="development"
        )
        try:
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture") as client:
                response = await client.post(
                    "/v1/security/analyze", headers={
                        "X-Tenant-Id": "w5", "X-OpsBlaze-Token": "outcome-fixture-local",
                        "Content-Type": "application/json",
                    }, content=json.dumps(payload, separators=(",", ":")),
                )
            self.assertEqual(response.status_code, 200)
            result = response.json()
            self.assertFalse(result["effect_authorized"])
            self.assertFalse(result["promotion_eligible"])
            report = result["reports"][0]
            self.assertNotIn("failures", report["signals"])
            self.assertEqual(report["current"]["failures"], 6)
            self.assertEqual(report["failure_observation_coverage"]["unresolved_outcome_receipts"], 282)
        finally:
            app.dependency_overrides.pop(get_settings, None)
