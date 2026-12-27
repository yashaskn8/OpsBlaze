"""Compare actual IDP analytics entry points on immutable, non-mutating bank-inspired cases.

Run with PYTHONPATH pointing to *one* checkout and compare JSON by case ID. No
operational endpoint, external data, or real financial transaction is used.
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from backend.historical_incident_engine import (
    CompromiseAssessmentInput,
    classify_compromise_authority,
)
from backend.security_analytics import _detect_defensive_signals
from backend.security_app_finance import analyze_identity_domain
from backend.security_ingest import SecurityEventV2
from backend.vulnerability_intelligence import (
    DependencyQuery,
    OsvAffectedRange,
    PublishedAdvisorySpec,
    evaluate_advisory_applicability,
    evaluate_single_range,
)


def collect():
    def event(eid, offset, **kwargs):
        options = dict(
            version=2,
            tenant="fixture-bank",
            asset="simulated-ledger",
            source="fixture-idp",
            event_id=eid,
            observed=datetime(2025, 1, 1, tzinfo=UTC) + timedelta(seconds=offset),
            kind="identity",
            action="login",
            outcome="failure",
            principal_hash="principal-a",
        )
        return SecurityEventV2(**(options | kwargs))

    rows = {}
    for name in (
        "linked",
        "other_subject",
        "other_asset",
        "prior_change",
        "outside_window",
        "revocation_only",
        "denied_change",
        "missing_subject",
        "duplicate",
    ):
        failures = [event(f"failure-{i}", i) for i in range(5)]
        if name == "duplicate":
            failures = [failures[0]] * 5
        change = event(
            "change",
            {"prior_change": -3, "outside_window": 309}.get(name, 15),
            asset="second-host" if name == "other_asset" else "simulated-ledger",
            principal_hash={
                "missing_subject": None,
                "other_subject": "principal-b",
            }.get(name, "principal-a"),
            outcome="failure" if name == "denied_change" else "success",
            action="token_revoke" if name == "revocation_only" else "privilege",
        )
        events = failures + [change]
        report, _ = analyze_identity_domain(
            tenant="fixture-bank", investigation_id="fixture-case", events=events
        )
        # Analytics caller groups by asset/kind/source; match that real grouping here.
        per_asset = [
            [e for e in events if e.asset == a] for a in {e.asset for e in events}
        ]
        flags = {
            s
            for group in per_asset
            for s in _detect_defensive_signals("identity", group, {}, {}, None)
        }
        rows[name] = {
            "expected_pattern": name == "linked",
            "agent_05_observed": any(
                "credential_compromise_pattern" in r["signals"]
                for r in report["signals"]
            ),
            "analytics_observed": "credential_compromise_pattern" in flags,
            "classified_compromised_principal_count": len(
                report.get("compromised_principals", [])
            ),
            "effect_authorized": report["effect_authorized"],
        }
    authority = {}
    for name, delta, expected in [
        (
            "one_domain",
            {"distinct_domains_corroborating": 1},
            "LEVEL_2_SUSPICIOUS_OBSERVATION",
        ),
        (
            "blank_attestation",
            {"freshness_status": "UNKNOWN", "ground_truth_source": "  "},
            "UNKNOWN",
        ),
        (
            "conflict",
            {"contradictory_benign_evidence": True},
            "LEVEL_2_SUSPICIOUS_OBSERVATION",
        ),
        (
            "unsupported_signals",
            {"security_signals": ("uncited-a", "uncited-b")},
            "LEVEL_3_CORROBORATED_SECURITY_INCIDENT",
        ),
        ("corroborated_fixture", {}, "LEVEL_4_INDEPENDENTLY_ESTABLISHED_COMPROMISE"),
    ]:
        req = dict(
            case_id="simulated-authority",
            tenant="fixture-bank",
            freshness_status="FRESH",
            security_signals=("privilege_change", "abnormal_outbound_data_transfer"),
            independent_source_count=2,
            distinct_domains_corroborating=2,
            authoritative_historical_ground_truth=True,
            ground_truth_source="fixture-adjudication",
        )
        res = classify_compromise_authority(CompromiseAssessmentInput(**(req | delta)))
        authority[name] = {
            "expected": expected,
            "observed": res["evidence_level"],
            "effect_authorized": res["effect_authorized"],
        }
    applicability = {}
    for eco, package, qpackage, expected in [
        ("PyPI", "example--pkg", "EXAMPLE._Pkg", "AFFECTED"),
        ("npm", "example_pkg", "example-pkg", "CORRECTED_OR_UNAFFECTED"),
        ("Go", "invalid.example/Lib", "invalid.example/lib", "CORRECTED_OR_UNAFFECTED"),
    ]:
        adv = PublishedAdvisorySpec(
            advisory_id="fixture-advisory",
            ecosystem=eco,
            source="osv",
            package=package,
            severity_score=1.0,
            published_at="2025-01-01",
            provenance_sha256="a" * 64,
            ranges=(OsvAffectedRange(introduced="0", fixed="2"),),
        )
        q = DependencyQuery(
            query_id="fixture-q",
            repository_id="fixture",
            ecosystem=eco,
            package=qpackage,
            installed_version="1",
        )
        res = evaluate_advisory_applicability(q, [adv])
        applicability[eco] = {
            "expected": expected,
            "observed": res["verdict"],
            "compromise_claimed": res["compromise_claimed"],
        }
    for k, bounds in [
        ("inverted_range", dict(introduced="2", fixed="1")),
        ("overdetermined_range", dict(introduced="1", fixed="3", last_affected="2")),
    ]:
        applicability[k] = {
            "expected": "UNKNOWN_APPLICABILITY",
            "observed": evaluate_single_range("1.2", OsvAffectedRange(**bounds)),
        }
    return {
        "identity": rows,
        "compromise_authority": authority,
        "published_applicability": applicability,
        "note": "Developer-authored exposed unit controls; do not infer bank accuracy. LEVEL 4 is a pre-adjudicated inert fixture only.",
    }


def openstack_control(path):
    """Evaluate the same pinned VM histories via the selected checkout's real classifier."""
    import hashlib
    from backend.historical_incident_engine import detect_historical_log_window_anomaly
    from backend.telemetry_intelligence import parse_raw_openstack_sessions

    pins = {
        "anomaly_labels.txt": "92610786e4458ac561c231e1e0df4d427525ae42fd92393ca22228d30fc95303",
        "openstack_abnormal.log": "7ab718fbb2f2b804893955cecf37ad9533cfa0efaf5b03009474d5bb019b6af4",
        "openstack_normal1.log": "4e4d47347bdae198056bb3b0a8a755e1cb0100d6c6a30bbd4058684234769199",
        "openstack_normal2.log": "3c51741dcea1fb0731d1f86588b12587707e7abea01e725ee16c9441b8b68db7",
    }
    if {p.name for p in path.glob("*.log")} != {n for n in pins if n.endswith(".log")}:
        raise ValueError("unexpected raw file inventory")
    for name, expected in pins.items():
        with (path / name).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError("OpenStack source digest mismatch")
    normal, abnormal = parse_raw_openstack_sessions(path)
    out = {}
    for name, groups in (
        ("publisher_normal", normal),
        ("publisher_operational_anomaly", abnormal),
    ):
        preds = []
        for r in groups:
            rec = {
                "lines": len(r["templates"]),
                "levels": r["levels"],
                "distinct_templates": len(set(r["templates"])),
            }
            preds.append(detect_historical_log_window_anomaly(rec, dataset="openstack"))
        out[name] = {
            "vm_sessions": len(groups),
            "operational_anomaly_flags": sum(x["predicted_anomaly"] for x in preds),
            "unsupported_security_claims": sum(
                x["predicted_security_incident"] for x in preds
            ),
        }
    return {
        "result": out,
        "source_hashes": pins,
        "source": "https://github.com/aaron-y-chen/deeplog/tree/0fcb35db66123be4ce37173f49a4f93bdbb8514c/example/data/OpenStack",
        "scope": "All sessions with instance IDs; publisher labels four operationally abnormal VMs, NOT four attacks. Security claims from aggregate severity/count without identity evidence are unsubstantiated, not independently confirmed false positives.",
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--openstack-dir", type=Path)
    a = p.parse_args()
    result = collect()
    if a.openstack_dir:
        result["archived_openstack"] = openstack_control(a.openstack_dir)
    a.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
