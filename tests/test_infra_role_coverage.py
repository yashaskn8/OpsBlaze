"""Exercise real infrastructure/security evidence contracts, not metric tuning."""
from datetime import UTC, datetime, timedelta

import pytest

from backend.data_access_evidence import DataAccessObservation, data_access_ref
from backend.security_infra_data import (
    RepoLensEvidenceBundle,
    RepoLensFinding,
    analyze_cloud_security,
    analyze_data_protection,
    analyze_endpoint_domain,
    analyze_exposure_posture,
    analyze_network_domain,
    assess_threat_intelligence,
    triage_alerts_independently,
    validate_telemetry_integrity,
)
from backend.security_ingest import SecurityEventV2
from backend.security_rca import graph_pin
from backend.supply_chain_intel import (
    MAX_ADVISORY_PAIRS,
    CloudConfigObservation,
    SoftwareComponent,
    TrustedAdvisoryRecord,
    compute_advisory_digest,
    exposure_source_ref,
)

NOW = datetime(2026, 3, 4, 12, tzinfo=UTC)
TENANT = "role-custody"
INV = "inv-role-security"


def event(i, *, kind, action, outcome="unknown", source="sensor", asset="api", when=NOW, **fields):
    return SecurityEventV2(
        version=2, tenant=TENANT, source=source, event_id=f"event-{i}",
        asset=asset, kind=kind, observed=when, action=action, outcome=outcome,
        **fields,
    )


def component(i=0, *, version="1", tenant=TENANT, package="demo"):
    return SoftwareComponent(
        tenant=tenant, asset=f"svc-{i}", ecosystem="pypi", package=package,
        version=version, artifact_sha256=f"{i + 1:064x}", deployed_at=NOW,
    )


def advisory(i=0, *, when=NOW, package="demo"):
    return TrustedAdvisoryRecord(
        advisory_id=f"OSV-DEMO-{i}", source_feed="osv", ecosystem="pypi",
        package=package, affected_versions=("1",), severity_score=7.5,
        published_at=when, source_digest=f"{i + 1:064x}",
    )


def raw_advisory(when):
    raw = {
        "advisory_id": "OSV-R-100", "source_feed": "osv", "ecosystem": "pypi",
        "package": "demo", "affected_versions": ["1"], "severity_score": 8.,
        "published_at": when.isoformat(),
    }
    raw["source_digest"] = compute_advisory_digest(raw)
    return raw


def threat(**kwargs):
    data, out = assess_threat_intelligence(tenant=TENANT, investigation_id=INV, until=NOW, **kwargs)
    assert not data["effect_authorized"] and not out.effect_authorized
    return data, out


def test_raw_future_and_self_digest_not_independent_publisher_identity():
    data, out = threat(components=[component()],
                       raw_untrusted_advisories=[raw_advisory(NOW+timedelta(seconds=1)),raw_advisory(NOW)])
    assert len(data["rejected_advisories"]) == 1
    assert data["rejected_advisories"][0]["reason"] == "advisory_not_available_as_of_cutoff"
    assert not data["advisory_applicability_complete"] and not out.hypotheses
    match, = data["matched_threats"]
    assert match["advisory_support"] == "raw_schema_and_self_digest_only"
    assert match["citations"][0].startswith("unverified:")


def test_stale_advisory_preserves_applicability_but_exposes_age():
    old = advisory(when=NOW-timedelta(days=91))
    data, out = threat(components=[component()], advisories=[old])
    assert data["stale_advisories"] == [old.advisory_id]
    match, = data["matched_threats"]
    assert match["freshness"] == "stale"
    assert f"stale_advisories:{old.advisory_id}" in out.confidence_limitations
    _, fresh = threat(components=[component()], advisories=[advisory()])
    assert out.confidence < fresh.confidence


