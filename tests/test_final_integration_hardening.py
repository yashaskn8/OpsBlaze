"""Final Production Integration & Hardening regression tests."""

from __future__ import annotations

import numpy as np
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend import plans
from backend.adapters.conformance import execute_suite
from backend.investigator.baseline import inspect
from backend.investigator.causal_engine import analyze_operational_evidence
from backend.investigator.runtime_causal import build_runtime_enrichment_summary
from backend.models import Base, Incident, IncidentPlan, ResourceEpoch, ResourceReservation, SimulatorTarget
from backend.schemas import IncidentCreate
from backend.services import admit_incident


@pytest.mark.asyncio
async def test_version_drift_at_reservation_releases_unused_lease(monkeypatch) -> None:
    """TOCTOU target version drift must return NEEDS_REVIEW and free the lease."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        tenant = "t-drift-fix"
        async with sessions.begin() as s:
            s.add(SimulatorTarget(tenant_id=tenant, target_id="checkout", version=1, healthy=False, last_fence=0))
            s.add(ResourceEpoch(tenant_id=tenant, target_id="checkout", latest_fence=0, version_seen=1))
        assert (await execute_suite(sessions)).state == "LAB_PASS"
        async with sessions() as s:
            inc = await admit_incident(s, tenant, "k-drift", IncidentCreate(target_id="checkout"), created_by="op1")
        assert await inspect(sessions, tenant, inc.id) == "SIMULATOR_REVIEW_REQUIRED"
        async with sessions.begin() as s:
            inc_row = await s.get(Incident, inc.id)
            assert inc_row is not None
            inc_row.status_projection = "AWAITING_APPROVAL"
            plan = await s.scalar(select(IncidentPlan).where(IncidentPlan.incident_id == inc.id))
            assert plan is not None
            plan_id = plan.id
        async with sessions() as s:
            await plans.decide_plan(
                s, tenant, plan_id, 1, "APPROVE", decided_by="rev1", reason="reviewed and approved"
            )

        orig_reserve = plans.reserve_simulator_target

        async def drifting_reserve(sess, tid, target_id, inc_id, digest):
            async with sess.begin() as s:
                target = await s.get(SimulatorTarget, (tid, target_id))
                assert target is not None
                target.version += 1
            return await orig_reserve(sess, tid, target_id, inc_id, digest)

        monkeypatch.setattr(plans, "reserve_simulator_target", drifting_reserve)
        outcome = await plans.execute_approved_simulator_plan(sessions, tenant, inc.id, plan_id)
        assert outcome == "NEEDS_REVIEW"
        async with sessions() as s:
            rr = await s.get(ResourceReservation, (tenant, "checkout"))
            assert rr is not None and rr.state == "RELEASED"
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    "bad_inputs",
    [
        "not-a-dict",
        {
            "fit": [[0.0, 0.0]],
            "calibration": np.zeros((20, 4, 2)),
            "observed": np.zeros((4, 2)),
            "edges": [],
        },
        {
            "fit": np.zeros((40, 2)),
            "calibration": np.zeros((20, 4, 2)),
            "observed": np.zeros((4, 2)),
            "edges": [],
            "alpha": "0.05",
        },
        {
            "fit": np.zeros((40, 2)),
            "calibration": np.zeros((20, 4, 2)),
            "observed": np.zeros((4, 2)),
            "edges": [],
            "alpha": True,
        },
        {
            "fit": np.zeros((40, 2)),
            "calibration": np.zeros((20, 4, 2)),
            "observed": np.zeros((4, 2)),
            "edges": [],
            "alpha": float("nan"),
        },
    ],
)
def test_runtime_enrichment_isolates_malformed_scm_inputs(bad_inputs) -> None:
    rep = analyze_operational_evidence([])
    out = build_runtime_enrichment_summary(
        rep, tenant_id="t", incident_id="i", scm_mode="bma_conformal", scm_inputs=bad_inputs,
    )
    assert out["auto_execute"] is False
    assert out["promotion_eligible"] is False
    assert out["scm_diagnostics"]["status"] == "FALLBACK_ERROR"
