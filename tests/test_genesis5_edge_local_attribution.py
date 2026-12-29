"""Measured source-level edge controls, never a field accuracy population."""
from fractions import Fraction
import unittest

from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case
from backend.evaluation.edge_local_attribution import qualified_edge_contrasts
from backend.evaluation.enriched_rca_features import extract_enriched_log_features, extract_observed_trace_features


def paired_edge(caller, callee, pre, post, *, async_child=False):
    rows = []
    for phase, statuses in enumerate((pre,post)):
        for i,status in enumerate(statuses):
            tid = f"{caller}/{callee}/{phase}/{i}"
            ts = phase*100+i*.04
            rows.append((tid,"p",None,caller,"request",ts,12500,200))
            rows.append((tid,"c","p",callee,"request",
                         ts + (.020 if async_child else .001),3000,status))
    return rows


def fanout():
    candidates = ["caller1","caller2","good","bad"]
    rows, logs = [], []
    for phase in range(2):
        for caller in candidates[:2]:
            for i in range(20):
                tid = f"{phase}-{caller}-{i}"
                ts = phase*100+i*.05
                rows.extend([
                    (tid,"p",None,caller,"request",ts,12500,500 if phase else 200),
                    (tid,"g","p","good","request",ts+.001,3000,200),
                    (tid,"b","p","bad","request",ts+.006,3000,500 if phase else 200),
                ])
                logs.append((ts,caller,"ERROR upstream connection refused" if phase else "INFO ready"))
    return candidates, extract_observed_trace_features(rows,inject_time=100.), extract_enriched_log_features(logs,inject_time=100.)


def evaluate(candidates, trace, logs=None, metrics=None, *, strict=True, observed=True, adaptive=False):
    return rank_causal_case(candidates=candidates,series_by_column=metrics or {},trace_v2=trace,log_v2=logs,
                            config=CausalEngineConfig(enable_adaptive_fusion=adaptive,
                                                      require_observed_trace_comparability=observed,
                                                      require_edge_local_corroboration=strict))


