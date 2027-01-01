import json
import unittest

import numpy as np
from scripts.genesis21_hotel_topology import hypotheses, observed_placement


class HostTopologyTests(unittest.TestCase):
    def test_observed_pods_not_intended_plan(self):
        a = {
            "pods": [{"faas_function": "a", "node": "x"}, {"app": "b", "node": "y"}],
            "intended": {"a": "y", "b": "x"},
        }
        m = observed_placement(json.dumps(a), ["a", "b"], ["x", "y"])
        np.testing.assert_equal(m, [[True, False], [False, True]])
        a["intended"] = {"a": "x", "b": "x"}
        np.testing.assert_equal(
            m, observed_placement(json.dumps(a), ["a", "b"], ["x", "y"])
        )

    def test_host_pressure_projects_all_members(self):
        r = np.ones((3, 2, 6)) * 20
        x = r.copy()
        x[1, 0] *= 5
        m = [[1, 0, 0], [0, 1, 0], [0, 1, 0], [0, 0, 1]]
        self.assertEqual(hypotheses(r, x, m, 3)["exact"], (1, 2))

    def test_unknown_host_is_not_observed_null(self):
        r = np.ones((3, 2, 5)) * 20
        x = r.copy()
        x[2] = np.nan
        m = np.eye(3, dtype=bool)
        q = hypotheses(r, x, m, 3)
        self.assertIsNone(q["exact"])
        self.assertIn((), q["host_supports"])
        self.assertIn((2,), q["host_supports"])

    def test_scope_guard_and_missing_placement(self):
        r = np.ones((3, 2, 6)) * 20
        x = r.copy()
        x[1, 0] *= 5
        self.assertIsNone(hypotheses(r, x, None, 3)["exact"])
        self.assertIsNone(
            hypotheses(r, x, np.eye(3), 3, reference_verified=False)["exact"]
        )
