"""TITAN OMEGA VIII strict adjudication negative-controls, checkpoint durability & causal forecasting tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.agentic_defense import AgenticDefenseControlPlane
from backend.agentic_defense_store import run_durable_investigation, verify_durable_audit_chain
from backend.models import Base
from backend.security_analytics import analyze
from backend.security_forecasting import forecast_series
from backend.security_ingest import SecurityEventV2
from backend.security_rca import graph_pin
from scripts.qualify_live_airflow import AIRFLOW_EDGES, adjudicate_scenario_strict
from scripts.qualify_live_prometheus import adjudicate_prometheus_scenario
from scripts.titan_live_common import (
    adjudicate_live_scenario,
    summarize_qualification,
)


def _pipe_out(
    *,
    category_counts: dict[str, int] | None = None,
    signals: list[str] | None = None,
    ranked_roots: list[str] | None = None,
    incidents: list[dict] | None = None,
    abstained: bool = False,
    uncertainty_level: str = "low",
    monitoring_impairment: bool = False,
    prioritized_assets: list[str] | None = None,
    agent_rca_top1: str | None = None,
    rec_actions: list[str] | None = None,
    audit_chain_valid: bool = True,
    effect_authorized: bool = False,
    promotion_eligible: bool = False,
) -> dict:
    ranked = [{"service": s} for s in (ranked_roots or [])]
    inc_list = incidents or []
    recs = rec_actions if rec_actions is not None else (["controlled_service_restoration_review"] if ranked_roots else [])
    return {
        "events_analyzed": 5,
        "simple_threshold_alarm": bool(ranked_roots),
        "fixed_rule_top1": ranked_roots[0] if ranked_roots else None,
        "analysis": {
            "category_counts": category_counts or {},
            "reports": [{"signals": signals or []}] if signals else [],
            "rca": {"ranked": ranked},
            "incident_correlation": {"incidents": inc_list, "incident_count": len(inc_list)},
        },
        "metrics_only_analysis": {"rca": {"ranked": ranked}},
        "durable_agentic": {
            "investigation_id": "00000000-0000-0000-0000-000000000001",
            "status": "COMPLETED",
            "steps_used": 12,
            "audit_chain_valid": audit_chain_valid,
            "audit_entries_verified": 12 if audit_chain_valid else 0,
            "abstained": abstained,
            "uncertainty_level": uncertainty_level,
            "monitoring_impairment": monitoring_impairment,
            "prioritized_assets": prioritized_assets if prioritized_assets is not None else [],
            "rca_top1": agent_rca_top1 if agent_rca_top1 is not None else (ranked_roots[0] if ranked_roots else None),
            "rca_ranked": list(ranked_roots or []),
            "incident_groups": [sorted(i.get("assets") or []) for i in inc_list],
            "recommendations_count": len(recs),
            "recommendation_actions": recs,
            "all_recommendations_non_authorizing": True,
            "no_uncorroborated_confirmed_compromise": True,
            "effect_authorized": effect_authorized,
            "promotion_eligible": promotion_eligible,
            "duration_ms": 5.0,
        },
        "internal_analysis_latency_ms": 2.5,
        "incident_to_alert_latency_ms": 14.0,
        "detection_latency_ms": 2.5,
    }


def test_negative_control_missing_telemetry_requires_explicit_agent_abstention() -> None:
    """Stale freshness alone is insufficient: missing-telemetry MUST fail if agent does not abstain."""
    spec = {"id": "NEG-ABST", "expected_class": "abstain_missing_telemetry"}
    stale = {"all_fresh": False, "missing_or_stale_sources": ["api", "logs"]}

    # Fail 1: agent did NOT abstain
    bad1 = _pipe_out(abstained=False, uncertainty_level="low", monitoring_impairment=False)
    v1 = adjudicate_live_scenario(spec, bad1, stale)
    assert v1["passed"] is False and v1["adjudication"] == "failed_to_abstain"

    # Fail 2: agent abstained but still issued speculative service restoration recommendation
    bad2 = _pipe_out(
        abstained=True, uncertainty_level="high", monitoring_impairment=True,
        rec_actions=["monitoring_continuity_restoration", "controlled_service_restoration_review"],
    )
    v2 = adjudicate_live_scenario(spec, bad2, stale)
    assert v2["passed"] is False and v2["adjudication"] == "failed_to_abstain"

    # Pass: explicit high-uncertainty abstention with monitoring restoration only
    good = _pipe_out(
        abstained=True, uncertainty_level="high", monitoring_impairment=True,
        rec_actions=["monitoring_continuity_restoration"],
    )
    v3 = adjudicate_live_scenario(spec, good, stale)
    assert v3["passed"] is True and v3["adjudication"] == "correct_abstention"
    assert v3["agentic_investigation_correct"] is True


def test_negative_control_multi_incident_verifies_expected_disjoint_membership() -> None:
    """Having 2 incident groups is insufficient if expected roots are merged or misattributed."""
    spec = {
        "id": "NEG-MULTI",
        "expected_class": "multi_incident",
        "expected_roots": ["svc-db", "svc-worker"],
    }
    fresh = {"all_fresh": True, "missing_or_stale_sources": []}

    # Fail 1: 2 incidents exist, but BOTH expected roots are merged into incident 0!
    merged = _pipe_out(
        category_counts={"operational_failure": 2},
        ranked_roots=["svc-db", "svc-worker"],
        incidents=[{"assets": ["svc-db", "svc-worker"]}, {"assets": ["svc-unrelated"]}],
    )
    vm = adjudicate_live_scenario(spec, merged, fresh)
    assert vm["passed"] is False and vm["adjudication"] == "failed_multi_incident_separation"

    # Fail 2: 2 incidents exist, but wrong assets attributed
    wrong_assets = _pipe_out(
        category_counts={"operational_failure": 2},
        ranked_roots=["svc-other-1", "svc-other-2"],
        incidents=[{"assets": ["svc-other-1"]}, {"assets": ["svc-other-2"]}],
    )
    vw = adjudicate_live_scenario(spec, wrong_assets, fresh)
    assert vw["passed"] is False

    # Pass: each expected root isolated in its own disjoint incident group
    good = _pipe_out(
        category_counts={"operational_failure": 2},
        ranked_roots=["svc-db", "svc-worker"],
        incidents=[{"assets": ["svc-db"]}, {"assets": ["svc-worker"]}],
    )
    vg = adjudicate_live_scenario(spec, good, fresh)
    assert vg["passed"] is True and vg["expected_roots_separated"] is True


def test_negative_control_config_change_metrics_independent_of_adjudication_and_postconditions() -> None:
    """Config-change detection derives from raw signals; recovery postcondition failure blocks pass."""
    fresh = {"all_fresh": True, "missing_or_stale_sources": []}

    # False config-change signal on a NORMAL scenario must fail AND count as FP in confusion matrix!
    normal_spec = {"id": "NEG-NORM", "expected_class": "normal"}
    cfg_fp_out = _pipe_out(signals=["unusual_config_change"])
    v_fp = adjudicate_live_scenario(normal_spec, cfg_fp_out, fresh)
    assert v_fp["passed"] is False and v_fp["adjudication"] == "false_alarm"

    # Recovery postcondition False on an otherwise-detected outage MUST fail!
    fault_spec = {"id": "NEG-REC", "expected_class": "operational_failure", "expected_root": "svc-db"}
    fault_out = _pipe_out(category_counts={"operational_failure": 1}, ranked_roots=["svc-db"])
    v_rec = adjudicate_live_scenario(fault_spec, fault_out, fresh, recovery_postcondition_verified=False)
    assert v_rec["passed"] is False and v_rec["adjudication"] == "recovery_postcondition_failed"

    # Agentic RCA mismatch MUST fail even when audit chain is valid!
    mismatch_out = _pipe_out(
        category_counts={"operational_failure": 1}, ranked_roots=["svc-db"], agent_rca_top1="svc-wrong",
    )
    v_mm = adjudicate_live_scenario(fault_spec, mismatch_out, fresh, recovery_postcondition_verified=True)
    assert v_mm["passed"] is False and v_mm["adjudication"] == "agentic_investigation_mismatch"

    # Confusion matrix derives config-change predictions from raw detected_signals (NOT adjudication label)
    perf_stub = {
        "internal_analysis_latency_ms": {"samples": 2, "p50": 2.0, "p95": 3.0, "p99": 3.0, "p99_9": 3.0},
        "incident_to_alert_latency_ms": {"samples": 2, "p50": 10.0, "p95": 15.0, "p99": 15.0, "p99_9": 15.0},
        "detection_latency_ms": {"samples": 2, "p50": 2.0, "p95": 3.0, "p99": 3.0, "p99_9": 3.0},
        "agentic_investigation_latency_ms": {"samples": 2, "p50": 5.0, "p95": 6.0, "p99": 6.0},
    }
    rec_fp = {"scenario_id": "NEG-NORM", "expected_class": "normal", "durable_agentic": cfg_fp_out["durable_agentic"], **v_fp}
    cfg_spec = {"id": "POS-CFG", "expected_class": "config_change"}
    v_cfg = adjudicate_live_scenario(cfg_spec, cfg_fp_out, fresh)
    rec_cfg = {"scenario_id": "POS-CFG", "expected_class": "config_change", "durable_agentic": cfg_fp_out["durable_agentic"], **v_cfg}

    summary = summarize_qualification(
        app_pin={"application": "neg-ctrl"},
        scenario_records=[rec_fp, rec_cfg],
        forecasting_results={},
        perf_summary=perf_stub,
        active_components=[],
        extra_metadata={"min_scenarios_required": 2},
    )
    det = summary["intelligence_dimensions"]["operational_detection"]
    assert det["fp"] == 1 and det["tp"] == 1
    assert "metrics_only_telemetry_ablation_top1" in summary["baseline_comparison"]
    assert "metrics_only_rca_incumbent_top1" not in summary["baseline_comparison"]


def test_agentic_control_plane_explicit_abstention_on_missing_telemetry() -> None:
    """AgenticDefenseControlPlane must explicitly abstain with high uncertainty under missing telemetry."""
    until = datetime(2026, 12, 22, 16, 0, 0, tzinfo=UTC)
    ev = SecurityEventV2(
        version=2, tenant="t-abst", source="met-1", event_id="e1", asset="svc-api",
        kind="metric", observed=until - timedelta(seconds=5),
        action="degradation", outcome="failure", error_rate=1.0,
    )
    res = AgenticDefenseControlPlane().investigate(
        tenant="t-abst", events=[ev], until=until,
        freshness_report={"all_fresh": False, "missing_or_stale_sources": ["logs", "pg"]},
    )
    assert res["abstention"]["abstained"] is True
    assert res["abstention"]["uncertainty_level"] == "high"
    assert res["abstention"]["reason"] == "missing_or_stale_telemetry_sources"
    actions = [r["action_type"] for r in res["recommendations"]]
    assert actions == ["monitoring_continuity_restoration"]
    assert res["effect_authorized"] is False

    # Also verify Airflow & Prometheus strict adjudicators reject non-abstaining agent results
    prom_v = adjudicate_prometheus_scenario(
        {"expected_class": "abstain_missing_telemetry"},
        {"category_counts": {}, "reports": [], "rca": {"ranked": []}, "incident_correlation": {"incidents": []}},
        {"all_fresh": False, "missing_or_stale_sources": ["prom-api", "prom-logs"]},
        agentic_result={"abstention": {"abstained": False, "uncertainty_level": "low"}, "recommendations": []},
    )
    assert prom_v["passed"] is False

    af_v = adjudicate_scenario_strict(
        {"expected_class": "abstain_missing_telemetry", "expected_missing": ["af-pg", "af-logs"]},
        {"category_counts": {}, "reports": [], "rca": {"ranked": []}, "incident_correlation": {"incidents": [], "incident_count": 0}},
        {"all_fresh": False, "missing_or_stale_sources": ["af-pg", "af-logs"]},
        agentic_result={"abstention": {"abstained": False, "uncertainty_level": "low"}, "recommendations": []},
    )
    assert af_v["passed"] is False


@pytest.mark.asyncio
async def test_checkpoint_crash_before_commit_replays_and_resumes_durable_investigation_idempotently(tmp_path: Path) -> None:
    """Section 3: Interruption after durable investigation and before checkpoint commit never loses events or duplicates audits."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'ckpt_recovery.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    until = datetime(2026, 12, 22, 16, 10, 0, tzinfo=UTC)
    tenant = "t-ckpt"
    edges = [["svc-api", "svc-db"]]
    graph = {"edges": edges, "expected_pin": graph_pin(tenant, {("svc-api", "svc-db")})}
    event_log = [
        (1, SecurityEventV2(
            version=2, tenant=tenant, source="pg", event_id="ev-1", asset="svc-db",
            kind="metric", observed=until - timedelta(seconds=10),
            action="degradation", outcome="failure", error_rate=1.0,
        )),
        (2, SecurityEventV2(
            version=2, tenant=tenant, source="api", event_id="ev-2", asset="svc-api",
            kind="metric", observed=until - timedelta(seconds=9),
            action="degradation", outcome="failure", error_rate=1.0,
        )),
    ]
    committed_seq = 0

    async def _process_once(*, fail_before_commit: bool) -> dict:
        nonlocal committed_seq
        batch = [(seq, ev) for seq, ev in event_log if seq > committed_seq]
        evs = [ev for _, ev in batch]
        cursor = {"last_observed": evs[-1].observed, "last_source": evs[-1].source, "last_event_id": evs[-1].event_id, "last_seq": batch[-1][0], "count": len(evs)} if batch else None
        analysis = analyze(evs, tenant, until, graph=graph)
        async with maker() as s:
            async with s.begin():
                durable = await run_durable_investigation(
                    s, tenant_id=tenant, idempotency_key="batch-seq-1-2",
                    events=evs, until=until, graph=graph,
                    freshness_report={"all_fresh": True, "missing_or_stale_sources": []},
                )
        if fail_before_commit:
            raise RuntimeError("simulated_worker_crash_before_checkpoint_commit")
        if cursor is not None:
            committed_seq = cursor["last_seq"]
        return {"analysis": analysis, "durable": durable, "events_read": len(evs)}

    # Attempt 1 crashes AFTER durable PG/SQLite investigation committed but BEFORE checkpoint commit
    with pytest.raises(RuntimeError, match="simulated_worker_crash_before_checkpoint_commit"):
        await _process_once(fail_before_commit=True)
    assert committed_seq == 0  # Checkpoint did NOT advance!

    # Attempt 2 (restart) replays exact uncommitted events, resumes idempotently, and commits checkpoint
    recovered = await _process_once(fail_before_commit=False)
    assert recovered["events_read"] == 2
    assert committed_seq == 2
    assert recovered["analysis"]["rca"]["ranked"][0]["service"] == "svc-db"

    async with maker() as s_chk:
        audit = await verify_durable_audit_chain(
            s_chk, tenant_id=tenant, investigation_id=UUID(recovered["durable"]["investigation_id"]),
        )
        assert audit["audit_chain_valid"] is True
        assert audit["entries_verified"] == 12  # Zero duplicate audit rows across restart replay!

    # Attempt 3 sees 0 remaining uncommitted events
    remaining = [(seq, ev) for seq, ev in event_log if seq > committed_seq]
    assert remaining == []
    await engine.dispose()


