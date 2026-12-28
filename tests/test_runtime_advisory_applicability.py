"""Contract controls, NOT evidence of real-world detection accuracy."""
from datetime import UTC, datetime, timedelta
from random import Random

import pytest

from backend.agentic_defense import AgenticDefenseControlPlane, ExecutionBudget
from backend.package_applicability import pypi_interval_match
from backend.security_infra_data import (
    analyze_exposure_posture,
    assess_threat_intelligence,
)
from backend.supply_chain_intel import (
    PreparedDigestManifest,
    SoftwareComponent,
    TrustedAdvisoryRecord,
    advisory_applicability,
    detect_rapid_supply_chain_churn,
    exposure_claim_supported,
    exposure_source_ref,
)
from backend.vulnerability_intelligence import OsvAffectedRange

NOW = datetime(2026, 12, 26, tzinfo=UTC)


def component(version="1.2.0", package="Demo_Name", ecosystem="pypi", minute=0, digest=0):
    return SoftwareComponent(tenant="scope", asset="asset", ecosystem=ecosystem, package=package,
                             version=version, deployed_at=NOW + timedelta(minutes=minute),
                             artifact_sha256=f"{digest:064x}")


def advisory(*, package="demo.name", ecosystem="pypi", versions=(), ranges=None, when=NOW):
    if ranges is None:
        ranges = (OsvAffectedRange(introduced="1", fixed="2"),) if ecosystem == "pypi" else ()
    return TrustedAdvisoryRecord(advisory_id="GHSA-xxxx-yyyy-zzzz", source_feed="osv",
                                 ecosystem=ecosystem, package=package, affected_versions=tuple(versions),
                                 pypi_ranges=tuple(ranges), fixed_version="2", severity_score=8.0,
                                 published_at=when, source_digest="a" * 64)


@pytest.mark.parametrize("version,expected", [
    ("0.9", "not_affected"), ("1.0", "affected"), ("1.2.0", "affected"),
    ("2.0.dev1", "affected"), ("2.0rc1", "affected"), ("2.0", "not_affected"),
    ("2.0.post1", "not_affected"), ("1.2+patched", "unknown"), ("latest", "unknown"),
])
def test_role_range_and_exposure_independent_verifier_share_exact_applicability(version, expected):
    c, a = component(version), advisory()
    assert advisory_applicability(c, a) == expected
    common = {"tenant": "scope", "investigation_id": "inv-range", "components": [c], "advisories": [a]}
    threat, to = assess_threat_intelligence(until=NOW, **common)
    exposure, eo = analyze_exposure_posture(**common)
    assert bool(threat["matched_threats"]) == bool(exposure["findings"]) == (expected == "affected")
    if expected == "unknown":
        assert threat["unresolved_applicability"] and exposure["unresolved_applicability"]
        assert to.execution_status == eo.execution_status == "abstained"
    if expected == "affected":
        obs, = exposure["findings"]
        sources = {exposure_source_ref(c): c, exposure_source_ref(a): a}
        assert exposure_claim_supported(obs, tuple(obs["citations"]), sources, "scope")
        other = component("2")
        refs = [exposure_source_ref(other), exposure_source_ref(a)]
        forged = {**obs, "current_version": other.version, "citations": refs}
        assert not exposure_claim_supported(forged, tuple(refs),
                                            {exposure_source_ref(other): other, exposure_source_ref(a): a}, "scope")
    assert not to.effect_authorized and not eo.effect_authorized


def test_distinct_package_names_and_explicit_python_versions():
    assert advisory_applicability(component("1.0.0"), advisory(versions=("1",), ranges=())) == "affected"
    assert advisory_applicability(component("1+vendor"), advisory(versions=("1",), ranges=())) == "unknown"
    c = component("1", "Github.com/Case/Name", ecosystem="golang")
    a = advisory(package="github.com/case/name", ecosystem="golang", versions=("1",))
    assert advisory_applicability(c, a) == "not_affected"
    pins = PreparedDigestManifest({("pypi", "demo-name", "1.2.0"): "a" * 64,
                                   ("pypi", "Demo_Name", "1.2.0"): "b" * 64})
    assert pins.pin(component()) is None


@pytest.mark.parametrize("ranges", [
    (OsvAffectedRange(introduced="2", fixed="1"),),
    (OsvAffectedRange(introduced="1", fixed="1"),),
    (OsvAffectedRange(introduced="1", fixed="2", last_affected="3"),),
    (OsvAffectedRange(introduced="x", fixed="2"),),
    (OsvAffectedRange(introduced="1", fixed="2+local"),),
])
def test_unrepresentable_advisory_boundaries_rejected(ranges):
    with pytest.raises(ValueError, match="invalid or unsupported"):
        advisory(ranges=ranges)
    assert pypi_interval_match("1.0.dev0", "0", None, "1.0") == "affected"


def test_future_advisories_and_components_do_not_leak_on_direct_role():
    future = NOW + timedelta(seconds=1)
    report, out = assess_threat_intelligence(tenant="scope", investigation_id="inv-asof",
                                           until=NOW, components=[component()],
                                           advisories=[advisory(when=future)])
    assert out.execution_status == "abstained" and not report["matched_threats"]
    report, out = assess_threat_intelligence(tenant="scope", investigation_id="inv-asof",
                                           until=NOW, components=[component(minute=1)], advisories=[advisory()])
    assert out.execution_status == "abstained" and not report["matched_threats"]


def test_repeated_deliveries_dont_inflate_matches_and_real_full_pipeline_accepts_bound_range():
    c, a = component(), advisory()
    result = AgenticDefenseControlPlane().investigate_omega_x(
        tenant="scope", investigation_id="inv-full-range", events=[], until=NOW,
        components=[c] * 3, advisories=[a] * 3, freshness_report={"checked": True},
        budget=ExecutionBudget(max_steps=64, max_concurrency=1, deadline_seconds=120))
    assert len(result["threat_intelligence"]["matched_threats"]) == 1
    assert len(result["exposure_management"]["findings"]) == 1
    assert len([r for r in result["recommendations"] if r["action_type"] == "patch_prioritization_review"]) == 1
    assert not result["independent_verification"]["investigation_rejected"]
    assert result["effect_authorized"] is False


def test_namespace_churn_separation_and_window_equivalence():
    events = [component(package="same", ecosystem=e, minute=i, digest=i)
              for i, e in enumerate(("pypi", "npm", "pypi", "npm"))]
    assert detect_rapid_supply_chain_churn(events) == []
    # Compare original earliest-complete-window semantics with exact linear sweep
    # over irregular, repeated artifact times. This is a contract test, not a corpus.
    rng = Random(417)
    for _ in range(40):
        records = [component(minute=rng.randrange(300), digest=rng.randrange(8)) for _ in range(25)]
        ordered = sorted(records, key=lambda c: c.deployed_at)
        expected = None
        for i, record in enumerate(ordered):
            count = len({c.artifact_sha256 for c in ordered[i:] if c.deployed_at - record.deployed_at <= timedelta(minutes=30)})
            if count >= 4:
                expected = count
                break
        alerts = detect_rapid_supply_chain_churn(records, window_minutes=30)
        assert (alerts[0]["distinct_revisions"] if alerts else None) == expected
        if alerts:
            assert len(alerts[0]["citations"]) == expected
            assert alerts == detect_rapid_supply_chain_churn(list(reversed(records)), window_minutes=30)
