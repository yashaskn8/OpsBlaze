"""Defensive local red-team controls: causal mechanism and current health identity."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import permutations
import unittest

from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.evidence_model import build_evidence_record
from backend.probes.read_only_collectors import collect_trace_evidence

NOW = datetime(2026,1,1,tzinfo=UTC)


def local(kind,payload,*,service="store",source="fixture",age=0,identity=None,availability="OBSERVED",version=None):
    ts = NOW-timedelta(seconds=age)
    return build_evidence_record(source_kind=kind, target_service=service, source_id=source,
                                 observed_at=ts,ingested_at=max(ts,NOW),payload=payload,
                                 evidence_id=identity,availability=availability,target_version=version)


def health(good,**kw):
    return local("service_health",{"status_code":200 if good else 503,"healthy":good},**kw)


def call_failures(n):
    return collect_trace_evidence("store",[
        {"caller":f"c{i}","callee":"store","error":True} for i in range(n) for _ in range(4)
    ],observed_at=NOW)


def report(records):
    return analyze_operational_evidence(records,now=NOW)


class CurrentEvidenceRedTeam(unittest.TestCase):
    def test_trace_fanout_never_manufactures_generic_application_fault(self):
        resource = local("resource_queue_metrics",{"saturated":True,"cpu_utilization":.95})
        baseline = report([resource])
        assert [(x["fault_class"],x["ordinal_score"]) for x in baseline.root_causes]==[("resource_pressure",4.75)]
        for n in (1,4,12,20):
            with self.subTest(callers=n):
                trace = call_failures(n)
                corrected = report([resource,trace])
                assert corrected.root_causes == baseline.root_causes
                assert corrected.recommendations == baseline.recommendations
                assert all(h.fault_class!="application_failure" for h in corrected.hypotheses)
                assert all(not r.auto_execute for r in corrected.recommendations)
                no_local = report([trace])
                assert no_local.decision=="ABSTAIN" and not no_local.root_causes

    def test_real_local_application_and_typed_remote_failure_survive_bounded_corroboration(self):
        app = health(False)
        dep = local("service_health",{"status_code":None,"healthy":False,"transport_error":"connection refused"})
        database = local("postgresql_observation",{"reachable":True,"contended":True})
        for observed,cause,score in ((app,"application_failure",5.0),
                                     (dep,"dependency_unavailable",6.5),
                                     (database,"database_contention",7.0)):
            for n in (1,4,12):
                with self.subTest(cause=cause,callers=n):
                    trace = call_failures(n)
                    out = report([trace,observed])
                    root, = out.root_causes
                    assert root["fault_class"]==cause and root["ordinal_score"]==score
                    assert set(root["supporting_evidence_ids"])=={trace.evidence_id,observed.evidence_id}
                    assert not out.recommendations[0].auto_execute

    def test_recent_health_recovery_is_not_current_failure_or_stable_clear(self):
        fail,good = health(False,age=4),health(True)
        for rows in ([fail,good],[good,fail],[fail,good,fail]):
            out = report(rows)
            assert out.decision=="ABSTAIN" and out.root_causes==out.recommendations==()
            assert "AMBIGUOUS_PRIMARY_HEALTH" in out.abstention_reasons
            assert out.evidence_summary["superseded_health_evidence_ids"] == [fail.evidence_id]
            assert out.evidence_summary["unresolved_health_evidence_ids"] == [good.evidence_id]
        newest_failure = health(False)
        older_healthy = health(True,age=4)
        out = report([newest_failure,older_healthy])
        assert out.decision=="RECOMMEND_RECOVERY"
        assert out.root_causes[0]["supporting_evidence_ids"] == [newest_failure.evidence_id]
        stale_failure = health(False,age=600)
        assert report([stale_failure,good]).decision=="NO_FAULT_CONFIRMED"

    def test_equal_time_and_distinct_source_or_revision_disagreement_stays_unknown(self):
        cases = (
            [health(False),health(True)],
            [health(False,source="probe-A",age=1),health(True,source="probe-B")],
            [health(False,version="old",age=1),health(True,version="new")],
        )
        for rows in cases:
            for ordering in permutations(rows):
                out=report(list(ordering))
                assert out.decision=="ABSTAIN" and not out.root_causes
                assert set(out.evidence_summary["unresolved_health_evidence_ids"]) == {r.evidence_id for r in rows}
        independent = local("resource_queue_metrics",{"saturated":True,"cpu_utilization":.95})
        out = report([*cases[0],independent])
        assert out.decision=="RECOMMEND_RECOVERY"
        assert [(r["fault_class"],r["supporting_evidence_ids"]) for r in out.root_causes] == [
            ("resource_pressure",[independent.evidence_id])]
        assert "unresolved_health_evidence_ids" in out.evidence_summary

    def test_unknown_and_unavailable_new_heads_cannot_reuse_prior_failure(self):
        failure = health(False,age=5)
        for newer in (
            local("service_health",{"health_state":"UNKNOWN","healthy":None,"status_code":200}),
            local("service_health",{},availability="UNAVAILABLE"),
            local("service_health",{},availability="MISSING"),
        ):
            out = report([failure,newer])
            assert out.decision=="ABSTAIN" and out.root_causes==out.recommendations==()
            assert newer.evidence_id in out.evidence_summary["unresolved_health_evidence_ids"]
        held = local("service_health",{},availability="MISSING",age=5)
        assert report([failure,held]).decision=="RECOMMEND_RECOVERY"

    def test_missing_endpoint_and_authorization_responses_are_not_application_failure(self):
        for payload in (
            {"status_code":401,"healthy":False},
            {"status_code":404,"healthy":False},
            {"status_code":None,"healthy":False},
            {"status_code":"503","healthy":False},
            {"status_code":503,"healthy":True,"health_state":"HEALTHY"},
        ):
            with self.subTest(payload=payload):
                observed = local("service_health",payload)
                out = report([observed])
                assert out.decision=="ABSTAIN" and not out.root_causes
                assert observed.evidence_id in out.evidence_summary["unresolved_health_evidence_ids"]

    def test_invalid_typed_envelope_cannot_crash_or_support_cause(self):
        good = health(False)
        for key,value in (
            ("observed_at",NOW.replace(tzinfo=None)),
            ("ingested_at",NOW-timedelta(seconds=1)),
            ("freshness_window_seconds",10**1000),
            ("freshness_window_seconds",True),
            ("source_kind",[]),
            ("source_id",[]),
            ("availability","UNVERIFIED"),
            ("target_version",[]),
        ):
            with self.subTest(field=key):
                invalid = replace(good,**{key:value})
                out = report([invalid])
                assert out.decision=="ABSTAIN" and out.root_causes==out.recommendations==()
                assert "INVALID_EVIDENCE_ENVELOPE" in out.abstention_reasons
                assert out.evidence_summary["invalid_envelope_ids"] == [good.evidence_id]
                # A bad envelope cannot reuse a good receipt's identity either.
                both=report([invalid,good])
                assert "CONFLICTING_EVIDENCE_IDENTITY" in both.abstention_reasons
                assert not both.root_causes

    def test_future_health_within_legacy_skew_is_not_a_measured_current_failure(self):
        out = report([health(False,age=-1)])
        assert out.decision=="ABSTAIN" and not out.root_causes
