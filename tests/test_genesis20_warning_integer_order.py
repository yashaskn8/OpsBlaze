from unittest import TestCase

import numpy as np

from scripts.genesis20_warning_queue import queue


class IntegerWarningOrderTests(TestCase):
    def test_uint_zero_cutoff_does_not_displace_positive(self):
        ids = np.arange(3)
        out = queue(ids, ids*0, ids, np.array([0,0,1],np.uint64), ids*0, [2])
        self.assertEqual(out.tolist(), [2,0])

    def test_signed_minimum_cutoff_does_not_wrap(self):
        ids = np.arange(3)
        scores = np.array([-2**63,-2**63,1],np.int64)
        out = queue(ids, ids*0, ids, scores, ids*0, [2])
        self.assertEqual(out.tolist(), [2,0])

    def test_exact_uint64_rank_and_reserved_growth(self):
        ids = np.arange(6)
        risk = np.array([2**64-1,2**64-2,5,4,0,0],np.uint64)
        growth = np.array([0,0,0,0,2**64-1,2**64-2],np.uint64)
        out = queue(ids, ids*0, ids, risk, growth, [4], change_share=True)
        self.assertEqual(out.tolist(), [0,1,2,4])
