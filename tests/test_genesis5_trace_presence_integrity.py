"""Source-level evidence admission: incomplete trace metadata cannot become confidence."""
import unittest

from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case
from backend.evaluation.enriched_rca_features import extract_enriched_log_features, extract_observed_trace_features


def measured_sources():
    log = extract_enriched_log_features(
        [(i,"target","INFO ok") for i in range(20)]+[(100+i,"target","ERROR RuntimeException failure") for i in range(20)],
        inject_time=100.)
    trace = extract_observed_trace_features(
        [(f"t{i}","s",None,"quiet","op",float(i),1000,200) for i in range(20)]
        +[(f"u{i}","s",None,"quiet","op",100.+i,1000,500) for i in range(20)],
        inject_time=100.)
    return log,trace


def rank(log,trace,observed=False):
    return rank_causal_case(candidates=["target","quiet"],series_by_column={},log_v2=log,trace_v2=trace,
                            config=CausalEngineConfig(require_observed_trace_comparability=observed))


class TracePresenceIntegrity(unittest.TestCase):
    def test_truncated_prefix_cannot_flip_ranking_or_inflate_confidence(self):
        log,trace=measured_sources()
        incomplete = {**trace,"observation_counts":{**trace["observation_counts"],"row_budget_reached":1}}
        for observed in (False,True):
            with self.subTest(observed=observed):
                expected = rank(log,None,observed)
                corrected = rank(log,incomplete,observed)
                assert corrected==expected
                assert expected["ranking"][0]=="target"
                assert expected["evidence_quality"]==.1
                assert all(h["trace_score"]==0 for h in corrected["hypotheses"])

    def test_metadata_or_extraneous_roster_cannot_create_measured_trace_modality(self):
        log,_=measured_sources()
        metadata = {"service_stats":{},"status_code_coverage":1.,
                    "observation_counts":{"row_budget_reached":0},"edges":[],"edges_v2":[]}
        for trace in (metadata,{**metadata,"service_stats":{"unknown":{"pre_spans":20,"post_spans":20}}},
                      {**metadata,"observation_counts":{"row_budget_reached":False}},
                      {**metadata,"observation_counts":None}):
            for observed in (False,True):
                assert rank(log,trace,observed)==rank(log,None,observed)

    def test_complete_trace_with_status_support_still_contributes(self):
        log,trace = measured_sources()
        for observed in (False,True):
            valid = rank(log,trace,observed)
            empty = rank(log,None,observed)
            assert next(h["trace_score"] for h in valid["hypotheses"] if h["service"]=="quiet") > 0
            assert valid["evidence_quality"] > empty["evidence_quality"]
            # Historical summaries did not carry row-budget metadata. Keep a
            # valid legacy replay path, not implicit trust in a truncated one.
            if not observed:
                legacy = dict(trace)
                legacy.pop("observation_counts")
                assert rank(log,legacy)==valid

    def test_topology_only_context_does_not_create_status_coverage(self):
        log,_=measured_sources()
        summary = {"edges":[["target","quiet"]],"service_stats":{},"status_code_coverage":1.}
        expected = rank(log,None,True)
        actual = rank(log,summary,True)
        assert actual["evidence_quality"]==expected["evidence_quality"]
        assert actual["confidence"]==expected["confidence"]
        assert all(h["trace_score"]==0 for h in actual["hypotheses"])