def test_digest_mismatch_is_independent_inventory_finding_not_vulnerability_match():
    c, ok, unpinned = component(), component(1,package="ok"), component(2,package="unknown")
    data, out = threat(components=[c,ok,unpinned], expected_digests={
        ("pypi","demo","1"):"a"*64, ("pypi","ok","1"):ok.artifact_sha256,
    })
    mismatch, = data["artifact_digest_mismatches"]
    assert mismatch["asset"] == c.asset and exposure_source_ref(c) in mismatch["citations"]
    assert not data["matched_threats"] and out.execution_status == "completed"
    assert not out.hypotheses


def test_large_realistic_inventory_join_abstains_but_retains_independent_pin():
    count = 1
    while count*count <= MAX_ADVISORY_PAIRS:
        count += 1
    comps = [component(i) for i in range(count)]
    advisories = [advisory(i) for i in range(count)]
    data, out = threat(components=comps, advisories=advisories)
    assert data["advisory_join"]["candidate_pairs"] == count*count
    assert data["advisory_join"]["status"] == "abstained_budget"
    assert not data["matched_threats"] and not out.hypotheses
    assert out.execution_status == "abstained"
    data, out = threat(components=comps, advisories=advisories,
                       expected_digests={("pypi","demo","1"):"a"*64})
    assert data["advisory_join"]["status"] == "abstained_budget"
    assert len(data["artifact_digest_mismatches"]) == count
    assert out.execution_status == "completed" and not out.hypotheses


def test_mixed_resolved_and_unresolved_applicability_is_not_complete_inventory_assessment():
    good, unknown = component(), component(1,version="latest")
    data, out = threat(components=[good,unknown],advisories=[advisory()])
    assert {r["asset"] for r in data["matched_threats"]} == {good.asset}
    assert {r["asset"] for r in data["unresolved_applicability"]} == {unknown.asset}
    assert not data["advisory_applicability_complete"]
    assert out.execution_status == "completed" and len(out.hypotheses) == 1


def test_cross_tenant_component_and_repolens_bundle_rejected():
    with pytest.raises(PermissionError):
        threat(components=[component(tenant="foreign")])
    bundle = RepoLensEvidenceBundle(
        tenant="foreign", repo_id="foreign-code", commit_sha="a"*40, generated_at=NOW,
        bundle_sha256="b"*64, findings=(RepoLensFinding(
            finding_id="finding-1", asset="remote-asset", category="unsafe_config",
            severity="high", evidence_ref="source-verified",
        ),),
    )
    data, out = analyze_exposure_posture(tenant=TENANT,investigation_id=INV,repolens_bundle=bundle)
    assert data["repolens_integration"]["status"] == "rejected:cross_tenant_repolens_bundle"
    assert not data["findings"] and not out.input_evidence_refs and not out.effect_authorized


def test_telemetry_time_integrity_and_revocation_keep_only_admissible_references():
    future = event(1,kind="metric",action="degradation",outcome="failure",when=NOW+timedelta(seconds=31))
    good = event(2,kind="metric",action="recovery",outcome="success",when=NOW)
    revoked = event(3,kind="metric",action="degradation",source="revoked")
    unknown = event(4,kind="metric",action="degradation",source="unknown")
    data, out = validate_telemetry_integrity(
        tenant=TENANT, investigation_id=INV, events=[future,good,revoked,unknown],until=NOW,
        freshness_report={"checked":True}, quarantined_notes=[{"quarantined":True}],
        enrolled_sources={"sensor","revoked"}, revoked_sources={"revoked"},
    )
    assert data["clock_skew_events"] == ["sensor:event-1"]
    assert data["out_of_order_sources"] == ["sensor"]
    assert data["revoked_source_events"] == ["revoked:event-3"]
    assert data["unenrolled_source_events"] == ["unknown:event-4"]
    assert data["corrupted_event_count"] == 3 and data["quarantined_untrusted_inputs"] == 1
    assert out.input_evidence_refs == ("event:sensor:event-2",)
    assert not out.effect_authorized and not data["effect_authorized"]


def net(rows,**kwargs):
    data, out = analyze_network_domain(tenant=TENANT,investigation_id=INV,events=rows,until=NOW,**kwargs)
    assert not data["effect_authorized"] and not out.effect_authorized
    return {sig for row in data["signals"] for sig in row["signals"]},out


