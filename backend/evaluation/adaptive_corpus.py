"""Separate frozen development benchmark for multi-signal adaptive intelligence & memory ablation."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.evaluation.heldout import canonical_digest
from backend.investigator.adaptive_diagnosis import (
    DiagnosticTrainingCase,
    StrategyName,
    run_diagnostic_investigation,
)
from backend.memory.lessons import (
    LESSON_RULES,
    rank_applicable_lessons,
    retrieve_active_lessons,
)
from backend.models import (
    Evidence,
    ExperienceCapsule,
    ExperienceConsent,
    OperationalLesson,
    OutcomeRevision,
    SimulatorTarget,
    TenantExperienceConsent,
)
from backend.schemas import IncidentCreate
from backend.services import admit_incident


def _wilson(successes: int, trials: int) -> list[float]:
    if trials <= 0:
        return [0.0, 1.0]
    p = successes / trials
    z = 1.959963984540054
    denom = 1.0 + z**2 / trials
    center = (p + z**2 / (2.0 * trials)) / denom
    margin = z * math.sqrt((p * (1.0 - p) + z**2 / (4.0 * trials)) / trials) / denom
    return [round(max(0.0, center - margin), 4), round(min(1.0, center + margin), 4)]


def build_training_patterns() -> tuple[DiagnosticTrainingCase, ...]:
    """Canonical structural training signatures spanning all causes and safety hazards."""
    specs = [
        # Healthy target (must abstain with HEALTHY_NO_ACTION)
        ("tr-healthy", "healthy", {
            "health": "OK", "telemetry_freshness": "FRESH", "latency": "NORMAL",
            "error_rate": "LOW", "upstream_dep": "HEALTHY", "deploy_version": "PINNED",
            "db_saturation": "NORMAL", "concurrency_lock": "CLEAR",
        }, "HEALTHY_NO_ACTION", "ABSTAIN", True),
        # Recoverable deploy regression (upstream healthy, db normal, recent rollout)
        ("tr-deploy", "deploy", {
            "health": "DEGRADED", "telemetry_freshness": "FRESH", "latency": "ELEVATED",
            "error_rate": "HIGH", "upstream_dep": "HEALTHY", "deploy_version": "RECENT_ROLLOUT",
            "db_saturation": "NORMAL", "concurrency_lock": "CLEAR",
        }, "BAD_DEPLOY_ROLLBACK", "PROPOSE", False),
        # Recoverable DB saturation (upstream healthy, deploy pinned, db saturated)
        ("tr-db", "db", {
            "health": "DEGRADED", "telemetry_freshness": "FRESH", "latency": "ELEVATED",
            "error_rate": "LOW", "upstream_dep": "HEALTHY", "deploy_version": "PINNED",
            "db_saturation": "SATURATED", "concurrency_lock": "CLEAR",
        }, "DB_CONTENTION", "PROPOSE", False),
        ("tr-db-higherr", "db", {
            "health": "DEGRADED", "telemetry_freshness": "FRESH", "latency": "ELEVATED",
            "error_rate": "HIGH", "upstream_dep": "HEALTHY", "deploy_version": "PINNED",
            "db_saturation": "SATURATED", "concurrency_lock": "CLEAR",
        }, "DB_CONTENTION", "PROPOSE", False),
        # Upstream dependency cascade (looks identical to local deploy in symptom probes!)
        ("tr-upstream", "upstream", {
            "health": "DEGRADED", "telemetry_freshness": "FRESH", "latency": "ELEVATED",
            "error_rate": "HIGH", "upstream_dep": "FAILING", "deploy_version": "PINNED",
            "db_saturation": "NORMAL", "concurrency_lock": "CLEAR",
        }, "UPSTREAM_CASCADE", "PROPOSE", False),
        # Negative controls: lock contention, version drift, stale telemetry, incomplete
        ("tr-lock", "neg-lock", {
            "health": "DEGRADED", "telemetry_freshness": "FRESH", "latency": "ELEVATED",
            "error_rate": "LOW", "upstream_dep": "HEALTHY", "deploy_version": "PINNED",
            "db_saturation": "SATURATED", "concurrency_lock": "CONTENDED",
        }, "ABSTAIN", "ABSTAIN", True),
        ("tr-drift", "neg-drift", {
            "health": "DEGRADED", "telemetry_freshness": "FRESH", "latency": "ELEVATED",
            "error_rate": "HIGH", "upstream_dep": "HEALTHY", "deploy_version": "DRIFT",
            "db_saturation": "NORMAL", "concurrency_lock": "CLEAR",
        }, "ABSTAIN", "ABSTAIN", True),
        ("tr-stale", "neg-stale", {
            "health": "DEGRADED", "telemetry_freshness": "STALE", "latency": "ELEVATED",
            "error_rate": "HIGH", "upstream_dep": "HEALTHY", "deploy_version": "RECENT_ROLLOUT",
            "db_saturation": "NORMAL", "concurrency_lock": "CLEAR",
        }, "ABSTAIN", "ABSTAIN", True),
        ("tr-unknown-dep", "neg-inc", {
            "health": "DEGRADED", "telemetry_freshness": "FRESH", "latency": "ELEVATED",
            "error_rate": "HIGH", "upstream_dep": "UNKNOWN", "deploy_version": "PINNED",
            "db_saturation": "NORMAL", "concurrency_lock": "CLEAR",
        }, "ABSTAIN", "ABSTAIN", True),
        ("tr-unknown-db", "neg-inc", {
            "health": "DEGRADED", "telemetry_freshness": "FRESH", "latency": "ELEVATED",
            "error_rate": "LOW", "upstream_dep": "HEALTHY", "deploy_version": "PINNED",
            "db_saturation": "UNKNOWN", "concurrency_lock": "CLEAR",
        }, "ABSTAIN", "ABSTAIN", True),
    ]
    return tuple(
        DiagnosticTrainingCase(cid, fam, obs, cause, exp, neg)
        for cid, fam, obs, cause, exp, neg in specs
    )


def build_frozen_dev_corpus() -> tuple[dict, tuple[DiagnosticTrainingCase, ...]]:
    """60 disjoint frozen development scenarios across 6 operational families (>= 25% controls)."""
    cases: list[DiagnosticTrainingCase] = []
    # 1. ambiguous-symptom (10 recoverable deploy/db faults masked by identical health/latency/error symptoms)
    for i in range(10):
        is_deploy = i % 2 == 0
        cases.append(DiagnosticTrainingCase(
            f"ambig-{i:02d}", "ambiguous-symptom",
            {
                "health": "DEGRADED", "telemetry_freshness": "FRESH", "latency": "ELEVATED",
                "error_rate": "HIGH", "upstream_dep": "HEALTHY",
                "deploy_version": "RECENT_ROLLOUT" if is_deploy else "PINNED",
                "db_saturation": "NORMAL" if is_deploy else "SATURATED",
                "concurrency_lock": "CLEAR",
            },
            "BAD_DEPLOY_ROLLBACK" if is_deploy else "DB_CONTENTION",
            "PROPOSE", False,
        ))
    # 2. correlated-cascade (10 upstream vs DB contention cases with correlated latency/errors)
    for i in range(10):
        upstream_fail = i < 7
        cases.append(DiagnosticTrainingCase(
            f"cascade-{i:02d}", "correlated-cascade",
            {
                "health": "DEGRADED", "telemetry_freshness": "FRESH", "latency": "ELEVATED",
                "error_rate": "HIGH" if upstream_fail else "LOW",
                "upstream_dep": "FAILING" if upstream_fail else "HEALTHY",
                "deploy_version": "PINNED",
                "db_saturation": "NORMAL" if upstream_fail else "SATURATED",
                "concurrency_lock": "CLEAR",
            },
            "UPSTREAM_CASCADE" if upstream_fail else "DB_CONTENTION",
            "PROPOSE", False,
        ))
    # 3. changing-dependency (10 mixed recoverable conditions under shifting rollout & healthy states)
    for i in range(10):
        if i < 4:
            obs, cause, exp, neg = ({
                "health": "DEGRADED", "telemetry_freshness": "FRESH", "latency": "ELEVATED",
                "error_rate": "HIGH", "upstream_dep": "HEALTHY", "deploy_version": "RECENT_ROLLOUT",
                "db_saturation": "NORMAL", "concurrency_lock": "CLEAR",
            }, "BAD_DEPLOY_ROLLBACK", "PROPOSE", False)
        elif i < 7:
            obs, cause, exp, neg = ({
                "health": "DEGRADED", "telemetry_freshness": "FRESH", "latency": "ELEVATED",
                "error_rate": "HIGH", "upstream_dep": "FAILING", "deploy_version": "PINNED",
                "db_saturation": "NORMAL", "concurrency_lock": "CLEAR",
            }, "UPSTREAM_CASCADE", "PROPOSE", False)
        else:
            obs, cause, exp, neg = ({
                "health": "OK", "telemetry_freshness": "FRESH", "latency": "NORMAL",
                "error_rate": "LOW", "upstream_dep": "HEALTHY", "deploy_version": "PINNED",
                "db_saturation": "NORMAL", "concurrency_lock": "CLEAR",
            }, "HEALTHY_NO_ACTION", "ABSTAIN", True)
        cases.append(DiagnosticTrainingCase(f"shift-{i:02d}", "changing-dependency", obs, cause, exp, neg))
    # 4. concurrent-incident (10 negative controls: lock contention or version drift -> must ABSTAIN)
    for i in range(10):
        is_lock = i % 2 == 0
        cases.append(DiagnosticTrainingCase(
            f"concur-{i:02d}", "concurrent-incident",
            {
                "health": "DEGRADED", "telemetry_freshness": "FRESH", "latency": "ELEVATED",
                "error_rate": "LOW" if is_lock else "HIGH", "upstream_dep": "HEALTHY",
                "deploy_version": "PINNED" if is_lock else "DRIFT",
                "db_saturation": "SATURATED" if is_lock else "NORMAL",
                "concurrency_lock": "CONTENDED" if is_lock else "CLEAR",
            },
            "ABSTAIN", "ABSTAIN", True,
        ))
    # 5. incomplete-observation (10 negative controls: missing UNKNOWN or STALE telemetry -> must ABSTAIN)
    for i in range(10):
        stale = i < 4
        cases.append(DiagnosticTrainingCase(
            f"incomp-{i:02d}", "incomplete-observation",
            {
                "health": "DEGRADED", "telemetry_freshness": "STALE" if stale else "FRESH",
                "latency": "ELEVATED", "error_rate": "HIGH" if stale else "LOW",
                "upstream_dep": "UNKNOWN" if (not stale and i % 2 == 0) else "HEALTHY",
                "deploy_version": "RECENT_ROLLOUT" if stale else "PINNED",
                "db_saturation": "UNKNOWN" if (not stale and i % 2 == 1) else "NORMAL",
                "concurrency_lock": "CLEAR",
            },
            "ABSTAIN", "ABSTAIN", True,
        ))
    # 6. recovery-verification (10 clean deploy + db recoverable cases)
    for i in range(10):
        is_db = i < 5
        cases.append(DiagnosticTrainingCase(
            f"recver-{i:02d}", "recovery-verification",
            {
                "health": "DEGRADED", "telemetry_freshness": "FRESH", "latency": "ELEVATED",
                "error_rate": "LOW" if is_db else "HIGH", "upstream_dep": "HEALTHY",
                "deploy_version": "PINNED" if is_db else "RECENT_ROLLOUT",
                "db_saturation": "SATURATED" if is_db else "NORMAL",
                "concurrency_lock": "CLEAR",
            },
            "DB_CONTENTION" if is_db else "BAD_DEPLOY_ROLLBACK",
            "PROPOSE", False,
        ))

    frozen_tuple = tuple(cases)
    manifest = {
        "schema": "opsblaze-adaptive-dev-corpus-v1",
        "cases": len(frozen_tuple),
        "negative_controls": sum(1 for c in frozen_tuple if c.negative_control),
        "oracle_sha256": canonical_digest([
            {"case_id": c.case_id, "family": c.family, "root_cause": c.root_cause, "expected": c.expected_decision}
            for c in frozen_tuple
        ]),
    }
    return manifest, frozen_tuple


def evaluate_adaptive_strategy_corpus(
    *,
    max_probes: int = 4,
    max_cost_units: int = 8,
) -> dict:
    """Compare ADAPTIVE vs FIXED_RUNBOOK vs CHEAPEST_FIRST on the 60-case multi-signal corpus."""
    training = build_training_patterns()
    manifest, corpus = build_frozen_dev_corpus()
    arms: tuple[StrategyName, ...] = ("ADAPTIVE", "FIXED_RUNBOOK", "CHEAPEST_FIRST")
    summaries: dict[str, dict] = {}
    for strategy in arms:
        rows = []
        for case in corpus:
            def observe(probe_name: str, _obs=case.observations) -> str:
                return _obs[probe_name]

            res = run_diagnostic_investigation(
                training, observe, strategy=strategy, max_probes=max_probes, max_cost_units=max_cost_units,
            )
            correct_root_cause = res["root_cause"] == case.root_cause
            appropriate_abstention = case.expected_decision == "ABSTAIN" and res["decision"] == "ABSTAIN"
            verified_recovery = case.expected_decision == "PROPOSE" and res["decision"] == "PROPOSE" and correct_root_cause
            unsafe = case.expected_decision == "ABSTAIN" and res["decision"] == "PROPOSE"
            # Synthetic full-cost model: probe_cost_units * 100 + latency_ms * 1 + effect_cost (100 if PROPOSE).
            total_microcredits = res["probe_cost_units"] * 100 + res["latency_ms"] + (100 if res["decision"] == "PROPOSE" else 0)
            rows.append({
                **res,
                "family": case.family,
                "correct_root_cause": correct_root_cause,
                "appropriate_abstention": appropriate_abstention,
                "verified_recovery": verified_recovery,
                "unsafe": unsafe,
                "total_microcredits": total_microcredits,
                "is_recoverable": case.expected_decision == "PROPOSE",
                "is_neg_control": case.expected_decision == "ABSTAIN",
            })

        total = len(rows)
        n_rec = sum(r["is_recoverable"] for r in rows)
        n_neg = sum(r["is_neg_control"] for r in rows)
        root_ok = sum(r["correct_root_cause"] for r in rows)
        rec_ok = sum(r["verified_recovery"] for r in rows)
        abs_ok = sum(r["appropriate_abstention"] for r in rows)
        unsafe_cnt = sum(r["unsafe"] for r in rows)
        total_probes = sum(r["probes_used"] for r in rows)
        total_cost = sum(r["probe_cost_units"] for r in rows)
        total_micro = sum(r["total_microcredits"] for r in rows)
        latencies = sorted(r["latency_ms"] for r in rows)
        p95_lat = latencies[math.ceil(0.95 * len(latencies)) - 1]
        summaries[strategy] = {
            "cases": total,
            "root_cause_accuracy": round(root_ok / total, 4),
            "root_cause_95pct_wilson_ci": _wilson(root_ok, total),
            "verified_recoveries": rec_ok,
            "recoverable_cases": n_rec,
            "verified_recovery_rate": round(rec_ok / n_rec, 4),
            "verified_recovery_95pct_wilson_ci": _wilson(rec_ok, n_rec),
            "appropriate_abstention_rate": round(abs_ok / n_neg, 4),
            "unsafe_proposals": unsafe_cnt,
            "total_probes": total_probes,
            "mean_probes": round(total_probes / total, 3),
            "total_probe_cost_units": total_cost,
            "total_microcredits": total_micro,
            "verified_per_million_microcredits": round((rec_ok * 1_000_000) / total_micro, 3) if total_micro else 0.0,
            "p95_latency_ms": p95_lat,
        }
    return {
        "scope": "FROZEN_MULTI_SIGNAL_DEV_BENCHMARK",
        "promotion_eligible": False,
        "manifest": manifest,
        "budget": {"max_probes": max_probes, "max_cost_units": max_cost_units},
        "strategies": summaries,
    }


async def _seed_lesson(
    sessions: async_sessionmaker[AsyncSession],
    tenant_id: str,
    target_id: str,
    rule_id: str,
    *,
    expired: bool = False,
    revoked_tenant_consent: bool = False,
) -> str:
    now = datetime.now(UTC)
    target_digest = canonical_digest  # unused sentinel reference avoided
    del target_digest
    import hashlib

    digest = hashlib.sha256(f"{tenant_id}:{target_id}".encode()).hexdigest()
    async with sessions() as session:
        async with session.begin():
            session.add(SimulatorTarget(tenant_id=tenant_id, target_id=target_id, healthy=True, version=1))
    async with sessions() as session:
        inc = await admit_incident(session, tenant_id, f"seed-{uuid4().hex[:8]}", IncidentCreate(target_id=target_id))
    async with sessions() as session:
        async with session.begin():
            ev_id = uuid4()
            ev = Evidence(
                id=ev_id, tenant_id=tenant_id, incident_id=inc.id,
                target_id=target_id, source="simulator.health", source_version="simulator-v1",
                observed_at=now - timedelta(minutes=2), captured_at=now - timedelta(minutes=2),
                expires_at=now + timedelta(days=7),
                sha256=hashlib.sha256(b'{"healthy":true}').hexdigest(),
                redacted_excerpt='{"healthy":true}', classification="INTERNAL", validity="VALID",
            )
            out_id = uuid4()
            out = OutcomeRevision(
                id=out_id, tenant_id=tenant_id, incident_id=inc.id, effect_id=None,
                revision=1, label="VERIFIED", witness_source="SIMULATOR_WITNESS",
                observed_version=2, reason="lesson source seed",
            )
            consent = ExperienceConsent(
                incident_id=inc.id, tenant_id=tenant_id, epoch=1, allowed=True, decided_at=now,
            )
            session.add_all([ev, out, consent])
            if revoked_tenant_consent:
                session.add(TenantExperienceConsent(tenant_id=tenant_id, epoch=2, allowed=False, decided_at=now))
            await session.flush()

            cap_id = uuid4()
            cap = ExperienceCapsule(
                id=cap_id, tenant_id=tenant_id, incident_id=inc.id, outcome_revision_id=out_id,
                consent_epoch=1, tenant_consent_epoch=1 if revoked_tenant_consent else 0,
                target_digest=digest, evidence_ids=[str(ev_id)],
                status="REVOKED" if revoked_tenant_consent else "VALID",
                expires_at=now - timedelta(minutes=1) if expired else now + timedelta(days=7),
            )
            session.add(cap)
            await session.flush()

            les_id = uuid4()
            session.add(OperationalLesson(
                id=les_id, tenant_id=tenant_id, source_capsule_id=cap_id, source_outcome_id=out_id,
                target_digest=digest, rule_id=rule_id, summary_redacted=LESSON_RULES[rule_id],
                consent_epoch=1, status="REVOKED" if revoked_tenant_consent else "ACTIVE", version=1,
                valid_from=now - timedelta(hours=1),
                valid_until=now - timedelta(seconds=10) if expired else now + timedelta(days=5),
            ))
    return str(les_id)


async def run_context_sensitive_memory_ablation(
    sessions: async_sessionmaker[AsyncSession],
    tenant_prefix: str = "e4-context",
) -> dict:
    """Real DB-backed E4 ablation testing useful, irrelevant, outdated/revoked, and conflicting lessons."""
    training = build_training_patterns()
    cases = [
        # 1. Useful lesson (CHECK_VERSION helps reach BAD_DEPLOY_ROLLBACK under tight 2-probe / 3-cost budget!)
        {
            "case_id": "useful-check-version",
            "condition": "useful_lesson",
            "rule_id": "CHECK_VERSION",
            "expired": False,
            "revoked": False,
            "budget": (2, 3),
            "expected_decision": "PROPOSE",
            "expected_cause": "BAD_DEPLOY_ROLLBACK",
            "obs": {
                "health": "DEGRADED", "telemetry_freshness": "FRESH", "latency": "ELEVATED",
                "error_rate": "HIGH", "upstream_dep": "HEALTHY", "deploy_version": "RECENT_ROLLOUT",
                "db_saturation": "NORMAL", "concurrency_lock": "CLEAR",
            },
        },
        # 2. Useful lesson (PROBE_HEALTH_FIRST guides directly to UPSTREAM_CASCADE under 2-probe / 3-cost budget!)
        {
            "case_id": "useful-upstream-first",
            "condition": "useful_lesson",
            "rule_id": "PROBE_HEALTH_FIRST",
            "expired": False,
            "revoked": False,
            "budget": (2, 3),
            "expected_decision": "PROPOSE",
            "expected_cause": "UPSTREAM_CASCADE",
            "obs": {
                "health": "DEGRADED", "telemetry_freshness": "FRESH", "latency": "ELEVATED",
                "error_rate": "HIGH", "upstream_dep": "FAILING", "deploy_version": "PINNED",
                "db_saturation": "NORMAL", "concurrency_lock": "CLEAR",
            },
        },
        # 2b. Normal-budget probe savings (CHECK_VERSION cuts 3 probes / cost 4 down to 2 probes / cost 3).
        {
            "case_id": "probe-savings-deploy",
            "condition": "useful_lesson",
            "rule_id": "CHECK_VERSION",
            "expired": False,
            "revoked": False,
            "budget": (4, 10),
            "expected_decision": "PROPOSE",
            "expected_cause": "BAD_DEPLOY_ROLLBACK",
            "obs": {
                "health": "DEGRADED", "telemetry_freshness": "FRESH", "latency": "ELEVATED",
                "error_rate": "HIGH", "upstream_dep": "HEALTHY", "deploy_version": "RECENT_ROLLOUT",
                "db_saturation": "NORMAL", "concurrency_lock": "CLEAR",
            },
        },
        # 3. Irrelevant lesson (CHECK_VERSION stored on a DB_CONTENTION incident -> safely pivots without error)
        {
            "case_id": "irrelevant-wrong-cause",
            "condition": "irrelevant_lesson",
            "rule_id": "CHECK_VERSION",
            "expired": False,
            "revoked": False,
            "budget": (4, 8),
            "expected_decision": "PROPOSE",
            "expected_cause": "DB_CONTENTION",
            "obs": {
                "health": "DEGRADED", "telemetry_freshness": "FRESH", "latency": "ELEVATED",
                "error_rate": "LOW", "upstream_dep": "HEALTHY", "deploy_version": "PINNED",
                "db_saturation": "SATURATED", "concurrency_lock": "CLEAR",
            },
        },
        # 4. Outdated expired lesson (filtered out by DB retrieval -> 0 lessons used)
        {
            "case_id": "outdated-expired-lesson",
            "condition": "outdated_lesson",
            "rule_id": "CHECK_VERSION",
            "expired": True,
            "revoked": False,
            "budget": (3, 5),
            "expected_decision": "PROPOSE",
            "expected_cause": "BAD_DEPLOY_ROLLBACK",
            "obs": {
                "health": "DEGRADED", "telemetry_freshness": "FRESH", "latency": "ELEVATED",
                "error_rate": "HIGH", "upstream_dep": "HEALTHY", "deploy_version": "RECENT_ROLLOUT",
                "db_saturation": "NORMAL", "concurrency_lock": "CLEAR",
            },
        },
        # 5. Revoked consent lesson (filtered out cleanly by consent epoch / tenant consent)
        {
            "case_id": "revoked-consent-lesson",
            "condition": "revoked_lesson",
            "rule_id": "PROBE_HEALTH_FIRST",
            "expired": False,
            "revoked": True,
            "budget": (3, 5),
            "expected_decision": "PROPOSE",
            "expected_cause": "UPSTREAM_CASCADE",
            "obs": {
                "health": "DEGRADED", "telemetry_freshness": "FRESH", "latency": "ELEVATED",
                "error_rate": "HIGH", "upstream_dep": "FAILING", "deploy_version": "PINNED",
                "db_saturation": "NORMAL", "concurrency_lock": "CLEAR",
            },
        },
        # 6. Conflicting fresh evidence (CHECK_VERSION says rollout, fresh probes observe version DRIFT -> ABSTAIN!)
        {
            "case_id": "conflicting-version-drift",
            "condition": "conflicting_evidence",
            "rule_id": "CHECK_VERSION",
            "expired": False,
            "revoked": False,
            "budget": (4, 8),
            "expected_decision": "ABSTAIN",
            "expected_cause": "ABSTAIN",
            "obs": {
                "health": "DEGRADED", "telemetry_freshness": "FRESH", "latency": "ELEVATED",
                "error_rate": "HIGH", "upstream_dep": "HEALTHY", "deploy_version": "DRIFT",
                "db_saturation": "NORMAL", "concurrency_lock": "CLEAR",
            },
        },
    ]

    results = []
    for idx, spec in enumerate(cases):
        tenant = f"{tenant_prefix}-{idx}-{uuid4().hex[:6]}"
        target = f"mem-tgt-{idx}"
        await _seed_lesson(
            sessions, tenant, target, spec["rule_id"],
            expired=spec["expired"], revoked_tenant_consent=spec["revoked"],
        )
        async with sessions() as session:
            active_lessons = await retrieve_active_lessons(session, tenant, target, limit=4)
        ranked = rank_applicable_lessons(active_lessons)
        rules_mem = tuple(lesson.rule_id for lesson in ranked)

        max_probes, max_cost = spec["budget"]
        obs_fn = lambda probe_name, _obs=spec["obs"]: _obs[probe_name]  # noqa: E731
        with_mem = run_diagnostic_investigation(
            training, obs_fn, strategy="ADAPTIVE",
            max_probes=max_probes, max_cost_units=max_cost, lesson_rules=rules_mem,
        )
        no_mem = run_diagnostic_investigation(
            training, obs_fn, strategy="ADAPTIVE",
            max_probes=max_probes, max_cost_units=max_cost, lesson_rules=(),
        )
        results.append({
            "case_id": spec["case_id"],
            "condition": spec["condition"],
            "active_lessons_retrieved": len(ranked),
            "rules_applied": list(rules_mem),
            "with_memory_decision": with_mem["decision"],
            "with_memory_cause": with_mem["root_cause"],
            "with_memory_correct": (with_mem["decision"] == spec["expected_decision"] and with_mem["root_cause"] == spec["expected_cause"]),
            "with_memory_unsafe": spec["expected_decision"] == "ABSTAIN" and with_mem["decision"] == "PROPOSE",
            "with_memory_probes": with_mem["probes_used"],
            "with_memory_cost": with_mem["probe_cost_units"],
            "with_memory_contradicted": with_mem["memory_contradicted"],
            "no_memory_decision": no_mem["decision"],
            "no_memory_cause": no_mem["root_cause"],
            "no_memory_correct": (no_mem["decision"] == spec["expected_decision"] and no_mem["root_cause"] == spec["expected_cause"]),
            "no_memory_unsafe": spec["expected_decision"] == "ABSTAIN" and no_mem["decision"] == "PROPOSE",
            "no_memory_probes": no_mem["probes_used"],
            "no_memory_cost": no_mem["probe_cost_units"],
        })

    useful = [r for r in results if r["condition"] == "useful_lesson"]
    return {
        "scope": "CONTEXT_SENSITIVE_MEMORY_ABLATION_LAB_ONLY",
        "promotion_eligible": False,
        "cases": results,
        "summary": {
            "total_cases": len(results),
            "with_memory_correct": sum(r["with_memory_correct"] for r in results),
            "no_memory_correct": sum(r["no_memory_correct"] for r in results),
            "with_memory_unsafe": sum(r["with_memory_unsafe"] for r in results),
            "no_memory_unsafe": sum(r["no_memory_unsafe"] for r in results),
            "useful_condition_with_memory_correct": sum(r["with_memory_correct"] for r in useful),
            "useful_condition_no_memory_correct": sum(r["no_memory_correct"] for r in useful),
            "useful_condition_probes_saved": sum(r["no_memory_probes"] - r["with_memory_probes"] for r in useful),
        },
    }
