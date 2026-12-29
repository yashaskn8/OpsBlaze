import unittest

import numpy as np

from scripts.score_genesis5_anomaly import matches


class IntervalSemantics(unittest.TestCase):
    def test_overlapping_distinct_events_earliest_end_preserves_maximum_match(self):
        clock = np.arange(9)
        events = np.array([[0, 9], [2, 5], [3, 4]])
        active = np.array([0,0,0,1,0,1,0,1,0], bool)
        start, hit, truth = matches(clock, events, active)
        self.assertEqual(hit, {2: 3, 0: 5})
        self.assertEqual(start.tolist(), [3, 5, 7])
        self.assertTrue(truth.all())

    def test_half_open_boundaries_and_carried_alert_get_no_credit(self):
        clock = np.arange(8)
        active = np.array([0,1,1,1,0,1,0,0], bool)
        starts, hit, truth = matches(clock, np.array([[2,5],[5,6]]), active)
        self.assertEqual(starts.tolist(), [1,5])
        self.assertEqual(hit, {1: 5})
        self.assertEqual(truth.tolist(), [0,0,1,1,1,1,0,0])

    def test_unobservable_subslot_event_stays_unhit(self):
        start, hit, truth = matches(np.array([0,30,60]), np.array([[2,5]]), np.ones(3, bool))
        self.assertEqual(start.tolist(), [0])
        self.assertFalse(hit)
        self.assertFalse(truth.any())