class EdgeLocalAttribution(unittest.TestCase):
    def test_legacy_wrongly_rebroadcasts_remote_error_to_measured_healthy_edges(self):
        candidates, trace, log = fanout()
        legacy = evaluate(candidates,trace,log,strict=False,observed=False)
        healthy = next(h for h in legacy["hypotheses"] if h["service"]=="good")
        assert healthy["trace_score"] == healthy["log_score"] == healthy["metric_score"] == 0
        assert healthy["score"] > 0 and "corroborated_by_callers" in healthy["dependency_consistency"]
        observed = evaluate(candidates,trace,log,strict=False)
        assert "qualified_direct_edge_contrasts" not in observed
        corrected = evaluate(candidates,trace,log)
        assert {(e["caller"],e["callee"]) for e in corrected["qualified_direct_edge_contrasts"]} == {
            ("caller1","bad"),("caller2","bad")}
        assert corrected["observed_call_link_count"] == 4
        assert corrected["edge_evidence_clock_scope"] == "event_time_retrospective_not_as_of"
        assert corrected["unidentified_or_insufficient_link_count"] == 2
        assert corrected["limited_local_corroboration_entities"] == []
        assert "good" not in corrected["possible_root_hypotheses"]
        assert corrected["abstain"] and not corrected["root_set_complete"]
        assert corrected["abstain_reason"] == "unresolved_multiple_local_or_edge_hypotheses"
        assert all(h["earliest_onset_s"] is None for h in corrected["hypotheses"])

    def test_unknown_status_lower_bound_uses_all_callee_unknowns_adversarially(self):
        candidates = ["a","b"]
        for pre,post,expect in (
            ([None]*20,[500]*20,None),
            ([None]*10+[200]*10,[500]*20,Fraction(1,2)),
            ([200]*20,[500]*10+[None]*10,Fraction(1,2)),
            ([None]*10+[200]*10,[500]*10+[None]*10,None),
            ([500]*10+[200]*10,[500]*10+[200]*10,None),
        ):
            with self.subTest(expect=expect):
                trace = extract_observed_trace_features(paired_edge("a","b",pre,post),inject_time=100.)
                ev = qualified_edge_contrasts(trace,candidates)
                if expect is None:
                    assert not ev.contrasts and ev.insufficient_or_unidentified_count == 1
                else:
                    edge, = ev.contrasts
                    assert edge.lower_delta() == expect
                    # Enumerate all omitted status assignments consistent with
                    # the observed phase marginals; the minimum is the bound.
                    compatible = [Fraction(edge.post_errors+q,edge.post_calls)
                                  - Fraction(edge.pre_errors+p,edge.pre_calls)
                                  for p in range(edge.pre_possible_unknown+1)
                                  for q in range(edge.post_possible_unknown+1)]
                    assert min(compatible)==edge.lower_delta()

    def test_parent_link_with_conflicting_clock_and_no_overlap_does_not_witness_edge(self):
        trace = extract_observed_trace_features(
            paired_edge("a","b",[200]*20,[500]*20,async_child=True),inject_time=100.)
        assert trace["edges"] == [["a","b"]] and trace["edges_v2"] == []
        r = evaluate(["a","b"],trace)
        assert r["qualified_direct_edge_count"] == 0
        assert r["unidentified_or_insufficient_link_count"] == 1
        assert not r["root_set_complete"] and not r["limited_local_corroboration_entities"]

    def test_cyclic_observed_links_do_not_promote_directions_or_discount_other_roots(self):
        trace = extract_observed_trace_features(
            paired_edge("a","b",[200]*20,[500]*20)+paired_edge("b","a",[200]*20,[500]*20),
            inject_time=100.)
        metrics = {"a_cpu":([10.]*20,[80.]*20),"b_cpu":([10.]*20,[75.]*20)}
        r = evaluate(["a","b"],trace,metrics=metrics)
        assert r["qualified_direct_edge_count"] == 2
        assert r["observed_feedback_components_direction_unresolved"] == [["a","b"]]
        assert r["limited_local_corroboration_entities"] == []
        assert r["possible_root_hypotheses"] == ["a","b"] and r["abstain"]

    def test_local_witness_is_distinct_and_support_never_adds_a_broadcast_vote(self):
        candidates,trace,logs = fanout()
        metrics = {"bad_cpu":([10.]*20,[80.]*20),"good_cpu":([10.]*20,[79.]*20)}
        r = evaluate(candidates,trace,logs,metrics)
        assert r["limited_local_corroboration_entities"] == ["bad"]
        assert "good" in r["possible_root_hypotheses"]  # Local competitor survives.
        assert r["abstain"] and not r["root_set_complete"]
        good = next(h for h in r["hypotheses"] if h["service"]=="good")
        assert "corroboration" not in good["dependency_consistency"]
        assert all(h["earliest_onset_s"] is None for h in r["hypotheses"])

    def test_inconsistent_counts_and_duplicate_conflicts_cannot_witness(self):
        _, trace, _ = fanout()
        edges = trace["edges_v2"]
        candidate = ["caller1","caller2","bad","good"]
        corrupt = {**trace,"edges_v2":[{**edges[0],"pre_calls":21},*edges[1:]]}
        assert not qualified_edge_contrasts(corrupt,candidate).contrasts
        dup = {**trace,"edges_v2":[*edges,{**edges[0],"post_err_calls":19}]}
        assert qualified_edge_contrasts(dup,candidate).status=="CONFLICTING_EDGE_COUNTS"
        replay = {**trace,"edges_v2":[*edges,edges[0]]}
        assert qualified_edge_contrasts(replay,candidate)==qualified_edge_contrasts(trace,candidate)
        incomplete = {**trace,"observation_counts":{**trace["observation_counts"],"row_budget_reached":1}}
        assert not qualified_edge_contrasts(incomplete,candidate).contrasts
        imprecise = {**trace,"observation_counts":{**trace["observation_counts"],"rows_read":1}}
        assert qualified_edge_contrasts(imprecise,candidate).status == "INCONSISTENT_TRACE_ROSTER"

    def test_legacy_modes_and_optional_single_candidate_do_not_claim_complete_root_set(self):
        for factory in (CausalEngineConfig,CausalEngineConfig.omega_x_v3,CausalEngineConfig.omega_xi_v4,
                        CausalEngineConfig.omega_xii_v5,CausalEngineConfig.omega_xiii_v6):
            assert factory().require_edge_local_corroboration is False
        with self.assertRaisesRegex(ValueError,"requires observed"):
            evaluate(["a","b"],{},strict=True,observed=False)
        metrics = {"a_cpu":([10.]*20,[80.]*20),"b_cpu":([10.]*20,[10.]*20)}
        old = evaluate(["a","b"],None,metrics=metrics,strict=False,observed=False)
        candidate = evaluate(["a","b"],None,metrics=metrics)
        assert old["ranking"]==candidate["ranking"] and old["abstain"]==candidate["abstain"]
        assert not candidate["root_set_complete"]
        assert candidate["confidence_kind"]=="uncalibrated_ranking_score_not_root_set_probability"
        names, trace, logs = fanout()
        unbound = rank_causal_case(
            candidates=names, series_by_column={}, trace_v2=trace, log_v2=logs,
            config=CausalEngineConfig(require_observed_trace_comparability=True,
                                      require_edge_local_corroboration=True,
                                      require_closed_span_receipts=True),
        )
        assert unbound["qualified_direct_edge_count"] == 0
        assert unbound["edge_evidence_clock_scope"] == "unavailable"
