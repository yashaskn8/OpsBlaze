import unittest
import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from scripts import genesis34_forward_trajectory as f

class ForwardHazardResearchTests(unittest.TestCase):
    def test_vendor_supported_observed_trajectory_only(self):
        n=1500
        z=np.zeros((n,79+18*8),dtype=np.float32)
        b=z[:,79:].reshape(n,18,8)
        b[:,0,0]=20
        b[:,0,2]=2
        b[:750,0,2]=1
        b[:,0,3]=1
        b[:,0,7]=1
        md=np.r_[np.zeros(750,int),np.ones(750,int)]
        uid=np.arange(n)
        s=f.learn_scale(z,np.arange(n),md,uid,3)
        self.assertEqual(s[0,0],1);self.assertEqual(s[1,0],2);self.assertEqual(s[2,0],0)
        q=f.transform(z[:,79:],md,s)
        self.assertTrue(np.all(q[:,0]==1))
        # Absolute readings, missing flag, unsupported and not-observed lag carry no score.
        e=z[:5,79:].copy();a=e.reshape(5,18,8)
        a[0,0,0]=999.
        a[1,0,3]=0
        a[2,0,2]=-500.
        a[3,0,2]=2
        a[4,0,2]=2
        o=f.transform(e,np.array([0,0,0,2,-1]),s)
        np.testing.assert_array_equal(o[:,0],[1,0,-8,0,0])
        self.assertTrue(np.all(o[:,1:]==0))

    def test_repeated_risk_rows_do_not_manufacture_support(self):
        n=1000
        x=np.zeros((n,79+18*8),dtype=np.float32)
        z=x[:,79:].reshape(n,18,8);z[:,0,2]=3;z[:,0,3]=1
        # 1000 periods, only ten distinct origins.
        s=f.learn_scale(x,np.arange(n),np.zeros(n,int),np.arange(n)%10,1)
        self.assertFalse(np.any(s))

    def test_staged_predictions_exact(self):
        for seed in (7,17,33,77):
            rng=np.random.default_rng(seed);x=rng.normal(size=(1700,133));x[:,78]=rng.integers(1,4,len(x))
            y=(x[:,1]+.8*x[:,78]+x[:,91]>2).astype(int)
            model=HistGradientBoostingClassifier(max_iter=12,max_depth=4,early_stopping=False,random_state=seed).fit(x,y)
            p=f.qualify_stages(model,x[:128],(1,3,6,12))
            self.assertTrue(p['native_hazards_bitwise_equal'] and p['float32_risks_bitwise_equal'])
            self.assertRaises(ValueError,f.stage_hazards,model,x[:12],(3,2))

    def test_transform_reject_invalid_metadata(self):
        x=np.zeros((3,18*8));s=np.ones((1,54))
        for md,scale in (([0,1],s),([0.5,0,0],s),([0,0,0],s[:,:53]),([0,0,0],-s)):
            with self.assertRaises(ValueError):f.transform(x,md,scale)
        x[0,0]=np.nan
        with self.assertRaises(ValueError):f.transform(x,[0,0,0],s)

    def test_native_and_three_thread_exact(self):
        rng=np.random.default_rng(45)
        x=rng.normal(size=(5000,133));x[:,78]=rng.integers(1,4,len(x));y=(x[:,0]+x[:,78]>2).astype(int)
        model=HistGradientBoostingClassifier(max_iter=15,early_stopping=False).fit(x,y)
        from scripts import genesis24_model_hazard as opt
        a=f.exact_threaded_hazards(model,x[:512],1)
        b=f.exact_threaded_hazards(model,x[:512],3)
        np.testing.assert_array_equal(a,b)
        np.testing.assert_array_equal(a,opt.native_hazards(model,x[:512]))
