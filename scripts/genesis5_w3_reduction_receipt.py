"""Local nullability and metric meaning witness; not external authorization testing."""
from datetime import datetime, UTC
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.routers import security
from backend.supply_chain_intel import correlate_exposures
from scripts.genesis5_w3_advisory_receipt import inputs

PATHS = ("/v1/security/investigate", "/v1/security/omega-x/investigate")


def compact(report):
    return {
        "total_findings": report.get("total_findings"),
        "verified_remediated_findings": report.get("verified_remediated_findings"),
        "unresolved_remediation_findings": report.get("unresolved_remediation_findings"),
        "remediation_verification_complete": report.get("remediation_verification_complete"),
        "exposure_reduction_ratio": report.get("exposure_reduction_ratio"),
        "verified_exposure_reduction_ratio": report.get("verified_exposure_reduction_ratio"),
        "qualification": report.get("exposure_reduction_qualification"),
    }


def direct():
    c,a,b=inputs()
    return {
        label: compact(correlate_exposures(tenant="scope",components=components,advisories=advisories,
                                          remediated_keys=remediated))
        for label,components,advisories,remediated in (
            ("no_inputs",[],[],set()),
            ("inventory_without_advisory",[c],[],set()),
            ("advisory_without_inventory",[],[a],set()),
            ("corrected",[c],[b],set()),
            ("affected",[c],[a],set()),
            ("current_affected_asserted_remediation",[c],[a],{(c.asset,a.advisory_id)}),
            ("corrected_with_asserted_remediation",[c],[b],{(c.asset,b.advisory_id)}),
        )
    }


def wire():
    app=FastAPI()
    security.register_security_routes(app)
    # In-process local authorization dependency fixtures only. This is a
    # response serialization test, not an authentication or production test.
    app.dependency_overrides[security.local_tenant]=lambda:"scope"
    app.dependency_overrides[security.local_operator]=lambda:"local-fixture"
    schema=app.openapi()
    result={}
    with TestClient(app) as client:
        observed=datetime(2026,12,26,tzinfo=UTC).isoformat()
        body={"events":[{"version":2,"tenant":"scope","source":"local-sensor","event_id":"event1",
                         "asset":"service","kind":"metric","action":"degradation","outcome":"success",
                         "observed":observed}],"as_of":observed}
        for path in PATHS:
            response=client.post(path,json=body)
            if response.status_code != 200:
                raise ValueError(f"Unexpected local route response {response.status_code}")
            r=response.json()
            if r["effect_authorized"] or r["promotion_eligible"]:
                raise ValueError("unexpected authority")
            result[path]={"schema":schema["paths"][path]["post"]["responses"]["200"]["content"]["application/json"]["schema"],
                          "wire_report":compact(r["exposure_management"]),
                          "status":response.status_code,"effect_authorized":r["effect_authorized"]}
    return result


if __name__=="__main__":
    print(json.dumps({"direct":direct(),"local_wire":wire()},sort_keys=True,indent=2,allow_nan=False))
