"""Numerical/causal contract tests, not measurements of detector efficacy."""

import unittest

import numpy as np

from backend.evaluation.temporal_residual_tail import (
    TemporalResidualTail,
    _aggregate,
    _design,
    _rank_evidence,
)


class TestTemporalResidualTail(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(921)
        self.training = rng.normal(size=(600, 6))
        self.model = TemporalResidualTail.fit(self.training)
        self.values = rng.normal(size=(4200, 6))

    def test_same_prefix_when_future_is_changed_and_across_block_boundary(self):
        original = self.values.copy()
        score = self.model.scores(original)
        for end in (1, 31, 2047, 2048, 2049, 4097):
            np.testing.assert_allclose(
                score[:end], self.model.scores(original[:end]), atol=1e-12, rtol=1e-12
            )
        changed = original.copy()
        changed[3000:] += 500
        np.testing.assert_array_equal(score[:3000], self.model.scores(changed)[:3000])

    def test_block_scores_match_full_prior_only_definition(self):
        m = self.model
        z = np.clip(np.arcsinh((self.values - m.median) / m.scale), -20, 20)
        err = np.abs(z - (_design(z) @ m.beta + m.offset) - m.residual_center)
        innov = _aggregate(_rank_evidence(err, m.innovation_reference))
        innov[0] = 0
        level = _aggregate(_rank_evidence(abs(z), m.level_reference))
        expected = []
        state = 0.0
        for v in np.maximum(level, innov):
            state = 0.8 * state + 0.2 * v
            expected.append(state)
        np.testing.assert_allclose(self.model.scores(self.values), expected, atol=1e-12)

    def test_reordered_channels_identical_and_model_independent_of_caller_mutation(
        self,
    ):
        expected = self.model.scores(self.values)
        idx = [3, 2, 1, 5, 4, 0]
        other = TemporalResidualTail.fit(self.training[:, idx])
        np.testing.assert_allclose(
            other.scores(self.values[:, idx]), expected, atol=1e-11
        )
        self.training[:] = 0
        np.testing.assert_array_equal(self.model.scores(self.values), expected)
        self.assertFalse(self.model.beta.flags.writeable)
        self.assertTrue(self.model.state_bytes > 0)

    def test_constant_duplicate_channels_and_extreme_observation(self):
        flat = np.full((256, 3), 3.0)
        m = TemporalResidualTail.fit(flat)
        self.assertFalse(m.scores(flat).any())
        flat[-1, 0] = 1e100
        got = m.scores(flat)
        self.assertTrue(np.isfinite(got).all())
        self.assertGreater(got[-1], 0)
        joined = np.column_stack([self.training[:, 0], self.training[:, 0]])
        self.assertTrue(
            np.isfinite(TemporalResidualTail.fit(joined).scores(joined)).all()
        )

    def test_ties_are_conservative_and_reference_storage_is_bounded(self):
        ref = np.full((5, 2), 2.0)
        new = np.array([[1.0, 2.0], [2.0, 2.0], [3.0, 3.0]])
        got = _rank_evidence(new, ref)
        np.testing.assert_array_equal(got[:2], np.zeros((2, 2)))
        np.testing.assert_allclose(got[-1], np.log(6))
        large = np.random.default_rng(14).normal(size=(8400, 2))
        m = TemporalResidualTail.fit(large)
        self.assertEqual(m.level_reference.shape[0], 2048)
        self.assertEqual(m.innovation_reference.shape[0], 2048)

    def test_malformed_and_missing_values_rejected_without_state_change(self):
        before = self.model.scores(self.values[:50])
        for a in (
            np.empty((0, 6)),
            np.ones((2, 7)),
            np.ones((2, 6), dtype=bool),
            np.full((10, 6), np.nan),
            np.full((1, 6), np.inf),
            np.ones((1, 6)) * 1e101,
            np.empty((50001, 6)),
        ):
            with self.assertRaises(ValueError):
                self.model.scores(a)
        with self.assertRaises(ValueError):
            TemporalResidualTail.fit(np.ones((127, 3)))
        np.testing.assert_array_equal(self.model.scores(self.values[:50]), before)

    def test_offline_paired_entrypoint_and_label_path_exclusion(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from scripts.predict_omega_xv_temporal_transfer import (
            DEV,
            HELD,
            infer,
            read,
            run,
        )

        self.assertEqual((len(DEV), len(HELD), len(set(DEV + HELD))), (3, 6, 9))
        self.assertFalse(any(i.endswith(("-1", "-2")) for i in DEV + HELD))
        arr, report = infer(self.training, self.values[:200])
        self.assertEqual(arr.shape, (200, 4))
        self.assertTrue(np.isin(arr[:, 2:], [0, 1]).all())
        np.testing.assert_array_equal(arr[:, 2], arr[:, 0] > report[0]["threshold"])
        np.testing.assert_array_equal(arr[:, 3], arr[:, 1] > report[1]["threshold"])
        with TemporaryDirectory() as tmp:
            p = Path(tmp)
            with self.assertRaisesRegex(ValueError, "unexpected source"):
                read(p, "test_label", DEV[0])
            with self.assertRaises(ValueError):
                run(p, p / "out")
            self.assertFalse((p / "out").exists())

    def test_publisher_digest_and_parser_share_immutable_snapshot(self):
        import hashlib
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        from scripts.predict_omega_xv_temporal_transfer import DEV, read

        data = ((",".join(["1"] * 38) + "\n") * 128).encode()
        h = hashlib.sha1(usedforsecurity=False)
        h.update(f"blob {len(data)}\0".encode())
        h.update(data)
        with TemporaryDirectory() as td:
            root = Path(td)
            file = root / "ServerMachineDataset" / "train" / (DEV[0] + ".txt")
            file.parent.mkdir(parents=True)
            file.write_bytes(data)
            with patch(
                "scripts.predict_omega_xv_temporal_transfer.subprocess.check_output",
                return_value=h.hexdigest().encode(),
            ):
                values, digest = read(root, "train", DEV[0])
                np.testing.assert_array_equal(values, np.ones((128, 38)))
                self.assertEqual(digest, hashlib.sha256(data).hexdigest())
                file.write_bytes(data.replace(b"1", b"2"))
                with self.assertRaisesRegex(ValueError, "frozen publisher blob"):
                    read(root, "train", DEV[0])
