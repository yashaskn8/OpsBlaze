"""Authored arithmetic, validity and temporal-boundary controls."""

import unittest

import numpy as np
from scripts.genesis35_exact_transitions import (
    EXACT188_NAMES,
    exact188,
    exact188_prepared,
    neutral_words,
    prepare_exact188,
)


def reference(values, epoch, day, rows, *, rounded=False, window=7):
    """Literal single-origin scalar loop, no feature code reuse."""
    result = []
    for r in rows:
        current = int(values[r])
        out = np.zeros(10, np.float32)
        out[0] = current >= 0
        out[1] = current > 0
        out[8] = window + 1
        exposure = up = down = np.float32(0)
        if current >= 0:
            for k in range(1, window + 1):
                a, b = r - k, r - k + 1
                if a < 0 or epoch[a] != epoch[b] or day[b] != day[a] + 1:
                    break
                x, y = int(values[a]), int(values[b])
                if x < 0 or y < 0:
                    break
                if rounded:
                    x, y = np.float32(x), np.float32(y)
                larger, smaller = y > x, y < x
                if k == 1:
                    out[2:5] = (1, larger, smaller)
                if (larger or smaller) and out[9] == 0:
                    out[8:10] = (k, 1)
                weight = np.float32(2 ** (-(k - 1) / 2))
                exposure += weight
                if larger:
                    up += weight
                elif smaller:
                    down += weight
        out[5] = exposure
        if exposure:
            out[6:8] = (up / exposure, down / exposure)
        result.append(out)
    return np.asarray(result, dtype=np.float32).reshape(-1, 10)


class ExactSMART188(unittest.TestCase):
    def test_neutral_precision_loss(self):
        a = np.array([2**32 + 7, 2**32 + 8, 2**32 + 7], np.int64)
        e = np.zeros(3, np.int32)
        d = np.arange(3, dtype=np.int16)
        r = np.arange(3)
        exact = exact188(a, e, d, r)
        rounded = exact188(a, e, d, r, rounded=True)
        np.testing.assert_array_equal(exact[:, 3:5], [[0, 0], [1, 0], [0, 1]])
        np.testing.assert_array_equal(rounded[:, 3:5], np.zeros((3, 2)))
        np.testing.assert_array_equal(exact[:, [0, 1, 2, 5]], rounded[:, [0, 1, 2, 5]])
        self.assertGreater(exact[2, 6], 0)
        self.assertGreater(exact[2, 7], 0)  # decline did not erase older evidence

    def test_missing_and_gap_cut_history(self):
        a = np.array([1, 2, -1, 7, 8, 9, 10, 11, 12], dtype=np.int64)
        e = np.array([0, 0, 0, 0, 0, 0, 1, 1, 1], dtype=np.int32)
        d = np.array([0, 1, 2, 3, 4, 6, 7, 8, 9], dtype=np.int16)
        q = exact188(a, e, d, np.arange(len(a)))
        self.assertEqual(q[2, 5], 0)
        self.assertEqual(q[3, 5], 0)
        self.assertEqual(q[4, 5], 1)
        self.assertEqual(q[5, 5], 0)
        self.assertEqual(q[6, 5], 0)
        self.assertEqual(q[7, 5], 1)

    def test_randomized_literal_reference(self):
        rng = np.random.default_rng(35188)
        pool = np.array([-1, 0, 1, 2, 2**24, 2**24+1, 2**32+7,
                         2**32+8, 2**53+1, 2**63-2, 2**63-1], np.int64)
        for _ in range(64):
            n = int(rng.integers(8, 64))
            a = rng.choice(pool, n, replace=True)
            change = rng.random(n) < .12
            change[0] = True
            e = np.cumsum(change, dtype=np.int64) - 1
            d = np.cumsum(rng.integers(1, 3, n), dtype=np.int64)
            rows = rng.integers(0, n, n, dtype=np.int64)
            window = int(rng.integers(1, 15))
            for rounded in (False, True):
                expected = reference(a, e, d, rows, rounded=rounded, window=window)
                actual = exact188(a, e, d, rows, rounded=rounded, window=window)
                np.testing.assert_allclose(actual, expected, atol=1e-7, rtol=0)

    def test_causal_prefix_and_batched_parity(self):
        a = np.array([2**32 + i for i in range(50)], np.int64)
        e = np.zeros(50, np.int32)
        d = np.arange(50, dtype=np.int32)
        rows = np.arange(45)
        source = prepare_exact188(a, e, d)
        full = exact188_prepared(source, rows)
        batch = np.concatenate([exact188_prepared(source, rows[j:j+7]) for j in range(0, len(rows), 7)])
        np.testing.assert_array_equal(full, batch)
        b = a.copy()
        b[45:] = -1
        np.testing.assert_array_equal(full, exact188(b, e, d, rows))
        self.assertEqual(len(EXACT188_NAMES), full.shape[1])

    def test_small_values_rounded_and_exact_identical(self):
        a = np.array([0, 7, 8, -1, 0, 1, 2], np.int64)
        e = np.zeros(len(a), np.int64)
        d = np.arange(len(a))
        r = np.arange(len(a))
        np.testing.assert_array_equal(exact188(a, e, d, r), exact188(a, e, d, r, rounded=True))

    def test_neutral_words_roundtrip_and_scope(self):
        v = np.array([0, 65535, 65536, 2**32+7, (1<<48)-1, 1<<48, -1, 2**63-1], np.int64)
        words, valid = neutral_words(v)
        self.assertEqual(words.dtype, np.uint16)
        np.testing.assert_array_equal(valid, [True, True, True, True, True, False, False, False])
        reconstructed = (words[:, 0].astype(np.int64) + (words[:, 1].astype(np.int64)<<16)
                         + (words[:, 2].astype(np.int64)<<32))
        np.testing.assert_array_equal(reconstructed[valid], v[valid])
        self.assertFalse(words[~valid].any())

    def test_scope_rejects_float_and_bad_sentinel(self):
        e, d = np.zeros(2, np.int64), np.arange(2)
        for a in (np.array([1.,2.]), np.array([1,2],np.int32), np.array([-2,1],np.int64)):
            with self.assertRaises(ValueError):
                prepare_exact188(a,e,d)

    def test_duplicate_unsorted_invalid_origins_and_options(self):
        a = np.array([1,2],np.int64)
        for e,d in (([1,0],[0,1]),([0,0],[2,2]),([0,0],[2,1]),([0,0],[-1,0])):
            with self.assertRaises(ValueError):
                prepare_exact188(a,e,d)
        source=prepare_exact188(a,[0,0],[0,1])
        for r in ([-1],[2],[.5]):
            with self.assertRaises(ValueError):
                exact188_prepared(source,r)
        for w in (0,15,True):
            with self.assertRaises(ValueError):
                exact188_prepared(source,[0],window=w)
        with self.assertRaises(ValueError):
            exact188_prepared(source,[0],rounded=1)

    def test_empty_input_is_not_failure(self):
        a=np.empty(0,np.int64)
        self.assertEqual(exact188(a,a,a,a).shape,(0,10))


if __name__ == "__main__":
    unittest.main()
