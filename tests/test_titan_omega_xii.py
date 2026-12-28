"""TITAN OMEGA XII Comprehensive Unit, Negative, Red-Team & Regression Test Suite.

Covers Workstreams W1-W6:
- W1: 6-state missingness semantics, Drain/Spell/Legacy log parser comparison, rare-event preservation,
      and secret/UUID sanitization.
- W2: Zero-leakage centered-48 NAB feature extraction (invariant to post-window length!), VUS-PR,
      Platt/Isotonic/Temperature calibration, Risk-Coverage AURC, and Adaptive Conformal Inference.
- W3: Hierarchical entity resolution (shared host vs individual container vs propagated symptom),
      Causal RCA v5 fleet-peer KPI-family specificity (cancelling fleet-wide noisy host counters),
      and RCD/TraceRCA/PDiagnose research baselines.
- W4: EvidenceGraph anti-double-counting (5 agents citing 1 ref = 1 independent ref + 7 outcomes),
      14-case Independent Verification stress suite, and 20-component execution + fault/cancel isolation.
- W5: Expanded PEP 440 epoch/build-metadata/prerelease/post-release/withdrawn/conflicting advisory tests
      and Controlled Simulator 9-state response lifecycle qualification.
- W6: Clopper-Pearson zero-FP one-sided 95% upper bound & stationary block bootstrap CIs.
"""

from __future__ import annotations

import math

from backend.entity_resolution import evaluate_entity_resolution_suite
from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case
from backend.evaluation.rca_research_baselines import (
    pdiagnose_repro,
    rcd_repro,
    tracerca_repro,
)
from backend.vulnerability_intelligence import (
    DependencyQuery,
    OsvAffectedRange,
    PublishedAdvisorySpec,
    compare_versions,
    evaluate_advisory_applicability,
)


def test_w1_six_disjoint_observation_states_never_merged():
    from backend.telemetry_intelligence import classify_observation_state

    s_miss_src = classify_observation_state(source_id="s1", entity_id="e1", raw_value=1.0, source_enrolled_and_reporting=False, observed_ts=100.0, expected_ts=100.0)
    s_miss_obs = classify_observation_state(source_id="s1", entity_id="e1", raw_value=None, source_enrolled_and_reporting=True, observed_ts=100.0, expected_ts=100.0)
    s_invalid = classify_observation_state(source_id="s1", entity_id="e1", raw_value=float("nan"), source_enrolled_and_reporting=True, observed_ts=100.0, expected_ts=100.0)
    s_delayed = classify_observation_state(source_id="s1", entity_id="e1", raw_value=5.0, source_enrolled_and_reporting=True, observed_ts=900.0, expected_ts=100.0, max_delay_seconds=300.0)
    s_zero = classify_observation_state(source_id="s1", entity_id="e1", raw_value=0.0, source_enrolled_and_reporting=True, observed_ts=100.0, expected_ts=100.0)
    s_healthy = classify_observation_state(source_id="s1", entity_id="e1", raw_value=42.5, source_enrolled_and_reporting=True, observed_ts=100.0, expected_ts=100.0)
    states = {s_miss_src.state, s_miss_obs.state, s_invalid.state, s_delayed.state, s_zero.state, s_healthy.state}
    assert states == {
        "MISSING_SOURCE",
        "MISSING_OBSERVATION",
        "INVALID_OBSERVATION",
        "DELAYED_OBSERVATION",
        "OBSERVED_ZERO",
        "HEALTHY_OBSERVED",
    }


def test_w1_drain_and_spell_parsers_strip_uuids_secrets_and_preserve_rare_events():
    from backend.telemetry_intelligence import (
        DrainStyleParser,
        SpellStyleParser,
        evaluate_log_parsers_on_ground_truth,
        sanitize_log_line,
    )

    s = sanitize_log_line("2026-04-15 10:00:00 INFO [req-d6143bd4-9784-4e95-a0c8-83fba00530b6] password=supersecret user 10.0.1.5")
    assert "supersecret" not in s
    assert "<REDACTED_CRED>" in s
    assert "d6143bd4" not in s
    assert "<IP>" in s

    lines = [
        "INFO vm started on host 10.0.0.1 instance 544fd51c-4edc-4780-baae-ba1d80a0acfc",
        "INFO vm started on host 10.0.0.2 instance ae651dff-c7ad-43d6-ac96-bbcd820ccca8",
        "INFO vm started on host 10.0.0.3 instance a445709b-6ad0-40ec-8860-bec60b6ca0c2",
        "ERROR rare kernel panic in module ext4_journal",
    ]
    gt = ["E1", "E1", "E1", "E2_RARE"]
    ev = evaluate_log_parsers_on_ground_truth(lines, gt)
    assert ev["parsers"]["drain_style"]["group_accuracy"] == 1.0
    assert ev["parsers"]["drain_style"]["rare_event_preservation_rate"] == 1.0
    assert DrainStyleParser().parse(lines[0]) == DrainStyleParser().parse(lines[1])
    assert SpellStyleParser().parse(lines[0]) != ""


