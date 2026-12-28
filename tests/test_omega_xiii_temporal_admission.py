"""No future evidence can be read by a domain agent or become an authoritative citation."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from backend.agent_evidence_admission import AsOfEvidence
from backend.agentic_defense import AgenticDefenseControlPlane, ExecutionBudget
from backend.evaluation.banking_reference_env import (
    build_banking_qualification_fixtures,
)
from backend.security_app_finance import compute_transaction_integrity_digest
from backend.security_infra_data import RepoLensEvidenceBundle, RepoLensFinding
from backend.supply_chain_intel import SoftwareComponent, TrustedAdvisoryRecord

NOW = datetime(2026, 4, 15, 12, tzinfo=UTC)
TENANT = "time-check"


def _observations(at):
    fixtures = build_banking_qualification_fixtures(tenant=TENANT, until=NOW)
    names = (
        "api_observations",
        "financial_transactions",
        "cloud_configs",
        "data_observations",
    )
    inputs = {
        name: [
            next(r for f in fixtures for r in getattr(f, name)).model_copy(
                update={"observed_at": at}
            )
        ]
        for name in names
    }
    # Changing the timestamp changes the signed transaction representation.
    # For an aware test timestamp, preserve an otherwise valid transaction so
    # this fixture isolates cutoff admission, rather than testing a bad digest.
    if at.utcoffset() is not None:
        row = inputs["financial_transactions"][0]
        inputs["financial_transactions"] = [row.model_copy(update={
            "integrity_sha256": compute_transaction_integrity_digest(row.model_dump(mode="json"))
        })]
    inputs["components"] = [
        SoftwareComponent(
            tenant=TENANT,
            asset="srv",
            ecosystem="pypi",
            package="demo",
            version="1",
            artifact_sha256="a" * 64,
            deployed_at=at,
        )
    ]
    adv = TrustedAdvisoryRecord(
        advisory_id="OSV-DEMO",
        source_feed="osv",
        ecosystem="pypi",
        package="demo",
        affected_versions=("1",),
        severity_score=0,
        published_at=at,
        source_digest="a" * 64,
    )
    inputs["advisories"] = [adv]
    inputs["raw_untrusted_advisories"] = [adv.model_dump(mode="json")]
    inputs["repolens_bundle"] = RepoLensEvidenceBundle(
        tenant=TENANT,
        repo_id="repo",
        commit_sha="1" * 40,
        generated_at=at,
        findings=(
            RepoLensFinding(
                finding_id="xyz",
                asset="srv",
                category="unsafe_config",
                severity="low",
                evidence_ref="evidence-one",
            ),
        ),
        bundle_sha256="a" * 64,
    )
    return inputs


def _run(**inputs):
    return AgenticDefenseControlPlane().investigate_omega_x(
        tenant=TENANT,
        investigation_id="asof-x",
        events=[],
        until=NOW,
        budget=ExecutionBudget(max_steps=64, max_concurrency=1, deadline_seconds=120),
        **inputs,
    )


@pytest.mark.parametrize(
    ("at", "counter"),
    [
        (NOW + timedelta(microseconds=1), "future"),
        (NOW.replace(tzinfo=None), "invalid_time"),
    ],
)
def test_future_and_unzoned_auxiliary_data_match_empty_investigation(at, counter):
    rows = _observations(at)
    got = _run(**rows)
    base = _run()
    expected = {
        "received": 1,
        "admitted": 0,
        "future": 0,
        "invalid_time": 0,
        counter: 1,
    }
    assert got["telemetry_integrity"]["auxiliary_time_admission"] == {
        name: expected for name in rows
    }
    assert got["financial_transaction_intelligence"]["transactions_evaluated"] == 0
    for role in (
        "financial_transaction_intelligence",
        "application_api_security",
        "cloud_security",
        "data_protection",
        "independent_verification",
        "threat_intelligence",
        "exposure_management",
    ):
        # Handoff identifiers are freshly generated per investigation. Compare
        # only the verdict and citation counts, not these unique identifiers.
        if role == "independent_verification":
            assert (
                got["independent_verification"]["verdict"]
                == base["independent_verification"]["verdict"]
            )
            assert got["agent_outputs"][role]["input_evidence_refs"] == ()
            continue
        for key in ("input_evidence_refs", "observations"):
            assert (
                got["agent_outputs"][role][key] == base["agent_outputs"][role][key]
            ), role
    assert got["recommendations"] == base["recommendations"]
    assert got["effect_authorized"] is False


def test_temporal_receipts_include_cutoff_instant_across_offsets():
    as_of = AsOfEvidence(NOW)
    same_instant = NOW.astimezone(timezone(timedelta(hours=5, minutes=30)))
    vals = [
        NOW - timedelta(microseconds=1),
        same_instant,
        same_instant.isoformat(),
        None,
        str(NOW) + "z" * 65,
        "2026-04-15T12:00:00",
    ]
    assert as_of.admit("rows", vals, lambda x: x) == vals[:3]
    assert as_of.counts["rows"] == {
        "received": 6,
        "admitted": 3,
        "future": 0,
        "invalid_time": 3,
    }
    with pytest.raises(ValueError, match="timezone-aware"):
        AsOfEvidence(NOW.replace(tzinfo=None))


def test_exact_cutoff_is_admitted_and_present_in_domain_and_authority():
    got = _run(**_observations(NOW.astimezone(timezone(timedelta(hours=-4)))))
    assert all(
        c["admitted"] == 1 and c["received"] == 1
        for c in got["telemetry_integrity"]["auxiliary_time_admission"].values()
    )
    assert got["financial_transaction_intelligence"]["transactions_evaluated"] == 1
    refs = got["agent_outputs"]["independent_verification"]["input_evidence_refs"]
    assert all(
        any(r.startswith(p) for r in refs)
        for p in ("txn:", "api:", "cloudcfg:", "data:", "advisory:", "sbom:")
    )


def test_optional_bundle_must_pass_both_time_and_existing_integrity_gate():
    from backend.security_infra_data import compute_repolens_bundle_digest

    invalid = _observations(NOW)["repolens_bundle"]
    valid = invalid.model_copy(
        update={
            "bundle_sha256": compute_repolens_bundle_digest(
                invalid.model_dump(mode="json")
            )
        }
    )
    for bundle, accepted in ((valid, True), (invalid, False)):
        got = _run(repolens_bundle=bundle)
        refs = got["agent_outputs"]["independent_verification"]["input_evidence_refs"]
        assert ("repolens:repo:evidence-one" in refs) is accepted


def test_http_investigation_models_reject_unzoned_cutoffs_before_local_conversion():
    from pydantic import ValidationError

    from backend.routers.security import (
        DurableInvestigationRequest,
        OmegaXInvestigateRequest,
        SecurityAnalyzeRequest,
        SecurityInvestigateRequest,
    )

    for model in (
        OmegaXInvestigateRequest,
        SecurityAnalyzeRequest,
        SecurityInvestigateRequest,
        DurableInvestigationRequest,
    ):
        values = {"events": [{}], "as_of": "2026-04-15T12:00:00"}
        if model is DurableInvestigationRequest:
            values["idempotency_key"] = "ordinary-request"
        with pytest.raises(ValidationError) as err:
            model.model_validate(values)
        assert any(
            e["loc"] == ("as_of",) and e["type"] == "timezone_aware"
            for e in err.value.errors()
        )
        model.model_validate({**values, "as_of": "2026-04-15T17:30:00+05:30"})
