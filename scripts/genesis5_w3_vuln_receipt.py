"""Controlled OSV spec semantics and full-denominator evaluator witness."""
import json

from backend.vulnerability_intelligence import (
    DependencyQuery, OsvAffectedRange, evaluate_advisory_applicability,
    osv_json_to_advisory_spec, score_vulnerability_evaluation,
)


def query(version, ecosystem="PyPI"):
    return DependencyQuery(query_id="q1", repository_id="repo", ecosystem=ecosystem,
                           package="demo", installed_version=version)


def doc(ranges=(), versions=(), ecosystem="PyPI"):
    return osv_json_to_advisory_spec({
        "id":"DEMO-1001","affected":[{"package":{"ecosystem":ecosystem,"name":"demo"},
                                     "ranges":list(ranges),"versions":list(versions)}],
    })


def timeline(events, kind="ECOSYSTEM"):
    return {"type":kind,"events":list(events)}


def panel():
    limited = doc([timeline([{"introduced":"0"},{"limit":"2.0"}])])
    limit_or = doc([timeline([{"introduced":"0"},{"limit":"1.5"},{"limit":"2.0"}])])
    branches = doc([timeline([{"introduced":"2.0"},{"fixed":"2.2"},{"introduced":"1.0"},{"fixed":"1.2"}])])
    point = doc([timeline([{"last_affected":"1.5"},{"introduced":"1.5"}])])
    malformed = doc([timeline([{"introduced":"0"},{"fixed":"1.0","limit":"1.2"}])])
    partial = doc([timeline([{"introduced":"0"},{"fixed":"1.0"}]),
                   timeline([{"introduced":"0"},{"fixed":"deadbeef"}], kind="GIT")])
    ordinary = doc([timeline([{"introduced":"0"},{"fixed":"1.5"}])])
    prerelease = doc([timeline([{"introduced":"0"},{"fixed":"1.0rc1"}])])
    semver = doc([timeline([{"introduced":"0"},{"fixed":"1.0.0"}],kind="SEMVER")],ecosystem="npm")
    explicit = doc(versions=[f"1.{i}" for i in range(600)])
    maven = doc([timeline([{"introduced":"0"},{"fixed":"2.0"}])],["1.0-final"],ecosystem="Maven")
    same_id = ordinary[0].model_copy(update={"ranges":(OsvAffectedRange(introduced="0",fixed="1.0"),),
       "provenance_sha256":"a"*64})
    scenarios = {
        "limit_inside": (query("1.9"),limited,"AFFECTED"),
        "limit_equal": (query("2.0"),limited,"CORRECTED_OR_UNAFFECTED"),
        "limit_beyond": (query("3.0"),limited,"CORRECTED_OR_UNAFFECTED"),
        "multiple_limits_or": (query("1.8"),limit_or,"AFFECTED"),
        "unordered_timeline_gap": (query("1.5"),branches,"CORRECTED_OR_UNAFFECTED"),
        "unordered_timeline_first": (query("1.1"),branches,"AFFECTED"),
        "unordered_timeline_second": (query("2.1"),branches,"AFFECTED"),
        "single_inclusive_affected": (query("1.5"),point,"AFFECTED"),
        "single_inclusive_after": (query("1.6"),point,"CORRECTED_OR_UNAFFECTED"),
        "malformed_multi_operation": (query("1.3"),malformed,"UNKNOWN_APPLICABILITY"),
        "partial_unsupported_range_unknown": (query("1.3"),partial,"UNKNOWN_APPLICABILITY"),
        "partial_known_positive": (query("0.9"),partial,"AFFECTED"),
        "explicit_beyond_old_cap": (query("1.513"),explicit,"AFFECTED"),
        "explicit_normalized_equivalent": (query("1.4.0"),doc(versions=["1.4"]),"AFFECTED"),
        "ordinary_fixed": (query("1.5"),ordinary,"CORRECTED_OR_UNAFFECTED"),
        "ordinary_affected": (query("1.4"),ordinary,"AFFECTED"),
        "unknown_local_code": (query("1.4+downstream"),ordinary,"UNKNOWN_APPLICABILITY"),
        "complex_valid_pep440": (query("1.0rc1.dev2"),prerelease,"AFFECTED"),
        "arbitrary_semver_prerelease": (query("1.0.0-preview.3","npm"),semver,"AFFECTED"),
        "semver_fixed_build": (query("1.0.0+build.3","npm"),semver,"CORRECTED_OR_UNAFFECTED"),
        "semver_invalid_leading_zero": (query("1.00.0","npm"),semver,"UNKNOWN_APPLICABILITY"),
        "maven_unimplemented_range": (query("1.5","Maven"),maven,"UNKNOWN_APPLICABILITY"),
        "maven_explicit_retained": (query("1.0-final","Maven"),maven,"AFFECTED"),
        "same_id_conflicting_provenance": (query("1.4"),[*ordinary,same_id],"UNKNOWN_APPLICABILITY"),
    }
    return {name:(q,specs,expected) for name,(q,specs,expected) in scenarios.items()}


def study():
    rows={}
    for key,(q,specs,expected) in panel().items():
        out=evaluate_advisory_applicability(q,specs)
        rows[key]={"observed":out["verdict"],"expected":expected,"matched":len(out["matched_advisories"]),
                   "fixed_versions":[r["fixed_versions"] for r in out["matched_advisories"]],
                   "compromise_claimed":out["compromise_claimed"]}
    ordinary=doc([timeline([{"introduced":"0"},{"fixed":"1.5"}])])
    cases=[{"query":query(v).model_dump(),"expected_verdict":expected} for v,expected in (
        ("1.4","AFFECTED"),(None,"AFFECTED"),("1.5","CORRECTED_OR_UNAFFECTED"),
        (None,"CORRECTED_OR_UNAFFECTED"))]
    score=score_vulnerability_evaluation(cases,ordinary)
    return {"controlled_semantics":rows,
            "matched_controls":sum(r["observed"]==r["expected"] for r in rows.values()),
            "total_controls":len(rows),
            "full_denominator_witness":score["binary_affected_metrics"],
            "abstention_witness":score["unknown_and_abstention"],
            "all_compromise_claims_false":not any(r["compromise_claimed"] for r in rows.values()),
            "effect_authorized":score["effect_authorized"]}


if __name__ == "__main__":
    print(json.dumps(study(), sort_keys=True, indent=2, allow_nan=False))
