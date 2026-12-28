"""Lightweight direct controls from exact 07d source, not a benchmark."""
import unittest

from backend.evaluation.enriched_rca_features import (
    extract_enriched_trace_features,
    extract_observed_trace_features,
)
from backend.evaluation.multimodal_rca import (
    _trace_anomaly_evidence,
    rank_multimodal_case,
)
from backend.evaluation.observation_bounds import observed_rate_bounds
from backend.evaluation.observed_spans import observe_spans
from scripts.genesis2_reference_innovations import (
    by_trace,
    contrast_rates,
    infer_reference_sets,
    observe_rates,
)


def phase_rows(phase, statuses):
    return [(f'{phase}-{i}','s',None,'svc','op',phase*100.+i,1000.,status) for i,status in enumerate(statuses)]


def repeated_phase(blocks, *, mixed=False, errors=(0,)):
    rows=[]
    for b in range(blocks):
        for i in range(4):
            tid=f't-{b}-{i}';t=b*5.+.1*i
            failed=i<errors[b%len(errors)]
            rows.append((tid,'s1',None,'svc','op',t,1000.,500 if failed else 200))
            rows.append((tid,'s2',None,'svc','op',t+.01,1000.,None if mixed else 200))
    return rows


class SecondaryContracts(unittest.TestCase):
    def test_topology_ablation_ignores_even_real_edge(self):
        logs={'caller':{'err_surge_ratio':10.,'anomalous_error_surge':True},'callee':{'err_surge_ratio':4.,'anomalous_error_surge':True}}
        args={'candidates':['caller','callee'],'series_by_column':{},'log_summary':logs,'use_topology':False}
        control=rank_multimodal_case(**args,trace_summary={})
        actual=rank_multimodal_case(**args,trace_summary={'edges':[['caller','callee']]})
        self.assertEqual(actual,control)
        self.assertEqual(actual['ranking'],['caller','callee'])
        enabled=rank_multimodal_case(**(args|{'use_topology':True}),trace_summary={'edges':[['caller','callee']]})
        self.assertNotEqual(enabled,control)  # Real enabled topology can still influence the hypothesis.

    def test_operation_missing_baseline_does_not_imply_rate_increase(self):
        rows=phase_rows(0,[None]*10)+phase_rows(1,[500]*6+[200]*4)
        observed=extract_observed_trace_features(rows,inject_time=100.)['service_stats']['svc']
        self.assertEqual(observed['pre_known_statuses'],0)
        self.assertEqual(observed['max_op_err_delta'],.6)  # explicit historical proxy retained
        self.assertEqual(observed['max_op_err_delta_lower_bound'],0.)
        legacy=extract_enriched_trace_features(rows,inject_time=100.)['service_stats']['svc']
        self.assertNotIn('max_op_err_delta_lower_bound',legacy)

    def test_operation_complete_and_partially_identified_true_rate_increase(self):
        for normal,incident,expected in (([200]*10,[500]*6+[200]*4,.6),([None]*5+[200]*5,[500]*10,.5)):
            with self.subTest(normal=normal):
                observed=extract_observed_trace_features(phase_rows(0,normal)+phase_rows(1,incident),inject_time=100.)['service_stats']['svc']
                self.assertEqual(observed['max_op_err_delta_lower_bound'],expected)

    def test_strict_trace_scoring_abstains_on_unknown_outcome_comparison(self):
        trace=extract_observed_trace_features(phase_rows(0,[None]*10)+phase_rows(1,[500]*6+[200]*4),inject_time=100.)
        args={'candidates':['svc','quiet'],'series_by_column':{},'trace_summary':trace,'use_topology':False}
        historical=rank_multimodal_case(**args)
        strict=rank_multimodal_case(**args,require_observed_trace_comparability=True)
        self.assertTrue(historical['abstain'])  # The original release happened to abstain despite invented evidence.
        self.assertEqual(historical['hypotheses'][0]['trace_score'],4.281)
        self.assertIn('trace_error_surge(0.00->0.60)',historical['hypotheses'][0]['evidence'])
        self.assertTrue(strict['abstain'])
        self.assertEqual(strict['hypotheses'][0]['trace_score'],0.)

    def test_observed_traffic_silence_is_not_certified_collapse_or_latency(self):
        row={'pre_spans':20,'post_spans':0,'pre_errors':0,'post_errors':0,'pre_known_statuses':20,'post_known_statuses':0,'pre_p90_us':1000.,'post_p90_us':0.}
        self.assertEqual(_trace_anomaly_evidence(row)[0],5.5)
        self.assertEqual(_trace_anomaly_evidence(row,require_observed_comparability=True),(0.,[]))
        row.update(post_spans=10,post_p90_us=20000.,post_known_statuses=0)
        strict,why=_trace_anomaly_evidence(row,require_observed_comparability=True)
        self.assertGreater(strict,0.)
        self.assertTrue(any('p90_jump' in x for x in why))  # Independently measured latency remains valid.

    def test_definite_partial_error_increase_still_qualifies(self):
        row={'pre_spans':10,'post_spans':10,'pre_errors':0,'post_errors':10,'pre_known_statuses':5,'post_known_statuses':10}
        self.assertGreater(_trace_anomaly_evidence(row,require_observed_comparability=True)[0],0.)
        self.assertIsNone(observed_rate_bounds(3,2,5))
        self.assertIsNone(observed_rate_bounds(0,True,5))
        self.assertEqual(observed_rate_bounds(1,3,5),(.2,.6))
        self.assertIsNone(observed_rate_bounds(0,0,10**600))

    def test_strict_malformed_source_is_unavailable_not_an_error_or_latency_vote(self):
        row={"pre_spans": True, "post_spans": 10, "pre_errors": "bad", "post_errors": 10,
             "pre_known_statuses": 0, "post_known_statuses": 10, "pre_p90_us": True, "post_p90_us": 20_000}
        self.assertEqual(_trace_anomaly_evidence(row,require_observed_comparability=True),(0.,[]))

    def test_mixed_unknown_trial_does_not_establish_reference_negative(self):
        normal=observe_spans(repeated_phase(3,mixed=True)); incident=observe_spans(repeated_phase(3,errors=(4,)))
        def rates(obs,strict):
            groups=by_trace(obs)
            return observe_rates(obs,groups,list(groups),{},missing_status_bounds=strict)[0]
        legacy=contrast_rates(rates(normal,False),rates(incident,False))[1]
        ref=rates(normal,True)
        self.assertEqual(list(ref[('svc','op',False,'explicit_local_error')].values()),[[0,4,4]]*3)
        self.assertIn('svc',legacy)
        self.assertEqual(contrast_rates(ref,rates(incident,True),missing_status_bounds=True)[1],{})

    def test_full_root_set_unknown_reference_abstains_but_complete_reference_answers(self):
        incident=repeated_phase(3,errors=(4,))
        missing=repeated_phase(9,mixed=True)
        measured=repeated_phase(9)
        old=infer_reference_sets(missing,incident,['svc'])['reference_joint_set']
        new=infer_reference_sets(missing,incident,['svc'],require_observed_status_bounds=True)['reference_joint_set']
        control=infer_reference_sets(measured,incident,['svc'],require_observed_status_bounds=True)['reference_joint_set']
        self.assertEqual(old['roots'],['svc'])
        self.assertEqual(new['roots'],[])
        self.assertTrue(new['abstain'])
        self.assertEqual(control['roots'],['svc'])

    def test_background_block_not_counted_as_exclusive_witness(self):
        normal=repeated_phase(9,errors=(1,))
        incident=repeated_phase(3,errors=(4,4,1))
        old=infer_reference_sets(normal,incident,['svc'])
        new=infer_reference_sets(normal,incident,['svc'],require_observed_status_bounds=True)
        self.assertEqual(old['diagnostic']['unique_local_witness_traces'],9)
        self.assertEqual(new['diagnostic']['unique_local_witness_traces'],8)
        self.assertEqual(new['reference_joint_set']['roots'],['svc'])


if __name__=='__main__': unittest.main(verbosity=2)
