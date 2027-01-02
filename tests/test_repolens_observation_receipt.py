"""Endpoint transport and exact-attribution contracts, not new detection scores."""

import unittest

import httpx

from scripts.repolens_observation_receipt import matches_declared_outcome, observe_endpoints


class ObservationReceiptTests(unittest.TestCase):
    def test_measures_each_endpoint_and_retains_503(self):
        calls = []
        def read(url):
            calls.append(url)
            return (httpx.Response(200, json={"status": "healthy", "database": "connected"})
                    if url.endswith("/health") else httpx.Response(503, json={"status": "unready"}))
        health, ready, observed = observe_endpoints(read, "http://localhost/",
                                                   database_engine="sqlite", process_running=True)
        self.assertEqual(calls, ["http://localhost/health", "http://localhost/health/ready"])
        self.assertEqual((health, ready), (200, 503))
        self.assertEqual(observed["dependencies"], [["backend", "sqlite"]])
        self.assertEqual(observed["database_status"], "connected")

    def test_service_response_and_json_are_independent(self):
        def read(url):
            if url.endswith("/ready"):
                raise httpx.ReadTimeout("no response")
            return httpx.Response(503, text="offline")
        health, ready, observed = observe_endpoints(read, "http://localhost",
                                                   database_engine="postgres", process_running=None)
        self.assertEqual((health, ready), (503, None))
        self.assertFalse(observed["health_transport_failed"])
        self.assertNotIn("database_status", observed)
        self.assertNotIn("backend_running", observed)

    def test_unreachable_health_cannot_invent_a_ready_or_stopped_service(self):
        def read(url):
            if url.endswith("/ready"):
                return httpx.Response(200, json={})
            raise httpx.ConnectError("unavailable")
        health, ready, observed = observe_endpoints(read, "http://localhost",
                                                   database_engine="sqlite", process_running=True)
        self.assertEqual((health, ready), (None, 200))
        self.assertTrue(observed["health_transport_failed"])
        self.assertTrue(observed["backend_running"])

    def test_one_matching_root_does_not_hide_extra_or_wrong_database(self):
        decision = dict(incident_detected=True, abstained=False, root_cause_candidates=["sqlite_schema"])
        oracle = dict(expected_incident=True, expected_abstain=False, expected_root_candidates=["sqlite_schema"])
        self.assertTrue(matches_declared_outcome(decision, oracle))
        for wrong in (["sqlite_schema", "backend"], ["postgres"], []):
            self.assertFalse(matches_declared_outcome(dict(decision, root_cause_candidates=wrong), oracle))
        self.assertFalse(matches_declared_outcome(decision, dict(oracle, expected_root_candidates=[])))
