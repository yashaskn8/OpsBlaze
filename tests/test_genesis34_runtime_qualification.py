"""Version drift is a compatibility failure, not a prediction or parity result."""
import unittest
from unittest.mock import patch

from scripts import genesis34_forward_trajectory as trajectory


class HistoricalOptimizerScopeTests(unittest.TestCase):
    def test_version_mismatch_names_bound_and_observed_versions_before_prediction(self):
        for label, function, args in (
            ("threaded scope", trajectory.exact_threaded_hazards, (None, None, 1)),
            ("stage optimizer scope", trajectory.stage_hazards, (None, None)),
        ):
            with self.subTest(scope=label), patch.object(trajectory.sklearn, "__version__", "1.10.0"):
                with self.assertRaises(ValueError) as caught:
                    function(*args)
                self.assertIn(label, str(caught.exception))
                self.assertIn("requires scikit-learn==1.8.0; installed 1.10.0", str(caught.exception))
                self.assertIn("requirements-genesis34-sklearn18.txt", str(caught.exception))
