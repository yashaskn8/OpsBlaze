"""Advisory identity and cardinality fail-closed controls."""
import pytest
from test_runtime_advisory_applicability import NOW, advisory, component

from backend.security_infra_data import (
    analyze_exposure_posture,
    assess_threat_intelligence,
)
from backend.supply_chain_intel import (
    MAX_ADVISORY_PAIRS,
    PreparedDigestManifest,
    advisory_applicability,
)


@pytest.mark.parametrize("name", ["not a distribution", "-bad", "bad-", ".bad", "bad/package"])
def test_malformed_pypi_distribution_is_never_applicability_evidence(name):
    with pytest.raises(ValueError, match="invalid PyPI distribution"):
        component(package=name)
    with pytest.raises(ValueError, match="invalid PyPI distribution"):
        advisory(package=name)
    c = component().model_copy(update={"package": name})
    a = advisory().model_copy(update={"package": name})
    assert advisory_applicability(c, a) == "unknown"
    assert PreparedDigestManifest({("pypi", name, "1.2.0"): "a"*64}).pin(c) is None


def test_invalid_explicit_versions_cannot_match_the_exact_string_fast_path():
    with pytest.raises(ValueError, match="invalid explicit PyPI affected version"):
        advisory(versions=("not a version",), ranges=())
    c = component("not a version")
    forged = advisory().model_copy(update={"affected_versions":("not a version",)})
    assert advisory_applicability(c, forged) == "unknown"
    assert PreparedDigestManifest({("pypi","Demo_Name","not a version"):"a"*64}).pin(c) is None
    # Legal explicit local version remains a match; only unverified ranges abstain.
    assert advisory_applicability(component("1+vendor"), advisory(versions=("1+vendor",), ranges=())) == "affected"


def test_many_packages_do_not_create_unbounded_cartesian_findings_or_false_safety():
    n = 65
    assert n * n > MAX_ADVISORY_PAIRS
    components = [component().model_copy(update={"asset": f"asset-{i}"}) for i in range(n)]
    advisories = [advisory().model_copy(update={"advisory_id": f"GHSA-xxxx-yyyy-{i:04d}"}) for i in range(n)]
    common = {"tenant": "scope", "investigation_id": "inv-cardinality", "components": components, "advisories": advisories}
    threat, t = assess_threat_intelligence(until=NOW, **common)
    exposure, e = analyze_exposure_posture(**common)
    for report, out in ((threat,t), (exposure,e)):
        assert report["advisory_join"] == {"candidate_pairs": n*n, "limit": MAX_ADVISORY_PAIRS, "status": "abstained_budget"}
        assert not report["advisory_applicability_complete"]
        assert out.execution_status == "abstained" and out.confidence == 0.0
        assert out.effect_authorized is False
    assert not threat["matched_threats"] and not exposure["findings"]


def test_unzoned_typed_advisory_may_be_counted_but_never_supports_direct_applicability():
    c = component()
    malformed = advisory(when=NOW.replace(tzinfo=None))
    assert advisory_applicability(c, malformed) == "unknown"
    common = {"tenant": "scope", "investigation_id": "inv-uncertain-time", "components": [c], "advisories": [malformed]}
    threat, t = assess_threat_intelligence(until=NOW, **common)
    exposure, e = analyze_exposure_posture(**common)
    assert not threat["matched_threats"] and not exposure["findings"]
    assert exposure["unresolved_applicability"]
    assert t.execution_status == e.execution_status == "abstained"
