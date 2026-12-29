import unittest

import numpy as np

from scripts.genesis5_event_grammar import Grammar, alerts, calibration, physical_rows


def run(codes, durations=None):
    codes = np.array(codes, dtype=int)
    clock = np.arange(len(codes), dtype=float) if durations is None else np.asarray(durations, dtype=float)
    return clock, (codes[:, None] >> np.arange(3)) & 1


class StateAndDwell(unittest.TestCase):
    def setUp(self):
        self.seq = [0,1,3,0,4,1,5] * 40
        self.g = Grammar.fit([run(self.seq)], 3)

    def test_two_histories_with_same_state_have_different_successors(self):
        balanced = Grammar.fit([run([0,1,3]), run([4,1,5])] * 40, 3)
        sane = balanced.score(*run([0,1,3]))[0][-1]
        crossed = balanced.score(*run([0,1,5]))[0][-1]
        self.assertAlmostEqual(sane[1], crossed[1])
        self.assertGreater(crossed[-1], sane[-1]+1)

    def test_no_ordering_across_session_boundary_or_long_inactive_gap(self):
        s, p = self.g.score(*run([0,1,5,0], [0,1,1001,1002]))
        ss, pp = self.g.score(*run([5,0], [1001,1002]))
        self.assertFalse(p[2])
        self.assertFalse(pp[0])
        np.testing.assert_allclose(s[-1], ss[-1])

    def test_dwell_is_not_inferred_from_duplicate_or_masked_marker(self):
        sparse = self.g.score(*run([0,1,3], [0,10,21]))[0]
        times, bits = run([0,0,1,1,3], [0,9,10,20,21])
        ix = physical_rows(times, bits, 3)
        self.assertEqual(ix.tolist(), [0,2,4])
        noisy, valid = self.g.score(times[ix], bits[ix])
        self.assertEqual(valid.tolist(), [False,True,True])
        np.testing.assert_allclose(sparse[[1,2]], noisy[[1,2]])
        with self.assertRaises(ValueError):
            self.g.score(times, bits)
        ties = self.g.score(*run([0,1,3], [10,10,11]))[0]
        self.assertEqual(ties[1,2], 0)

    def test_unseen_transitions_do_not_mutate_fit_or_produce_infinities(self):
        old = self.g.score(*run(self.seq))[0]
        s, p = self.g.score(*run([0,7,6,2]))
        self.assertTrue(np.isfinite(s[p]).all())
        np.testing.assert_allclose(self.g.score(*run(self.seq))[0], old, equal_nan=True)

    def test_masks_bounds_and_reset_of_alert_state(self):
        s, m = self.g.score(*run(self.seq))
        cut = calibration([s])
        flag, available = alerts(s, cut)
        np.testing.assert_array_equal(m, available)
        self.assertFalse(flag[~m].any())
        with self.assertRaises(ValueError):
            self.g.score(*run([1,3,1], [2,1,3]))
        with self.assertRaises(ValueError):
            calibration([s[:10]])
        with self.assertRaises(ValueError):
            self.g.score(np.array([0,1]), np.full((2,3),2,int))
        # A broadcasting view has no large backing allocation; rejection precedes output allocation.
        huge = np.broadcast_to(np.zeros(1), (10**8,))
        with self.assertRaisesRegex(ValueError, "before allocating"):
            self.g.score(huge, np.zeros((1,3), int))
