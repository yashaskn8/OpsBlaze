import unittest

import numpy as np

from scripts.partition_omega_xiv_openstack import partition
from scripts.predict_omega_xiv_openstack_groups import training_weights


class TestOpenStackGroupProtocol(unittest.TestCase):
    def test_duplicates_and_permutations_cannot_cross_split(self):
        a = np.arange(60, dtype="<i8").reshape(20, 3)
        both = np.vstack((a, a[::-1]))
        rows = partition("NET", both)
        for i in range(len(a)):
            self.assertEqual(rows[i]["group"], rows[-1-i]["group"])
            self.assertEqual(rows[i]["split"], rows[-1-i]["split"])
        self.assertEqual([r["row"] for r in rows], list(range(40)))

    def test_class_masses_equal_and_duplicate_signatures_have_same_initial_weight(self):
        y = np.array([True, True, True, False, False])
        w = training_weights(["a", "a", "b", "c", "d"], y)
        self.assertAlmostEqual(w[y].sum(), w[~y].sum())
        self.assertAlmostEqual(w[0]+w[1], w[2])
        with self.assertRaises(ValueError):
            training_weights(["a", "b"], np.zeros(2, dtype=bool))
