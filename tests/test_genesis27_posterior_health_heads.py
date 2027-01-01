from datetime import UTC,datetime,timedelta
import unittest

from backend.investigator.causal_engine import analyze_operational_evidence,compute_causal_posterior
from backend.investigator.evidence_model import build_evidence_record

NOW=datetime(2027,1,1,tzinfo=UTC)


def health(svc,age,healthy,source,identity,availability="OBSERVED"):
    payload={"status_code":200 if healthy else 503,"healthy":healthy} if availability=="OBSERVED" else {}
    return build_evidence_record(source_kind="service_health",source_id=source,target_service=svc,source_version="v1",
        target_version="v1",observed_at=NOW-timedelta(seconds=age),ingested_at=NOW,availability=availability,
        evidence_id=identity,payload=payload)


def rec(kind,svc,payload,identity):
    return build_evidence_record(source_kind=kind,target_service=svc,source_id=kind,source_version="v1",
        target_version="v1",observed_at=NOW-timedelta(seconds=1),ingested_at=NOW,payload=payload,evidence_id=identity)


class CurrentHealthPosterior(unittest.TestCase):
    def setUp(self):
        self.base=[rec("service_dependencies","gw",{"edges":[["gw","db"]]},"topology"),
                   health("db",1,False,"probe","db-fault"),
                   rec("postgresql_observation","db",{"reachable":True,"contended":True,"ungranted_locks":4},"db-direct")]

    def posterior(self,gw_rows):
        rows=[*self.base,*gw_rows]
        report=analyze_operational_evidence(rows,now=NOW)
        self.assertEqual([r["service"] for r in report.root_causes],["db"])
        result=compute_causal_posterior(rows,report,now=NOW)
        self.assertEqual(result,compute_causal_posterior(list(reversed(rows)),report,now=NOW))
        return result

    def assert_current(self,rows,services):
        result=self.posterior(rows)
        self.assertEqual(result["degraded_observed_count"],len(services))
        self.assertEqual(result["counterfactual_checks"][0]["uniquely_explained_services"],sorted(services))

    def test_superseded_failure_not_current_degraded(self):
        self.assert_current([health("gw",5,False,"probe","old"),health("gw",1,True,"probe","new")],["db"])

    def test_contradictory_heads_neither_healthy_nor_degraded(self):
        self.assert_current([health("gw",1,False,"probe","bad"),health("gw",1,True,"probe","good")],["db"])
        self.assert_current([health("gw",1,False,"probe-a","a"),health("gw",1,True,"probe-b","b")],["db"])

    def test_later_unavailable_is_barrier_only_on_same_stream(self):
        self.assert_current([health("gw",5,False,"probe","old"),
                             health("gw",1,False,"probe","missing","UNAVAILABLE")],["db"])
        self.assert_current([health("gw",5,False,"probe","old"),
                             health("gw",1,False,"other","missing","UNAVAILABLE")],["db","gw"])
        self.assert_current([health("gw",5,False,"probe","old"),
                             health("gw",1,False,"probe","missing","MISSING")],["db"])

    def test_current_degradation_and_same_source_id_distinct_services(self):
        self.assert_current([health("gw",5,True,"probe","old"),health("gw",1,False,"probe","new")],["db","gw"])
        self.assert_current([health("gw",1,False,"probe","gw-only")],["db","gw"])

    def test_conflicting_receipt_identity_excluded(self):
        rows=[*self.base,health("gw",1,False,"probe","collision"),
              health("gw",1,True,"probe","collision")]
        report=analyze_operational_evidence(rows,now=NOW)
        self.assertEqual(report.decision,"ABSTAIN")
        self.assertFalse(report.root_causes)
        result=compute_causal_posterior(rows,report,now=NOW)
        self.assertEqual(result["degraded_observed_count"],1)
        self.assertFalse(result["counterfactual_checks"])

if __name__=="__main__":
    unittest.main()