def test_dns_measured_volume_observations_and_actual_missing_monitors():
    rows = [event(i,kind="dns",action="nxdomain",outcome="failure",peer=f"dns-{i}",
                  bytes_sent=1_000_000,connections=500) for i in range(10)]
    sigs, out = net(rows,missing_sources=["dns-east","netflow-west","edr-south"])
    assert sigs == {"abnormal_traffic_volume","dns_amplification_signal"}
    assert out.missing_information == ("network_telemetry_gap:dns-east,netflow-west",)
    assert "missing_or_stale_network_sources" in out.confidence_limitations


def test_network_history_does_not_answer_current_window_and_cutoff_requires_timezone():
    old = event(1,kind="network",action="flow",peer="db",bytes_sent=1000,
                when=NOW-timedelta(minutes=30))
    assert net([old])[1].execution_status == "abstained"
    with pytest.raises(ValueError,match="aware"):
        analyze_network_domain(tenant=TENANT,investigation_id=INV,events=[old],until=NOW.replace(tzinfo=None))


def test_network_known_topology_and_pinned_indicators_preserve_separate_support():
    peers = [( "api",f"approved-{i}") for i in range(10)]
    graph = {"edges":peers,"expected_pin":graph_pin(TENANT,peers)}
    rows = [event(i,kind="firewall",action="deny",outcome="failure",peer=f"approved-{i%10}") for i in range(20)]
    assert net(rows,graph=graph)[0] == {"ddos_indication","short_swarm_ddos_pattern"}
    known = event(30,kind="network",action="flow",peer="approved-0",bytes_sent=1,loss_ratio=0.)
    assert not net([known],graph=graph)[0]
    unknown = event(31,kind="network",action="flow",peer="unapproved",bytes_sent=1,loss_ratio=0.)
    assert net([unknown],graph=graph)[0] == {"unexpected_service_communication"}
    with pytest.raises(PermissionError):
        net([known.model_copy(update={"tenant":"foreign"})])
    ended = event(32,kind="network",action="ddos_signal",outcome="success",peer="approved-0",bytes_dropped=50)
    _, out = net([ended],graph=graph)
    assert out.execution_status == "abstained" and not out.hypotheses
    assert out.observations[0]["observation"] == "mitigation_indication_not_active"


def test_endpoint_known_low_severity_does_not_become_suspicious_and_missing_source_exposed():
    row = event(1,kind="endpoint",action="alert",outcome="success",severity=2)
    data, out = analyze_endpoint_domain(tenant=TENANT,investigation_id=INV,events=[row],missing_sources=["edr-collector"])
    assert not data["signals"] and not out.hypotheses
    assert out.missing_information == ("endpoint_monitoring_gap:edr-collector",)
    with pytest.raises(PermissionError):
        analyze_endpoint_domain(tenant=TENANT,investigation_id=INV,events=[row.model_copy(update={"tenant":"foreign"})])


def cloud_config(**changes):
    fields = {"tenant": TENANT, "asset": "api", "provider": "aws", "resource_type": "object-store", "observed_at": NOW}
    fields.update(changes)
    return CloudConfigObservation(**fields)


def cloud(rows,cfgs,**kwargs):
    data,out = analyze_cloud_security(tenant=TENANT,investigation_id=INV,events=rows,cloud_configs=cfgs,**kwargs)
    assert not out.effect_authorized and not data["effect_authorized"]
    return data,out


