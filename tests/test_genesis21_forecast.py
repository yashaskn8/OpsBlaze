import unittest

import numpy as np

from scripts.genesis21_backblaze_conditional import (
    fit_table,
    log_score,
    mapping,
    states,
)


def synthetic():
    # Each device has nine consecutive records, the first two fail on day 6,
    # others remain observed. Model A/B have different SMART missing support.
    sn = np.repeat(np.arange(8), 9)
    days = np.tile(np.arange(9), 8).astype(np.int16)
    model = np.repeat([0, 0, 0, 0, 1, 1, 1, 1], 9)
    raw = np.zeros((72, 11), np.float32)
    raw[:, 1] = 20_000
    raw[(model == 1), 3] = -1
    raw[(sn == 0) & (days >= 3), 0] = 6
    raw[(sn == 1) & (days >= 4), 0] = 2
    raw[(sn == 5) & (days >= 2), 8] = 1
    fail = ((sn < 2) & (days == 6)).astype(np.int8)
    return {
        "raw": raw,
        "day": days,
        "sn": sn,
        "model": model,
        "failure": fail,
        "days": 9,
        "models": ["A", "B"],
        "serials": [str(i) for i in range(8)],
    }


class ConditionalRiskTests(unittest.TestCase):
    def test_joint_missing_stable_growth_states(self):
        d = synthetic()
        s = states(d, np.array([0, 1, 2, 3, 4, 7, 36, 37]))
        self.assertEqual(s[0, 0], 5)  # observed zero, unavailable history
        self.assertEqual(s[1, 0], 7)  # observed zero, stable
        self.assertIn(int(s[3, 0]), [18, 19])  # 2..9 with positive change
        self.assertEqual(s[-1, 1], 0)  # unavailable sensor, not stable zero

    def test_no_future_dependence_for_origin_features(self):
        d = synthetic()
        rows = np.array([0, 1, 2, 3, 4, 36, 37, 38, 39, 40])
        original = states(d, rows)
        d["raw"][d["day"] > 4] = 100_000
        self.assertTrue(np.array_equal(original, states(d, rows)))

    def test_epoch_reset_does_not_borrow_other_model(self):
        d = synthetic()
        d["model"][3:9] = 1
        d["raw"][3, 0] = 999
        self.assertEqual(states(d, np.array([3]))[0, 0], 25)  # new epoch, no lag

    def test_partial_pool_and_unknown_model(self):
        d = synthetic()
        a = fit_table(d)
        b = fit_table(d)
        self.assertEqual(a.digest(), b.digest())
        self.assertTrue(np.isfinite(a.model_log_ratio).all())
        self.assertGreater(a.prior[0], a.prior[1])
        d["models"] = ["A", "brand-new"]
        m = mapping(a, d)
        self.assertEqual(m.tolist(), [0, -1])
        score = log_score(a, d, np.array([3, 36, 37]), m)
        self.assertTrue(np.isfinite(score).all())
        self.assertGreater(score[0], score[1])

    def test_event_balanced_fit_invariance_of_model_name_order(self):
        d = synthetic()
        t = fit_table(d)
        rows = np.array([3, 4, 15, 38, 40])
        a = log_score(t, d, rows, mapping(t, d))
        # A changed dictionary order has no effect on scores when model identities agree.
        d["models"] = ["B", "A"]
        d["model"] = 1 - d["model"]
        d.pop("index", None)
        b = log_score(t, d, rows, mapping(t, d))
        self.assertTrue(np.array_equal(a, b))
