"""Behavior and numerical invariants for the independent group research adapter."""
import unittest
import numpy as np

from scripts.genesis5_group_attribution import _adjust, _rank_gate, localize


class GroupAttributionBehavior(unittest.TestCase):
    def test_marginal_and_no_context_are_identical_and_group_clone_does_not_add_votes(self):
        rng = np.random.default_rng(83)
        fit = rng.normal(size=(48,2,32,6))
        cal = rng.normal(size=(40,2,32,6))
        q = rng.normal(size=(2,32,6))
        q[1,:,2:4] += 9.
        groups = [0,0,1,1,2,2]
        result = localize(fit,cal,q,groups)
        assert result.selected == (1,) and result.marginal_selected == (1,) and not result.complete
        assert result == localize(fit,cal,q,groups,use_context=False)
        clone = lambda a: np.concatenate([a,a[...,2:3]],axis=-1)
        assert result == localize(clone(fit),clone(cal),clone(q),groups+[1])
        # Positive scale changes in arbitrary units plus coordinate offsets.
        units = np.array([.001,40.,1e5,3,90,1e-4])
        transformed = localize(fit*units+5,cal*units+5,q*units+5,groups)
        assert transformed.selected == result.selected
        np.testing.assert_allclose([p for _,p in transformed.null_reference_ranks],
                                   [p for _,p in result.null_reference_ranks])

    def test_unobserved_coordinates_do_not_clear_or_inflate_unknown_group(self):
        rng = np.random.default_rng(90)
        fit = rng.normal(size=(30,2,12,4))
        cal = rng.normal(size=(30,2,12,4))
        q = rng.normal(size=(2,12,4))
        q[:,:,2:] = np.nan
        result = localize(fit,cal,q,[0,0,1,1])
        assert 1 in result.unknown_groups and 1 not in result.ranking
        assert 1 not in result.selected and not result.complete
        # An unknown admitted calibration coordinate is not a benign zero.
        panel = np.zeros((24+39+1,2))
        panel[-1] = [100,100]
        panel[24:26,1] = np.nan
        picked, p, _ = _rank_gate(panel,24,(0,1))
        assert not picked and p == {0:3/40,1:3/40}

    def test_rank_gate_ties_and_full_calibration_denominator(self):
        panel = np.ones((24+39+1,2))
        picked, p, _ = _rank_gate(panel,24,(0,1))
        assert not picked and p == {0:1.,1:1.}
        panel[-1,0] = 1.1
        picked, p, _ = _rank_gate(panel,24,(0,1))
        assert picked == (0,) and p == {0:1/40,1:1.}

    def test_context_is_accepted_only_on_healthy_chronological_support(self):
        rng = np.random.default_rng(21)
        x = rng.uniform(0,4,size=(81,2))
        group = np.column_stack([1.+2*x[:,0]+.03*rng.normal(size=len(x)),
                                 rng.normal(size=len(x))])
        x[-1,0] = 20.
        adjusted, eligible, unsupported = _adjust(group,x,64)
        assert eligible == (0,) and unsupported == (0,)
        assert np.isnan(adjusted[-1,0])
        assert np.mean(np.abs(adjusted[:64,0])) < .1
        np.testing.assert_equal(adjusted[:,1],group[:,1])

    def test_complete_high_dimensional_observation_and_novel_constants(self):
        rng = np.random.default_rng(29)
        fit = rng.normal(size=(24,2,8,171))
        cal = rng.normal(size=(19,2,8,171))
        q = rng.normal(size=(2,8,171))
        groups = [i//3 for i in range(171)]
        fit[...,0] = cal[...,0] = 5.
        q[0,...,0] = 5.
        q[1,...,0] = 6.
        snapshot = q.copy()
        out = localize(fit,cal,q,groups)
        assert 0 in out.unknown_groups and not out.complete
        assert len(out.ranking) == 57
        np.testing.assert_array_equal(q,snapshot)

    def test_invalid_extent_or_unmeasured_numeric_fails_closed(self):
        fit = np.zeros((24,2,8,4))
        cal = np.zeros((19,2,8,4))
        q = np.zeros((2,8,4))
        with self.assertRaisesRegex(ValueError,"bounded numeric"):
            localize(fit,cal,q+np.inf,[0,0,1,1])
        with self.assertRaisesRegex(ValueError,"invalid public"):
            localize(fit,cal,q,[0,0,1,True])
        result = localize(fit,cal,q,[0,0,1,1])
        assert not result.selected and not result.complete