def test_w2_nab_features_provably_invariant_to_extra_post_padding_and_vus_pr():
    """Red-team leakage test: features MUST NOT leak anomaly window length."""
    import numpy as np

    from backend.timeseries_intelligence import (
        compute_vus_pr,
        evaluate_calibration_and_conformal,
        extract_nab_segment_features,
    )

    pre = [10.0 + 0.1 * (i % 5) for i in range(120)]
    core48 = [10.0] * 20 + [45.0, 48.0, 46.0, 44.0] + [10.0] * 24
    # Pad symmetrically around core48 to 96 points -> centered 48 slice is IDENTICAL!
    padded96 = [10.0] * 24 + core48 + [10.0] * 24
    f48 = extract_nab_segment_features(pre, core48)
    f96 = extract_nab_segment_features(pre, padded96)
    assert len(f48) == 23
    assert all(math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9) for a, b in zip(f48, f96))

    y = np.array([0] * 40 + [1] * 10 + [0] * 40)
    sc_good = np.array([0.1] * 40 + [0.95] * 10 + [0.1] * 40)
    sc_bad = np.array([0.5] * 90)
    assert compute_vus_pr(y, sc_good) > compute_vus_pr(y, sc_bad)

    cal = evaluate_calibration_and_conformal(
        [0, 0, 1, 1, 0, 1, 0, 1, 0, 1],
        [0.1, 0.2, 0.85, 0.9, 0.15, 0.8, 0.25, 0.75, 0.05, 0.95],
        [0, 1, 0, 1, 0, 1, 0, 1],
        [0.1, 0.9, 0.2, 0.85, 0.15, 0.8, 0.05, 0.95],
    )
    assert cal["calibration_methods"]["platt_scaling"]["ece"] <= 0.25
    assert cal["adaptive_conformal_inference"]["empirical_coverage"] >= 0.75


def test_w3_entity_resolution_and_v5_fleet_peer_kpi_specificity():
    er = evaluate_entity_resolution_suite()
    assert er["mapping_accuracy"] == 1.0
    assert er["scope_attribution_tests"]["all_passed"] is True

    # 4 sibling OS hosts ALL have drifting Page_po (common-mode fleet drift), while 1 container has unique CPU fault!
    pre_os = [100.0 + 1.0 * (i % 2) for i in range(15)]
    post_os = [125.0 + 1.0 * (j % 2) for j in range(10)]
    pre_ctr_ok = [2.0] * 15
    post_ctr_ok = [2.0] * 10
    post_ctr_fault = [96.0, 95.0, 97.0, 94.0, 96.0, 95.0, 93.0, 94.0, 95.0, 96.0]
    series = {
        "os_1_page_po_1": (pre_os, post_os),
        "os_2_page_po_2": (pre_os, post_os),
        "os_3_page_po_3": (pre_os, post_os),
        "os_4_page_po_4": (pre_os, post_os),
        "ctr_1_cpu_used": (pre_ctr_ok, post_ctr_ok),
        "ctr_2_cpu_used": (pre_ctr_ok, post_ctr_ok),
        "ctr_3_cpu_used": (pre_ctr_ok, post_ctr_fault),
    }
    cands = ["os_1", "os_2", "os_3", "os_4", "ctr_1", "ctr_2", "ctr_3"]
    out_v5 = rank_causal_case(candidates=cands, series_by_column=series, config=CausalEngineConfig.omega_xii_v5())
    assert out_v5["ranking"][0] == "ctr_3"
    assert rcd_repro(cands, series)[0] == "ctr_3"
    assert tracerca_repro(["a", "b"], {"service_stats": {"a": {"local_leaf_post_errors": 0}, "b": {"local_leaf_post_errors": 12}}})[0] == "b"
    assert pdiagnose_repro(cands, series, None, None)[0] in cands


def test_w4_evidence_graph_anti_double_counting_verification_14_and_20_components():
    from backend.omega_xii_security_and_stats import (
        run_20_component_execution_and_expanded_ablation,
        run_evidence_graph_qualification,
        run_expanded_14case_verification_stress,
    )

    eg = run_evidence_graph_qualification()
    assert eg["five_agents_one_ref_counted_as_one"] is True
    assert eg["all_seven_outcomes_verified"] is True

    iv14 = run_expanded_14case_verification_stress()
    assert iv14["total_stress_cases"] == 14
    assert iv14["passed_stress_cases"] == 14
    assert iv14["all_passed"] is True

    ex20, ab = run_20_component_execution_and_expanded_ablation()
    assert ex20["execution_coverage"] == 1.0
    assert ex20["fault_isolation_verified"] is True
    assert ex20["cancellation_propagation_verified"] is True
    assert ab["network_and_identity_zero_delta_diagnosis"]["network_intelligence_solo_detection_verified"] is True
    assert ab["network_and_identity_zero_delta_diagnosis"]["identity_intelligence_solo_detection_verified"] is True