def test_cloud_specific_control_plane_indicators_and_unchanged_baseline():
    rows = [event(1,kind="kubernetes",action="pod_exec",outcome="failure"),
            event(2,kind="kubernetes",action="rbac_change",outcome="success"),
            event(3,kind="cloud",action="config_change",outcome="success"),
            event(4,kind="cloud",action="audit",outcome="success")]
    safe = cloud_config(asset="safe")
    unsafe = cloud_config(public_exposure=True,encryption_enabled=False,
                          audit_logging_enabled=False,wildcard_iam_policy=True)
    base = {"api":{"public_exposure":False,"encryption_enabled":True,"audit_logging_enabled":True,
                   "wildcard_iam_policy":False},"safe":{"public_exposure":False}}
    data,out = cloud(rows,[safe,unsafe],cloud_baseline=base)
    assert len(data["findings"]) == 4
    by_cite = {f["citations"][0]:set(f["signals"]) for f in data["findings"]}
    assert by_cite["event:sensor:event-1"] == {"kubernetes_pod_exec_anomaly"}
    assert by_cite["event:sensor:event-2"] == {"iam_or_rbac_change"}
    assert by_cite["event:sensor:event-3"] == {"infrastructure_config_change"}
    assert by_cite["cloudcfg:aws:api:object-store"] == {"wildcard_iam_policy","public_unencrypted_resource",
                                                      "cloud_audit_logging_disabled","configuration_drift"}
    assert data["configuration_drift"][0]["drifted_fields"] == list(base["api"])
    assert len(out.hypotheses) == 1
    assert "event:sensor:event-4" in out.input_evidence_refs
    with pytest.raises(PermissionError):
        cloud([rows[0].model_copy(update={"tenant":"foreign"})],[])
    with pytest.raises(PermissionError):
        cloud([], [safe.model_copy(update={"tenant":"foreign"})])


def test_data_access_public_internal_record_not_unauthorized_sensitive_traffic():
    row = DataAccessObservation(event_id="public-read",tenant=TENANT,asset="api",dataset_id="public",
                                data_classification="public",principal_hash="principal-digest",role_scope="analyst",
                                action="read",rows_accessed=1,bytes_transferred=20,
                                destination_zone="internal_unapproved",authorized_policy_match=False,observed_at=NOW)
    data,out = analyze_data_protection(tenant=TENANT, investigation_id=INV, events=[],data_observations=[row])
    assert not data["findings"] and not out.hypotheses and not out.counterevidence
    assert out.input_evidence_refs == (data_access_ref(row),) and not out.effect_authorized
    cross = event(1,kind="network",action="flow",peer="peer",bytes_sent=10).model_copy(update={"tenant":"foreign"})
    with pytest.raises(PermissionError):
        analyze_data_protection(tenant=TENANT,investigation_id=INV,events=[cross])


def test_triage_legacy_tuples_bind_exact_operational_and_security_category_citations():
    metric = event(1,kind="metric",action="saturation",outcome="failure")
    edr = event(2,kind="endpoint",action="file_integrity",outcome="failure",severity=9)
    data,out = triage_alerts_independently(
        tenant=TENANT,investigation_id=INV,events=[metric,edr,metric],
        domain_findings={"endpoint":[{"asset":"api","category":"suspicious_observation",
           "signals":["file_integrity"],"citations":[["sensor","event-2"],["missing"],None]}]},
    )
    queue, = data["prioritized_queue"]
    assert queue["citations_by_category"] == {"operational_failure":["event:sensor:event-1"],
                                               "suspicious_observation":["event:sensor:event-2"]}
    assert queue["conflict_preserved"] and queue["escalation_recommended"]
    assert out.input_evidence_refs == ("event:sensor:event-1","event:sensor:event-2")
    assert data["deduplicated_signature_count"] == 2 and data["raw_event_count"] == 3
    assert not data["effect_authorized"] and not out.effect_authorized


def test_unrelated_monitor_gap_does_not_pollute_network_availability_and_missing_current_is_unknown():
    row = event(91,kind="network",action="flow",peer="db",bytes_sent=1,loss_ratio=0.)
    _,out = net([row],missing_sources=["edr-only"])
    assert not out.missing_information
    assert out.execution_status == "completed"
    data,empty = analyze_data_protection(tenant=TENANT,investigation_id=INV,events=[])
    assert empty.execution_status == "abstained" and not data["findings"]
    assert "data_access_audit_absent" in empty.missing_information
    assert not empty.effect_authorized
