"""Exact normal-history binding for cached partial-identification SCM evidence."""
from dataclasses import replace
import unittest

import numpy as np

from backend.investigator import scm_solver


class SCMHistoryIdentity(unittest.TestCase):
    def setUp(self):
        rng=np.random.default_rng(26064)
        a=rng.normal(size=(160,3))
        self.history=np.vstack((a,-a))
        self.changed=self.history.copy()
        self.changed[:,1]*=4
        self.cal=rng.normal(size=(39,28,3))
        self.obs=self.cal[0]+[0,1,0]
        self.model=scm_solver.fit_scm_models(self.history,[])
        self.options=dict(mode="bma_student_t",suppress_confounded_roots=True,partial_identification=True,alpha=.05)

    def compare(self,a,b):
        self.assertEqual(a.selected,b.selected)
        self.assertEqual(a.localized_nodes,b.localized_nodes)
        self.assertEqual(a.identifiability_status,b.identifiability_status)
        np.testing.assert_allclose(a.scores,b.scores)
        np.testing.assert_allclose(a.p_values,b.p_values)

    def test_same_median_different_history_is_not_valid_fit(self):
        for changed in (self.changed,self.history[::-1],np.concatenate((self.history[160:],self.history[:160]),axis=0)):
            np.testing.assert_array_equal(np.median(changed,axis=0),np.median(self.history,axis=0))
            with self.assertRaisesRegex(ValueError,"inconsistent fitted history or topology"):
                scm_solver.localize_scm(changed,self.cal,self.obs,[],fitted=self.model,**self.options)

    def test_new_fit_and_exact_copy_match(self):
        direct=scm_solver.localize_scm(self.history,self.cal,self.obs,[],**self.options)
        for copied in (self.history,self.history.copy(),np.asfortranarray(self.history)):
            cached=scm_solver.localize_scm(copied,self.cal,self.obs,[],fitted=self.model,**self.options)
            self.compare(cached,direct)
        fresh=scm_solver.fit_scm_models(self.changed,[])
        self.compare(scm_solver.localize_scm(self.changed,self.cal,self.obs,[],fitted=fresh,**self.options),
                     scm_solver.localize_scm(self.changed,self.cal,self.obs,[],**self.options))

    def test_missing_fit_receipt_and_bad_topology_still_fail_closed(self):
        with self.assertRaises(ValueError):
            scm_solver.localize_scm(self.history,self.cal,self.obs,[],fitted=replace(self.model,history_digest=b""),**self.options)
        with self.assertRaises(ValueError):
            scm_solver.localize_scm(self.history,self.cal,self.obs,[(0,1)],fitted=self.model,**self.options)

    def test_discovery_refits_changed_normal_history(self):
        options=dict(self.options,discover_topology=True)
        direct=scm_solver.localize_scm(self.changed,self.cal,self.obs,[],**options)
        recovered=scm_solver.localize_scm(self.changed,self.cal,self.obs,[],fitted=self.model,**options)
        self.compare(recovered,direct)

    def test_round_trip_default_no_cache_unchanged(self):
        # This scoped gate does not change the legacy non-partial default path.
        direct=scm_solver.localize_scm(self.history,self.cal,self.obs,[])
        cached=scm_solver.localize_scm(self.history,self.cal,self.obs,[],fitted=self.model)
        self.compare(cached,direct)

if __name__=="__main__":
    unittest.main()
