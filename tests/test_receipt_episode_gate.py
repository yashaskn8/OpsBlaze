import json
import unittest

from backend.evaluation.receipt_episode_gate import EpisodePolicy,ReceiptEpisodeGate
from backend.timeseries_intelligence import HysteresisAlertGate


POLICY=EpisodePolicy("opaque.test.epoch",1_000_000,5.)


def observe(g,slot,score,*,receipt_lag=10,issue_lag=20):
    t=slot*POLICY.cadence_us
    return g.observe(t,t+receipt_lag,t+issue_lag,score)


class ReceiptGate(unittest.TestCase):
    def test_legacy_cooldown_blinds_new_event_after_confirmed_recovery(self):
        old,zero=HysteresisAlertGate(5.),HysteresisAlertGate(5.,cooldown=0)
        g=ReceiptEpisodeGate(POLICY)
        seq=[8.]+[0.]*6+[100.]
        baseline=[old.update(s) for s in seq]
        strongest=[zero.update(s) for s in seq]
        got=[observe(g,i,s) for i,s in enumerate(seq)]
        self.assertFalse(baseline[-1])
        self.assertTrue(strongest[-1])
        self.assertEqual(got[6].closed_ordinal,1)
        self.assertEqual(got[-1].opened_ordinal,2)

    def test_exact_retry_is_not_new_evidence_or_new_alert(self):
        fresh=ReceiptEpisodeGate(POLICY)
        self.assertEqual(observe(fresh,0,8.).opened_ordinal,1)
        retry=observe(fresh,0,8.,issue_lag=21)
        self.assertFalse(retry.accepted)
        self.assertIsNone(retry.opened_ordinal)
        observe(fresh,1,0.)
        for _ in range(6):
            d=observe(fresh,1,0.)
            self.assertFalse(d.accepted)
        self.assertEqual(fresh.checkpoint()["quiet_streak"],1)
        self.assertEqual(observe(fresh,2,9.).open_ordinal,1)

    def test_unknown_and_missing_break_recovery_without_closing_incident(self):
        g=ReceiptEpisodeGate(POLICY)
        observe(g,0,8.)
        for i in range(1,4):
            observe(g,i,0.)
        missing=observe(g,4,None)
        self.assertFalse(missing.available)
        self.assertEqual(missing.state,"UNKNOWN")
        self.assertEqual(missing.open_ordinal,1)
        d=observe(g,9,0.)
        self.assertEqual(d.missing_slots,4)
        for i in range(10,14):
            self.assertEqual(observe(g,i,0.).open_ordinal,1)
        self.assertEqual(observe(g,14,0.).closed_ordinal,1)

    def test_checkpoint_roundtrip_preserves_retry_and_recovery_identity(self):
        a=ReceiptEpisodeGate(POLICY)
        observe(a,0,8.)
        observe(a,1,0.)
        b=ReceiptEpisodeGate.resume(POLICY,json.loads(json.dumps(a.checkpoint())))
        for i,v in [(1,0.),(2,0.),(3,None),(8,7.),*[(j,0.) for j in range(9,15)],(15,9.)]:
            self.assertEqual(observe(a,i,v),observe(b,i,v))
        self.assertEqual(a.checkpoint(),b.checkpoint())
        self.assertEqual(a.checkpoint()["open_ordinal"],2)
        with self.assertRaises(ValueError):
            ReceiptEpisodeGate.resume(EpisodePolicy("different",1_000_000,5.),a.checkpoint())
        cp=a.checkpoint();cp["quiet_streak"]=6
        with self.assertRaises(ValueError):
            ReceiptEpisodeGate.resume(POLICY,cp)

    def test_bad_clock_or_conflicting_receipt_rejected_atomically(self):
        a=ReceiptEpisodeGate(POLICY)
        observe(a,2,8.)
        expect=a.checkpoint()
        bad=[(1_000_000,3_000_000,4_000_000,8.), # late observation evidence
             (2_000_000,2_000_010,2_000_030,9.), # conflict
             (3_000_000,4_000_000,3_000_000,8.), # unavailable at issue
             (2_500_000,2_500_010,2_500_020,8.), # off-grid
             (3_000_000,3_000_010,3_000_020,float("nan"))]
        for args in bad:
            with self.assertRaises(ValueError):
                a.observe(*args)
            self.assertEqual(a.checkpoint(),expect)

    def test_zero_threshold_not_alarm_without_positive_evidence(self):
        p=EpisodePolicy("zero",10,0.,release_k=1)
        g=ReceiptEpisodeGate(p)
        self.assertIsNone(g.observe(0,0,0,0.).open_ordinal)
        self.assertEqual(g.observe(10,10,10,1.).opened_ordinal,1)
        self.assertEqual(g.observe(20,20,20,0.).closed_ordinal,1)
        self.assertEqual(g.observe(30,30,30,1.).opened_ordinal,2)

    def test_contiguous_observations_match_strong_zero_cooldown(self):
        a=ReceiptEpisodeGate(POLICY); b=HysteresisAlertGate(5.,release_k=6,cooldown=0)
        for i,s in enumerate(([6.,2.,0.,0.,1.,2.,0.,0.,0.,8.,3.] *20)):
            self.assertEqual(observe(a,i,s).open_ordinal is not None,b.update(s))

    def test_resume_rejects_wrong_evidence_status_and_boolean_clock(self):
        a=ReceiptEpisodeGate(POLICY); observe(a,0,8.)
        cp=a.checkpoint();cp["last_state"]="RELEASED"
        with self.assertRaises(ValueError):
            ReceiptEpisodeGate.resume(POLICY,cp)
        with self.assertRaises(ValueError):
            a.observe(True,10,20,5.)
        cp=a.checkpoint();cp["last_score"]=None
        with self.assertRaises(ValueError):
            ReceiptEpisodeGate.resume(POLICY,cp)