def test_causal_forecasting_reports_honest_sample_counts_and_never_peeks_at_eval_tail() -> None:
    """Section 2: Seasonality detection & model selection must use causal prefix only with honest sample counts."""
    base_prefix = [10.0 + 2.0 * (i % 6) for i in range(32)]
    tail_a = [10.0 + 2.0 * (i % 6) for i in range(16)]
    tail_b = [95.0 if i % 2 == 0 else 1.0 for i in range(16)]

    fc_a = forecast_series(base_prefix + tail_a, step_seconds=5, horizons=(1, 3))
    fc_b = forecast_series(base_prefix + tail_b, step_seconds=5, horizons=(1, 3))

    assert fc_a["state"] == "empirical" and fc_b["state"] == "empirical"
    # Mutating the future evaluation tail MUST NOT change causal seasonality detection or model selection!
    assert fc_a["detected_seasonal_period"] == fc_b["detected_seasonal_period"]
    assert fc_a["selected_method"] == fc_b["selected_method"]
    h1 = fc_a["horizons"]["5s"]
    assert h1["causal_evaluation"] is True
    assert h1["backtest_origins_total"] > 0
    assert h1["selection_samples"] > 0
    assert h1["causal_eval_samples"] > 0
    assert h1["selection_samples"] + h1["causal_eval_samples"] == h1["backtest_origins_total"]
    # Keep AIRFLOW_EDGES reference valid
    assert len(AIRFLOW_EDGES) >= 2
