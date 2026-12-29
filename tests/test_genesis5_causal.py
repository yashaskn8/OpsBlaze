"""Behavioral controls, not an accuracy or benchmarking population."""
import numpy as np
import unittest

from scripts.genesis5_causal import _subsets, localize


def _chain():
    r = np.random.default_rng(12)

    def draw(n):
        a = r.normal(size=(n, 4))
        a[:, 1] = 1.2*a[:, 0] + .3*a[:, 1]
        a[:, 2] = -.9*a[:, 1] + .5*a[:, 2]
        return a

    return draw(400), np.stack([draw(24) for _ in range(40)]), draw(24)


class CausalBehavior(unittest.TestCase):
    def test_cascade_root_repair_and_units_without_false_completion(self):
        fit, cal, obs = _chain()
        obs += np.array([4., 4.8, -4.32, 0])
        graph = [((0, 1), (1, 2))]
        snapshot = tuple(a.copy() for a in (fit, cal, obs))
        result = localize(fit, cal, obs, graph)
        assert result.selected == (0,) and result.propagation_nodes == (1, 2)
        assert result.propagation_edges == ((0, 1), (1, 2))
        assert not result.complete
        units = np.array([1e5, .1, 1e-3, 19])
        translated = localize(fit*units-4, cal*units-4, obs*units-4, graph)
        assert translated == result
        for old, current in zip(snapshot, (fit, cal, obs), strict=True):
            np.testing.assert_array_equal(old, current)


    def test_unobservable_extra_root_remains_optional_across_alternative_dags(self):
        r = np.random.default_rng(17)
        fit = r.normal(size=(500, 3))
        cal = r.normal(size=(45, 24, 3))
        obs = r.normal(size=(24, 3))
        obs[:, 1:] += 7
        graphs = [((1, 2),), ((2, 0),)]
        result = localize(fit, cal, obs, graphs)
        assert result.selected == (1,) and 2 in result.ambiguous
        assert (1,) in result.alternatives and (1, 2) in result.alternatives
        assert not result.complete and result == localize(fit, cal, obs, graphs[::-1])


    def test_identical_reference_block_cannot_pass_global_rank_gate(self):
        fit, cal, _ = _chain()
        # Every matched calibration block tied with the query, including under shifts.
        cal = np.repeat(cal[:1] + np.array([4., 2., -4., 0]), len(cal), axis=0)
        result = localize(fit, cal, cal[0], [()])
        assert result.selected == result.propagation_nodes == result.propagation_edges == ()
        assert result.alternatives == ((),) and not result.complete


    def test_greedy_joint_covariance_updates_match_dense_log_likelihood(self):
        r = np.random.default_rng(5)
        z = r.normal(size=(4, 5))
        a = r.normal(size=(5, 5))
        cov = a @ a.T + np.eye(5)
        tau = np.array([5., 1., 3., 4., 2.])
        modifier = r.normal(size=z.shape)
        score, order, _ = _subsets(z, modifier, cov, tau)
        import math

        base = np.linalg.slogdet(cov)[1]
        for row in range(len(z)):
            assert set(order[row]) == set(range(5))
            for k in range(1, 6):
                selected = order[row, :k]
                trial = cov.copy()
                trial[selected, selected] += tau[selected]
                shift = z[row] @ (np.linalg.solve(cov, z[row])-np.linalg.solve(trial, z[row]))
                expected = (.5*(shift - np.linalg.slogdet(trial)[1]+base)
                            + modifier[row, selected].sum() - k*math.log(2) - math.log(math.comb(5, k)))
                self.assertAlmostEqual(score[row, k], expected, delta=1e-10)


    def test_invalid_history_or_cyclic_graph_fail_closed(self):
        fit, cal, obs = _chain()
        with self.assertRaisesRegex(ValueError, "cyclic"):
            localize(fit, cal, obs, [[(0, 1), (1, 0)]])
        with self.assertRaisesRegex(ValueError, "constant"):
            localize(fit*0., cal, obs, [()])
        with self.assertRaisesRegex(ValueError, "finite bounded"):
            localize(fit, cal, np.full_like(obs, np.nan), [()])


    def test_prehistory_only_graph_does_not_assign_instantaneous_direction(self):
        from scripts.genesis5_causal import graph_hypotheses

        r = np.random.default_rng(13)
        x = r.normal(size=(1000, 3))
        x[:, 1] = 1.3*x[:, 0] + .3*x[:, 1]
        x[:, 2] = -.75*x[:, 1] + .3*x[:, 2]
        a, b = graph_hypotheses(x)
        assert a and set(a) == {(c, p) for p, c in b}
        assert graph_hypotheses(np.ones((100, 3))) == ((),)
        y = r.normal(size=(1000, 3))
        y[1:, 1] = .8*y[:-1, 0] + .8*y[1:, 0] + .2*y[1:, 1]
        assert graph_hypotheses(y) == (((0, 1),),)
