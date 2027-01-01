from datetime import date
import unittest
import numpy as np


from scripts.genesis32_forward_guard import forward_risk_split


class TestForwardRiskSplit(unittest.TestCase):
    def test_purge_all_boundary_crossers_and_equality(self):
        o=[98, 96, 99, 97, 100, 101, 96, 100]
        k=[2, 1, 1, 3, 1, 2, 3, 2]
        y=[1, 0, 1, 0, 0, 1, 1, 1]
        s=forward_risk_split(o,k,y,100)
        assert s.train.tolist()==[1,6]
        assert s.validation.tolist()==[4,5,7]
        assert s.purged.tolist()==[0,2,3]
        assert (s.latest_fit_outcome,s.earliest_validation_origin)==(99,100)
        assert not s.train.flags.writeable

    def test_literal_calendar_oracle_randomized(self):
        # Fixed balanced anchors guarantee both classes on both sides;
        # hundreds of adversarial unordered date/offset rows and cutoffs.
        rng=np.random.default_rng(3202)
        for t in range(200):
            cutoff=1000+t
            other=rng.integers(cutoff-10,cutoff+10,size=61)
            origin=np.r_[cutoff-5,cutoff-6,cutoff,cutoff+1,other]
            offset=np.r_[1,1,1,1,rng.integers(1,4,size=len(other))]
            labels=np.r_[0,1,0,1,rng.integers(0,2,size=len(other))]
            order=rng.permutation(len(origin))
            o,k,y=origin[order],offset[order],labels[order]
            train=[];val=[];purge=[]
            for i,(day,lead) in enumerate(zip(o,k,strict=True)):
                if day>=cutoff: val.append(i)
                elif day+lead<cutoff: train.append(i)
                else: purge.append(i)
            s=forward_risk_split(o,k,y,cutoff)
            assert [s.train.tolist(),s.validation.tolist(),s.purged.tolist()]==[train,val,purge]
            assert set(o[s.train]+k[s.train]).isdisjoint(set(o[s.validation]+k[s.validation]))
            assert np.array_equal(np.sort(np.r_[s.train,s.validation,s.purged]),np.arange(len(o)))

    def test_reject_invalid_or_noninformative(self):
        params=[
            ([7,8,10,11],[1,1,1,1],[0,1,0,1],True,{}),
            ([7,8,10,11],[1,1,1,1],[0,1,0,1],10,{"max_horizon":True}),
            ([False,True,False,True],[1,1,1,1],[0,1,0,1],10,{}),
            ([7,8,10,11],[True,True,True,True],[0,1,0,1],10,{}),
            ([7,8,10,11],[1,1,1,1],[False,True,False,True],10,{}),
            ([7,8,10,11],[1,1,1],[0,1,0,1],10,{}),
            ([7,8,10,11],[1,0,1,1],[0,1,0,1],10,{}),
            ([7,8,10,11],[1,4,1,1],[0,1,0,1],10,{}),
            ([7,8,10,11],[1,1,1,1],[0,-1,0,1],10,{}),
            ([7,8,10,11],[1,1,1,1],[0,2,0,1],10,{}),
            ([8,9,10.1,11],[1,1,1,1],[0,1,0,1],10,{}),
            ([7,8,10,11],[1,1,1,1],[0,1,0,1],0,{}),
            ([7,8,10,11],[1,1,1,1],[0,1,0,1],99,{}),
            ([7,8,10,11],[1,1,1,1],[0,0,0,1],10,{}),
            ([7,8,10,11],[1,1,1,1],[0,1,1,1],10,{}),
            (np.array([8,9,10,2**64-1],dtype=np.uint64),[1,1,1,1],[0,1,0,1],10,{}),
            ([8,9,10,date.max.toordinal()],[1,1,1,1],[0,1,0,1],10,{}),
            ([],[],[],10,{}),
        ]
        for origin,offset,labels,cutoff,kwargs in params:
            with self.subTest(origin=origin,offset=offset,labels=labels,cutoff=cutoff,kwargs=kwargs):
                with self.assertRaises(ValueError):
                    forward_risk_split(origin,offset,labels,cutoff,**kwargs)

    def test_historical_calendar_gap_example_no_random_split(self):
        # Calendar windows are genuinely disjoint, irrespective of repeated devices.
        cutoff=date(2025,12,18).toordinal()
        d1=date(2025,11,28).toordinal()
        d2=date(2026,2,10).toordinal()
        periods=np.array([d1,d2,d1+1,d2+1])
        s=forward_risk_split(periods,[2,1,1,1],[1,1,0,0],cutoff)
        assert s.train.tolist()==[0,2] and s.validation.tolist()==[1,3]
        assert not len(s.purged)
