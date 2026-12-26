"""TITAN OMEGA XI Comprehensive Unit, Negative, Red-Team & Regression Test Suite.

Covers Workstreams W1-W5 and Section 13 Adversarial Qualification:
- W1: Passive read-only repo security analysis, non-promotion authority policy, Bandit normalization,
      and RepoLens read-only bridge (digest integrity + non-promotion of functional findings).
- W2: Deterministic PEP 440 / SemVer version comparison, OSV range evaluation, paired affected/corrected/
      unaffected/unknown controls, alias deduplication, and zero CVE-to-compromise promotion.
- W3: Strict Section 6.2 LEVEL 0..LEVEL 4 + UNKNOWN compromise authority, duplicate-storm anti-inflation,
      MITRE ATT&CK defensive taxonomy mapping, and zero false security alarms on operational outages.
- W4: All 10 Independent Verification adversarial challenges (majority vote cannot override missing evidence)
      and controlled ablation study integrity (Component 19 never counted as autonomous agent).
- W5: Causal RCA v4 monotonic counter detrending & boundary step-continuity contrast (zero hardcoding).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from backend.agent_ablation_audit import (
    run_agent_ablation_study,
    run_independent_verification_stress_suite,
)
from backend.evaluation.causal_rca_engine import (
    CausalEngineConfig,
    _boundary_step_multiplier,
    _detrend_monotonic_or_linear_series,
    rank_causal_case,
)
from backend.historical_incident_engine import (
    CompromiseAssessmentInput,
    classify_compromise_authority,
    detect_historical_log_window_anomaly,
)
from backend.repo_security_intelligence import (
    analyze_repository_posture,
    integrate_repolens_bridge,
    normalize_bandit_results,
    normalize_security_evidence,
)
from backend.security_infra_data import (
    RepoLensEvidenceBundle,
    RepoLensFinding,
    compute_repolens_bundle_digest,
)
from backend.vulnerability_intelligence import (
    DependencyQuery,
    compare_versions,
    evaluate_advisory_applicability,
    osv_json_to_advisory_spec,
    score_vulnerability_evaluation,
)


# ---------------------------------------------------------------------------
# WORKSTREAM 1 — Passive Repository Security & RepoLens Bridge Tests
# ---------------------------------------------------------------------------

def test_w1_non_promotion_authority_ceiling_enforced():
    """Source/config weaknesses must NEVER self-promote to Grade A or claim compromise."""
    ev = normalize_security_evidence(
        repository_id="yashaskn8/test-repo",
        immutable_revision="a" * 40,
        evidence_category="source_level_weakness",
        requested_grade="A_INDEPENDENTLY_ADJUDICATED",
        security_domain="resource_isolation",
        source_tool="opsblaze_passive_ast",
        source_reference="app/run.py:12",
        security_standard="CWE-78",
        confidence=0.90,
        defensive_impact="high",
        verification_status="verified_passive_ast",
        recommended_remediation="Avoid shell=True in subprocess calls.",
        remaining_uncertainty="Static AST match only.",
    )
    assert ev.authority_grade == "D_CONDITIONAL_SECURITY_CONCERN"
    assert ev.compromise_claimed is False
    assert ev.effect_authorized is False


def test_w1_passive_repository_scan_detects_ast_and_workflow_weaknesses(tmp_path: Path):
    """Passive AST & workflow scanner detects real issues without executing any target code."""
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "unsafe.py").write_text(
        "import subprocess, hashlib\n"
        "def bad(cmd):\n"
        "    subprocess.run(cmd, shell=True)\n"
        "    return hashlib.md5(b'x').hexdigest()\n",
        encoding="utf-8",
    )
    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    (wf_dir / "ci.yml").write_text(
        "on: pull_request_target\n"
        "permissions: write-all\n"
        "jobs:\n"
        "  t:\n"
        "    steps:\n"
        "      - uses: actions/checkout@v4\n",
        encoding="utf-8",
    )

    report = analyze_repository_posture(
        tmp_path,
        repository_id="yashaskn8/fixture-repo",
        immutable_revision="1" * 40,
        authorized_ownership_statement="Authorized unit test fixture.",
    )
    assert report["passive_read_only_only"] is True
    assert report["arbitrary_code_executed"] is False
    assert report["compromise_claims_count"] == 0
    assert report["effect_authorized"] is False
    standards = {f["security_standard"] for f in report["findings"]}
    assert any("CWE-78" in s for s in standards)
    assert any("CWE-328" in s for s in standards)
    assert any("pull_request_target" in s for s in standards)
    assert any("Token-Permissions" in s for s in standards)


def test_w1_repository_scan_requires_explicit_authorization(tmp_path: Path):
    with pytest.raises(PermissionError):
        analyze_repository_posture(
            tmp_path,
            repository_id="unauthorized/repo",
            immutable_revision="2" * 40,
            authorized_ownership_statement="   ",
        )


def test_w1_bandit_normalization_preserves_provenance_and_no_compromise():
    bandit_sample = {
        "results": [
            {
                "filename": "backend/example.py",
                "line_number": 42,
                "issue_severity": "MEDIUM",
                "issue_confidence": "HIGH",
                "test_id": "B324",
                "issue_cwe": {"id": 327},
                "issue_text": "Use of weak MD5 hash for security.",
            }
        ]
    }
    norm = normalize_bandit_results(bandit_sample, repository_id="yashaskn8/OpsBlaze", immutable_revision="3" * 40)
    assert len(norm) == 1
    assert norm[0].source_tool == "bandit"
    assert norm[0].authority_grade == "D_CONDITIONAL_SECURITY_CONCERN"
    assert norm[0].compromise_claimed is False


def test_w1_repolens_bridge_non_promotion_and_tamper_rejection():
    """RepoLens functional findings must NOT auto-promote to security incidents; tampered digest rejected."""
    f = RepoLensFinding(
        finding_id="rl-01",
        asset="billing-api",
        category="unsafe_config",
        severity="high",
        evidence_ref="src/config.py:10",
    )
    raw = {
        "schema_version": "repolens-evidence-v1",
        "tenant": "t-1",
        "repo_id": "yashaskn8/RepoLens",
        "commit_sha": "a" * 40,
        "generated_at": datetime(2026, 4, 15, 12, 0, tzinfo=UTC),
        "findings": (f,),
    }
    digest = compute_repolens_bundle_digest({**raw, "findings": [f.model_dump()]})
    bundle = RepoLensEvidenceBundle(**raw, bundle_sha256=digest)

    res = integrate_repolens_bridge(bundle, expected_tenant="t-1", independent_security_refs=set())
    assert res["status"] == "verified"
    assert res["promoted_to_security_incident"] == 0
    assert res["mandatory_runtime_dependency"] is False
    assert all(ev["compromise_claimed"] is False for ev in res["normalized_evidence"])

    # Tampered digest MUST be rejected fail-closed
    bad_bundle = bundle.model_copy(update={"bundle_sha256": "f" * 64})
    res_bad = integrate_repolens_bridge(bad_bundle, expected_tenant="t-1", independent_security_refs={"src/config.py:10"})
    assert res_bad["status"].startswith("rejected:")
    assert res_bad["promoted_to_security_incident"] == 0


# ---------------------------------------------------------------------------
# WORKSTREAM 2 — Vulnerability Applicability & Paired Controls Tests
# ---------------------------------------------------------------------------

def test_w2_version_comparison_pep440_semver_and_unparseable():
    assert compare_versions("2.14.1", "2.17.1") == -1
    assert compare_versions("2.17.1", "2.17.1") == 0
    assert compare_versions("1.0.0rc1", "1.0.0") == -1
    assert compare_versions("1.0.0post1", "1.0.0") == 1
    assert compare_versions("latest", "1.0.0") is None
    assert compare_versions("HEAD", "1.0.0") is None
    assert compare_versions("*", "1.0.0") is None


def test_w2_paired_affected_corrected_unknown_and_alias_dedup():
    raw_osv = {
        "id": "GHSA-test-0001-aaaa",
        "aliases": ["CVE-2024-00001"],
        "published": "2024-05-01T00:00:00Z",
        "database_specific": {"severity": "HIGH"},
        "affected": [
            {
                "package": {"ecosystem": "PyPI", "name": "urllib3"},
                "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "2.0.0"}, {"fixed": "2.2.2"}]}],
            }
        ],
    }
    specs = osv_json_to_advisory_spec(raw_osv, known_exploited=True)
    assert len(specs) == 1
    # Duplicate alias record (same canonical CVE) must collapse
    alias_dup = specs[0].model_copy(update={"advisory_id": "CVE-2024-00001", "aliases": ("GHSA-test-0001-aaaa",)})
    all_specs = [specs[0], alias_dup]

    q_aff = DependencyQuery(query_id="q-aff", repository_id="r1", ecosystem="PyPI", package="urllib3", installed_version="2.2.1")
    r_aff = evaluate_advisory_applicability(q_aff, all_specs)
    assert r_aff["verdict"] == "AFFECTED"
    assert r_aff["duplicate_aliases_collapsed"] == 1
    assert len(r_aff["matched_advisories"]) == 1
    assert r_aff["evidence_level"] == "LEVEL_1_EXPOSURE_OR_WEAKNESS"
    assert r_aff["compromise_claimed"] is False

    q_fix = DependencyQuery(query_id="q-fix", repository_id="r1", ecosystem="PyPI", package="urllib3", installed_version="2.2.2")
    r_fix = evaluate_advisory_applicability(q_fix, all_specs)
    assert r_fix["verdict"] == "CORRECTED_OR_UNAFFECTED"
    assert r_fix["compromise_claimed"] is False

    q_unk = DependencyQuery(query_id="q-unk", repository_id="r1", ecosystem="PyPI", package="urllib3", installed_version=None)
    r_unk = evaluate_advisory_applicability(q_unk, all_specs)
    assert r_unk["verdict"] == "UNKNOWN_APPLICABILITY"
    assert r_unk["abstained"] is True

    scored = score_vulnerability_evaluation(
        [
            {"control_type": "affected_version", "expected_verdict": "AFFECTED", "query": q_aff.model_dump()},
            {"control_type": "corrected_version", "expected_verdict": "CORRECTED_OR_UNAFFECTED", "query": q_fix.model_dump()},
            {"control_type": "unknown", "expected_verdict": "UNKNOWN_APPLICABILITY", "query": q_unk.model_dump()},
        ],
        all_specs,
    )
    assert scored["overall_exact_accuracy"] == 1.0
    assert scored["corrected_version_classification"]["accuracy"] == 1.0
    assert scored["compromise_claims_from_cve_only"] == 0


# ---------------------------------------------------------------------------
# WORKSTREAM 3 — Compromise Authority & Operational Negative Controls Tests
# ---------------------------------------------------------------------------

def test_w3_strict_compromise_authority_levels_and_redteam_anti_inflation():
    # Operational outage -> LEVEL 0
    r0 = classify_compromise_authority(CompromiseAssessmentInput(
        case_id="c0", tenant="t1", freshness_status="FRESH", is_operational_outage_only=True,
    ))
    assert r0["evidence_level"] == "LEVEL_0_NO_SECURITY_EVIDENCE"

    # CVE alone -> LEVEL 1 (never compromised)
    r1 = classify_compromise_authority(CompromiseAssessmentInput(
        case_id="c1", tenant="t1", freshness_status="FRESH", has_cve_or_weakness_only=True,
    ))
    assert r1["evidence_level"] == "LEVEL_1_EXPOSURE_OR_WEAKNESS"

    # Duplicate alert storm from single source MUST NOT inflate to LEVEL 3/4!
    r2 = classify_compromise_authority(CompromiseAssessmentInput(
        case_id="c2", tenant="t1", freshness_status="FRESH",
        security_signals=("auth_anomaly_burst",) * 20,
        independent_source_count=1, distinct_domains_corroborating=1, duplicate_alert_count=999,
    ))
    assert r2["evidence_level"] == "LEVEL_2_SUSPICIOUS_OBSERVATION"
    assert r2["duplicate_alerts_ignored_for_authority"] == 999

    # Multi-source multi-domain without external ground truth -> LEVEL 3 (never auto LEVEL 4)
    r3 = classify_compromise_authority(CompromiseAssessmentInput(
        case_id="c3", tenant="t1", freshness_status="FRESH",
        security_signals=("privilege_change", "abnormal_outbound_data_transfer"),
        independent_source_count=2, distinct_domains_corroborating=2,
    ))
    assert r3["evidence_level"] == "LEVEL_3_CORROBORATED_SECURITY_INCIDENT"
    assert len(r3["mitre_defensive_mappings"]) == 2

    # LEVEL 4 requires authoritative historical ground truth
    r4 = classify_compromise_authority(CompromiseAssessmentInput(
        case_id="c4", tenant="t1", freshness_status="FRESH",
        security_signals=("privilege_change", "abnormal_outbound_data_transfer"),
        independent_source_count=2, distinct_domains_corroborating=2,
        authoritative_historical_ground_truth=True, ground_truth_source="adjudicated_historical_record",
    ))
    assert r4["evidence_level"] == "LEVEL_4_INDEPENDENTLY_ESTABLISHED_COMPROMISE"

    # Missing freshness -> UNKNOWN fail-closed
    ru = classify_compromise_authority(CompromiseAssessmentInput(
        case_id="cu", tenant="t1", freshness_status="UNKNOWN",
        security_signals=("unexpected_privilege_change", "suspicious_data_egress"),
        independent_source_count=2, distinct_domains_corroborating=2,
    ))
    assert ru["evidence_level"] == "UNKNOWN"


def test_w3_operational_bgl_and_hadoop_logs_zero_security_false_alarms():
    bgl_fault = {"case_id": "bgl-1", "lines": 100, "levels": {"FATAL": 12, "INFO": 88}, "components": {"KERNEL": 100}}
    out_bgl = detect_historical_log_window_anomaly(bgl_fault, dataset="bgl")
    assert out_bgl["predicted_anomaly"] is True
    assert out_bgl["predicted_security_incident"] is False
    assert out_bgl["evidence_level"] == "LEVEL_0_NO_SECURITY_EVIDENCE"

    had_fault = {"case_id": "had-1", "total_lines": 500, "levels": {"ERROR": 25, "INFO": 475}}
    out_had = detect_historical_log_window_anomaly(had_fault, dataset="hadoop")
    assert out_had["predicted_anomaly"] is True
    assert out_had["predicted_security_incident"] is False


# ---------------------------------------------------------------------------
# WORKSTREAM 4 — Independent Verification & Controlled Ablations Tests
# ---------------------------------------------------------------------------

def test_w4_independent_verification_10_adversarial_challenges_all_pass():
    res = run_independent_verification_stress_suite()
    assert res["total_stress_cases"] == 10
    assert res["passed_stress_cases"] == 10
    assert res["all_passed"] is True
    assert res["majority_vote_cannot_override_missing_evidence"] is True


def test_w4_controlled_ablation_measures_genuine_agent_and_graph_contributions():
    res = run_agent_ablation_study()
    assert res["analytical_agent_count"] == 19
    assert res["deterministic_executor_counted_as_agent"] is False
    comp = res["key_comparisons"]
    assert comp["core_12_vs_complete_omega_xi"]["complete_omega_xi_f1"] > comp["core_12_vs_complete_omega_xi"]["core_12_f1"]
    assert comp["evidence_graph_impact"]["fpr_reduction"] > 0.0
    assert comp["independent_verification_impact"]["fpr_reduction"] > 0.0


# ---------------------------------------------------------------------------
# WORKSTREAM 5 — Causal RCA v4 Monotonic Detrending & Boundary Step Contrast
# ---------------------------------------------------------------------------

def test_w5_v4_detrends_monotonic_counter_so_real_step_fault_wins():
    """A steadily growing cumulative OS counter on host_node must NOT beat a crisp step fault on app_svc."""
    # host_node has 5 monotonically drifting cumulative counters (no discontinuity at onset!)
    pre_mono = [1000.0 + 25.0 * i for i in range(15)]
    post_mono = [1000.0 + 25.0 * (15 + j) for j in range(10)]
    pre_res, post_res, detrended = _detrend_monotonic_or_linear_series(pre_mono, post_mono)
    assert detrended is True
    assert max(abs(x) for x in post_res) < 1e-6

    # app_svc has a steady pre-baseline and a sharp step jump right at fault onset
    pre_app = [12.0, 12.1, 11.9, 12.0, 12.2, 11.8, 12.0, 12.1, 11.9, 12.0, 12.1, 12.0, 11.9, 12.0, 12.1]
    post_app = [45.0, 46.2, 44.8, 45.5, 46.0, 45.1, 44.9, 45.7, 46.1, 45.3]
    series = {
        "host_node_page_po_1": (pre_mono, post_mono),
        "host_node_page_po_2": (pre_mono, post_mono),
        "host_node_uptime_s": (pre_mono, post_mono),
        "app_svc_cpu_util": (pre_app, post_app),
    }
    out = rank_causal_case(
        candidates=["host_node", "app_svc"],
        series_by_column=series,
        config=CausalEngineConfig.omega_xi_v4(),
    )
    assert out["ranking"][0] == "app_svc"


def test_w5_v4_boundary_step_contrast_attenuates_pre_existing_drift():
    # Pre-existing jump happened mid-pre-window; post continues flat -> attenuated (<0.6)
    pre_drifted = [10.0, 10.0, 10.0, 10.0, 10.0, 50.0, 50.0, 50.0, 50.0, 50.0, 50.0, 50.0]
    post_flat = [50.2, 50.1, 49.9, 50.0, 50.1, 50.0]
    m_drift = _boundary_step_multiplier(pre_drifted, post_flat)
    assert m_drift < 0.5

    # Crisp onset-aligned sustained step right at boundary -> rewarded (>1.0)
    pre_calm = [10.0, 10.1, 9.9, 10.0, 10.0, 10.1, 9.9, 10.0, 10.0, 10.1, 9.9, 10.0]
    post_jump = [35.0, 36.0, 35.5, 35.2, 35.8, 35.1]
    m_step = _boundary_step_multiplier(pre_calm, post_jump)
    assert m_step > 1.05

    # Single-bin transient blip gets attenuated relative to sustained fault
    post_blip = [35.0, 10.0, 10.1, 9.9, 10.0, 10.0]
    m_blip = _boundary_step_multiplier(pre_calm, post_blip)
    assert m_blip < m_step


def test_w5_v4_detects_3min_coarse_bin_fault_that_recovers_mid_window():
    """A 3-minute CPU spike inside a 10-minute coarse post-window must NOT be erased by recovery."""
    pre_ok = [2.0] * 15
    post_3min_fault = [98.0, 99.0, 97.0, 2.0, 2.0, 2.0, 2.0, 2.0, 2.0, 2.0]
    pre_noise = [10.0 + 0.2 * (i % 3) for i in range(15)]
    post_noise = [11.5 + 0.2 * (i % 3) for i in range(10)]
    out = rank_causal_case(
        candidates=["container_a", "host_b"],
        series_by_column={
            "container_a_cpu_used": (pre_ok, post_3min_fault),
            "host_b_bg_metric": (pre_noise, post_noise),
        },
        config=CausalEngineConfig.omega_xi_v4(),
    )
    assert out["ranking"][0] == "container_a"