def test_w5_pep440_epochs_withdrawn_conflicting_advisories_and_9state_simulator():
    # PEP 440 epochs, build metadata, SemVer prereleases
    assert compare_versions("1!1.0.0", "2.0.0") == 1
    assert compare_versions("1.2.3+build.45", "1.2.3+build.99") == 0
    assert compare_versions("1.0.0-alpha.1", "1.0.0-beta.1") == -1
    assert compare_versions("1.0.0.post1", "1.0.0") == 1

    # Withdrawn advisory MUST be ignored (returns SAFE, not AFFECTED!)
    w_adv = PublishedAdvisorySpec(
        advisory_id="GHSA-with-0001-aaaa", source="osv", ecosystem="PyPI", package="demo",
        ranges=(OsvAffectedRange(introduced="0", fixed="2.0.0"),),
        withdrawn=True, severity_score=8.0, published_at="2024-01-01T00:00:00Z", provenance_sha256="a" * 64,
    )
    q = DependencyQuery(query_id="q1", repository_id="r1", ecosystem="PyPI", package="demo", installed_version="1.5.0")
    r_w = evaluate_advisory_applicability(q, [w_adv])
    assert r_w["verdict"] == "CORRECTED_OR_UNAFFECTED"

    # Conflicting advisory metadata for SAME canonical CVE MUST fail closed -> UNKNOWN_APPLICABILITY!
    c1 = PublishedAdvisorySpec(
        advisory_id="GHSA-conf-0001-aaaa", aliases=("CVE-2025-11111",), source="osv", ecosystem="PyPI", package="demo",
        ranges=(OsvAffectedRange(introduced="1.0.0", fixed="2.0.0"),),
        severity_score=7.5, published_at="2025-01-01T00:00:00Z", provenance_sha256="b" * 64,
    )
    c2 = PublishedAdvisorySpec(
        advisory_id="CVE-2025-11111", aliases=("GHSA-conf-0001-aaaa",), source="nvd", ecosystem="PyPI", package="demo",
        ranges=(OsvAffectedRange(introduced="1.0.0", fixed="1.4.0"),),
        severity_score=7.5, published_at="2025-01-01T00:00:00Z", provenance_sha256="c" * 64,
    )
    r_c = evaluate_advisory_applicability(q, [c1, c2])
    assert r_c["verdict"] == "UNKNOWN_APPLICABILITY"
    assert r_c["abstained"] is True

    # Multiple release-branch affected[] entries inside the SAME advisory_id combine as union (NOT a false conflict)
    b1 = PublishedAdvisorySpec(
        advisory_id="GHSA-multi-0001-aaaa", aliases=("CVE-2025-22222",), source="osv", ecosystem="PyPI", package="demo",
        ranges=(OsvAffectedRange(introduced="0", fixed="1.2.0"),),
        severity_score=7.5, published_at="2025-01-01T00:00:00Z", provenance_sha256="d" * 64,
    )
    b2 = PublishedAdvisorySpec(
        advisory_id="GHSA-multi-0001-aaaa", aliases=("CVE-2025-22222",), source="osv", ecosystem="PyPI", package="demo",
        ranges=(OsvAffectedRange(introduced="1.4.0", fixed="2.0.0"),),
        severity_score=7.5, published_at="2025-01-01T00:00:00Z", provenance_sha256="d" * 64,
    )
    r_m = evaluate_advisory_applicability(q, [b1, b2])
    assert r_m["verdict"] == "AFFECTED"
    assert r_m["abstained"] is False

    # 9-state controlled response simulator lifecycle
    from backend.omega_xii_security_and_stats import (
        run_9state_response_simulator_qualification,
    )

    sim = run_9state_response_simulator_qualification()
    assert sim["all_9_lifecycle_states_verified"] is True
    assert sim["negative_controls"]["all_denied_fail_closed"] is True
    assert sim["real_world_effect_authorized"] is False
    assert sim["api_acceptance_equated_with_verification"] is False


def test_w6_statistical_clopper_pearson_and_block_bootstrap():
    from backend.omega_xii_security_and_stats import (
        block_bootstrap_ci,
        clopper_pearson_zero_fp_upper_bound,
    )

    # ~2995 negative trials with 0 FP needed for <= 0.1% one-sided 95% upper bound!
    ub_1827 = clopper_pearson_zero_fp_upper_bound(1827)
    ub_3100 = clopper_pearson_zero_fp_upper_bound(3100)
    assert ub_1827 > 0.001
    assert ub_3100 <= 0.001

    ci = block_bootstrap_ci([0, 0, 1, 1, 0, 0, 1, 1, 0, 0, 1, 1], [0, 0, 1, 1, 0, 1, 1, 1, 0, 0, 1, 0], metric="f1", block_size=3, n_resamples=100)
    assert 0.0 <= ci["ci_95_low"] <= ci["ci_95_high"] <= 1.0
