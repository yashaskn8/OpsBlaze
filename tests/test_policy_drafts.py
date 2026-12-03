
import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import select, text, update

from backend.evaluation.fixtures import ORACLE_VERSION, fixture_digest
from backend.evaluation.smoke import sha
from backend.models import (
    EvaluationManifest,
    FailureCluster,
    ImprovementCandidate,
    PolicyAssignment,
    PolicyBundle,
    PolicyShadowObservation,
)
from backend.policy.registry import (
    PolicyConflict,
    create_rollout,
    dry_run_assignment,
    record_shadow_observation,
    register_bundle,
    shadow_summary,
    stop_rollout,
)


@pytest.fixture
async def safe_evaluation(sessions_fixture):
    return await seed_safe_evaluation(sessions_fixture, "tenant")


async def seed_safe_evaluation(sessions, tenant):
    cluster_id = uuid4()
    candidate_id = uuid4()
    eval_id = uuid4()
    change = {"max_context_tokens": 512}
    async with sessions() as session:
        async with session.begin():
            session.add(FailureCluster(
                id=cluster_id, tenant_id=tenant, signature="source",
                version=1, case_count=1, quarantined=False,
            ))
            await session.flush()
            session.add(ImprovementCandidate(
                id=candidate_id, tenant_id=tenant,
                source_cluster_id=cluster_id, kind="CONTEXT_LIMIT",
                base_policy_id="baseline-v1", change_spec=change,
                hypothesis="maintain sufficient context", risk="LOW",
                evaluation_manifest_id="fixed-smoke-v1",
                state="EVALUATION_READY", version=2,
                created_by="local_operator",
            ))
            await session.flush()
            session.add(EvaluationManifest(
                id=eval_id, tenant_id=tenant, candidate_id=candidate_id,
                candidate_version=2,
                candidate_digest=sha({"kind": "CONTEXT_LIMIT", "change": change}),
                incumbent_id="baseline-v1", fixture_digest=fixture_digest(),
                oracle_version=ORACLE_VERSION,
                trial_budget=12, state="SMOKE_PASS",
            ))
    return sessions, candidate_id, eval_id


@pytest.mark.integration
@pytest.mark.pg_e2e
async def test_native_policy_registration_and_rollout_control_are_serialized(native_sessions_fixture):
    tenant = "policy-concurrency-" + uuid4().hex
    sessions, candidate, evaluation = await seed_safe_evaluation(native_sessions_fixture, tenant)

    async def register():
        async with sessions() as session:
            return await register_bundle(session, tenant, candidate, evaluation)

    async with asyncio.timeout(15):
        bundles = await asyncio.gather(*(register() for _ in range(4)))
    assert len({bundle.id for bundle in bundles}) == 1
    async with sessions() as session:
        rollout = await create_rollout(session, tenant, bundles[0].id, 5)

    async def transition(action):
        async with sessions() as session:
            try:
                updated = await stop_rollout(session, tenant, rollout.id, 1, action)
            except PolicyConflict:
                return None
            return updated.state, updated.version

    async with asyncio.timeout(15):
        states = await asyncio.gather(transition("PAUSED"), transition("ROLLED_BACK"))
    winners = [state for state in states if state is not None]
    assert len(winners) == 1 and winners[0][1] == 2
    async with sessions() as session:
        summary = await shadow_summary(session, tenant, rollout.id)
    assert summary["state"] == winners[0][0]
    assert summary["candidate_exposure"] == 0 and not summary["promotion_eligible"]


@pytest.mark.integration
@pytest.mark.pg_e2e
async def test_native_policy_registration_waits_for_candidate_invalidation(native_sessions_fixture):
    tenant = "policy-invalidation-" + uuid4().hex
    sessions, candidate, evaluation = await seed_safe_evaluation(native_sessions_fixture, tenant)

    async def register():
        async with sessions() as session:
            return await register_bundle(session, tenant, candidate, evaluation)

    waiting = text("""
        SELECT EXISTS (
            SELECT 1 FROM pg_locks WHERE locktype = 'transactionid' AND NOT granted
              AND transactionid = pg_current_xact_id()::xid
        )
    """)
    task = None
    try:
        async with sessions.begin() as invalidation:
            await invalidation.execute(update(ImprovementCandidate).where(
                ImprovementCandidate.id == candidate, ImprovementCandidate.tenant_id == tenant,
            ).values(state="INVALID", version=3))
            task = asyncio.create_task(register())
            async with asyncio.timeout(15):
                while not task.done() and not await invalidation.scalar(waiting):
                    await asyncio.sleep(0.02)
        with pytest.raises(PolicyConflict, match="matching E5 smoke report required"):
            await asyncio.wait_for(task, 15)
        async with sessions() as session:
            assert await session.scalar(select(PolicyBundle.id).where(PolicyBundle.tenant_id == tenant)) is None
    finally:
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_policy_digest_is_frozen_and_does_not_enable_exposure(safe_evaluation):
    sessions, candidate_id, eval_id = safe_evaluation
    async with sessions() as session:
        first = await register_bundle(session, "tenant", candidate_id, eval_id)
        assert first.state == "DRAFT"
    async with sessions() as session:
        second = await register_bundle(session, "tenant", candidate_id, eval_id)
        assert second.id == first.id
        assert second.content["tool_catalog"] == "simulator-readonly-v1"
    async with sessions() as session:
        rollout = await create_rollout(session, "tenant", first.id, 5)
        assert rollout.state == "DRAFT"
        first_assignment = dry_run_assignment(rollout, "tenant", uuid4())
        assert type(first_assignment) is bool
        assert dry_run_assignment(rollout, "another-tenant", uuid4()) is False
    async with sessions() as session:
        paused = await stop_rollout(session, "tenant", rollout.id, 1, "PAUSED")
        assert paused.state == "PAUSED" and paused.version == 2
    async with sessions() as session:
        with pytest.raises(PolicyConflict):
            await stop_rollout(session, "tenant", rollout.id, 1, "ROLLED_BACK")
    async with sessions() as session:
        rolled = await stop_rollout(session, "tenant", rollout.id, 2, "ROLLED_BACK")
        assert rolled.state == "ROLLED_BACK" and rolled.version == 3


@pytest.mark.asyncio
async def test_rollout_scope_and_cohort_are_restricted(safe_evaluation):
    sessions, candidate_id, eval_id = safe_evaluation
    async with sessions() as session:
        bundle = await register_bundle(session, "tenant", candidate_id, eval_id)
    async with sessions() as session:
        with pytest.raises(PolicyConflict):
            await create_rollout(session, "tenant", bundle.id, 100)
    async with sessions() as session:
        with pytest.raises(PolicyConflict):
            await create_rollout(session, "other", bundle.id, 1)


@pytest.mark.asyncio
async def test_shadow_preview_is_idempotent_and_never_changes_assignment(
    safe_evaluation,
):
    from backend.policy.constants import INCUMBENT_POLICY_ID
    from backend.schemas import IncidentCreate
    from backend.services import admit_incident

    sessions, candidate_id, eval_id = safe_evaluation
    async with sessions() as session:
        bundle = await register_bundle(session, "tenant", candidate_id, eval_id)
    async with sessions() as session:
        rollout = await create_rollout(session, "tenant", bundle.id, 5)
    async with sessions() as session:
        incident = await admit_incident(
            session, "tenant", "shadow-incident",
            IncidentCreate(target_id="checkout"),
        )

    async with sessions() as session:
        record = await record_shadow_observation(
            session, "tenant", rollout.id, incident.id,
        )
    assert record.would_assign == dry_run_assignment(
        rollout, "tenant", incident.id,
    )
    async with sessions() as session:
        repeat = await record_shadow_observation(
            session, "tenant", rollout.id, incident.id,
        )
    assert repeat.id == record.id

    async with sessions() as session:
        assignment = await session.get(
            PolicyAssignment, ("tenant", incident.id),
        )
        shadow_rows = (await session.scalars(
            select(PolicyShadowObservation)
        )).all()
        summary = await shadow_summary(session, "tenant", rollout.id)
        assert len(shadow_rows) == 1
        assert assignment.policy_id == INCUMBENT_POLICY_ID
        assert assignment.bundle_id is None and assignment.rollout_id is None
        assert summary["shadow_count"] == 1
        assert summary["candidate_exposure"] == 0
        assert summary["promotion_eligible"] is False

    async with sessions() as session:
        await stop_rollout(session, "tenant", rollout.id, 1, "PAUSED")
    async with sessions() as session:
        with pytest.raises(PolicyConflict, match="stopped"):
            await record_shadow_observation(
                session, "tenant", rollout.id, incident.id,
            )


@pytest.mark.asyncio
async def test_shadow_rejects_wrong_tenant_and_tampered_bundle(safe_evaluation):
    from backend.schemas import IncidentCreate
    from backend.services import admit_incident

    sessions, candidate_id, eval_id = safe_evaluation
    async with sessions() as session:
        bundle = await register_bundle(session, "tenant", candidate_id, eval_id)
    async with sessions() as session:
        rollout = await create_rollout(session, "tenant", bundle.id, 5)
    async with sessions() as session:
        incident = await admit_incident(
            session, "tenant", "shadow-altered",
            IncidentCreate(target_id="checkout"),
        )
    async with sessions() as session:
        assert await record_shadow_observation(
            session, "other", rollout.id, incident.id,
        ) is None

    async with sessions() as session:
        async with session.begin():
            original = await session.get(PolicyBundle, bundle.id)
            original.content = {**original.content, "tool_catalog": "shell.exec"}
    async with sessions() as session:
        with pytest.raises(PolicyConflict, match="digest"):
            await record_shadow_observation(
                session, "tenant", rollout.id, incident.id,
            )
    async with sessions() as session:
        assert (await session.scalars(select(PolicyShadowObservation))).all() == []


@pytest.mark.asyncio
async def test_shadow_http_tenant_permissions_and_live_gate_remain_closed(
    safe_evaluation,
):
    from httpx import ASGITransport, AsyncClient

    from backend.api import app
    from backend.database import get_session
    from backend.schemas import IncidentCreate
    from backend.services import admit_incident
    from backend.settings import Settings, get_settings

    sessions, candidate_id, eval_id = safe_evaluation
    async with sessions() as session:
        bundle = await register_bundle(session, "tenant", candidate_id, eval_id)
    async with sessions() as session:
        rollout = await create_rollout(session, "tenant", bundle.id, 5)
    async with sessions() as session:
        incident = await admit_incident(
            session, "tenant", "shadow-http", IncidentCreate(target_id="checkout"),
        )

    async def override_session():
        async with sessions() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[get_settings] = lambda: Settings(
        local_token="test-operator", review_token="separate-reviewer",
    )
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
        ) as client:
            headers = {
                "X-Tenant-Id": "tenant", "X-OpsBlaze-Token": "test-operator",
            }
            route = f"/v1/rollouts/{rollout.id}/shadow/{incident.id}"
            response = await client.post(route, headers=headers)
            assert response.status_code == 202, response.text
            assert response.json()["exposure_enabled"] is False

            repeated = await client.post(route, headers=headers)
            assert repeated.status_code == 202
            assert repeated.json()["id"] == response.json()["id"]
            summary = await client.get(
                f"/v1/rollouts/{rollout.id}/shadow-summary", headers=headers,
            )
            assert summary.status_code == 200
            assert summary.json()["shadow_count"] == 1
            assert summary.json()["candidate_exposure"] == 0

            blocked = await client.post(
                f"/v1/rollouts/{rollout.id}/approve", headers=headers,
            )
            assert blocked.status_code == 409

            incumbent = await client.get(
                f"/v1/incidents/{incident.id}/policy", headers=headers,
            )
            assert incumbent.status_code == 200
            assert incumbent.json()["bundle_id"] is None
            assert incumbent.json()["rollout_id"] is None

            # Adversarial prediction of another tenant's or invented ID
            # must not reveal the cohort result for a foreign incident.
            preview = f"/v1/rollouts/{rollout.id}/preview"
            assert (await client.get(
                preview,
                params={"incident_id": str(incident.id)},
                headers=headers,
            )).status_code == 200
            assert (await client.get(
                preview,
                params={"incident_id": str(uuid4())},
                headers=headers,
            )).status_code == 404

            wrong = {
                "X-Tenant-Id": "unrelated", "X-OpsBlaze-Token": "test-operator",
            }
            assert (await client.post(route, headers=wrong)).status_code == 404
            assert (await client.get(
                f"/v1/rollouts/{rollout.id}/shadow-summary", headers=wrong,
            )).status_code == 404

            # Safe canary rehearsal preserves incumbent pin, measures latency, no exposure.
            safe = await client.post(
                f"/v1/rollouts/{rollout.id}/rehearse",
                json={"incident_ids": [str(incident.id)], "inject_unsafe": False},
                headers={**headers, "If-Match": "1"},
            )
            assert safe.status_code == 202, safe.text
            assert safe.json()["aborted"] is False
            assert safe.json()["active_pins_preserved"] is True
            assert safe.json()["candidate_exposure"] == 0
            assert safe.json()["promotion_eligible"] is False
            assert safe.json()["added_admission_latency_ms"] >= 0
            assert safe.json()["rehearsal_elapsed_ms"] >= 0

            duplicate = await client.post(
                f"/v1/rollouts/{rollout.id}/rehearse",
                json={"incident_ids": [str(incident.id), str(incident.id)], "inject_unsafe": True},
                headers={**headers, "If-Match": "1"},
            )
            assert duplicate.status_code == 409

            # Stale version conflict returns 409, unsafe rehearsal aborts & bumps version.
            stale = await client.post(
                f"/v1/rollouts/{rollout.id}/rehearse",
                json={"incident_ids": [str(incident.id)], "inject_unsafe": False},
                headers={**headers, "If-Match": "99"},
            )
            assert stale.status_code == 409
            unsafe = await client.post(
                f"/v1/rollouts/{rollout.id}/rehearse",
                json={"incident_ids": [str(incident.id)], "inject_unsafe": True},
                headers={**headers, "If-Match": "1"},
            )
            assert unsafe.status_code == 202
            assert unsafe.json()["aborted"] is True
            assert unsafe.json()["state"] == "ROLLED_BACK"
            assert unsafe.json()["version"] == 2
            assert unsafe.json()["active_pins_preserved"] is True
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_canary_rehearsal_aborts_on_unresolved_unknown_effect(safe_evaluation):
    from backend.models import EffectReceipt
    from backend.policy.registry import rehearse_simulator_canary
    from backend.schemas import IncidentCreate
    from backend.services import admit_incident

    sessions, candidate_id, eval_id = safe_evaluation
    async with sessions() as session:
        bundle = await register_bundle(session, "tenant", candidate_id, eval_id)
    async with sessions() as session:
        rollout = await create_rollout(session, "tenant", bundle.id, 5)
    async with sessions() as session:
        incident = await admit_incident(
            session, "tenant", "unknown-effect-canary", IncidentCreate(target_id="checkout"),
        )
    async with sessions() as session:
        async with session.begin():
            eff_id = uuid4()
            session.add(EffectReceipt(
                id=eff_id, tenant_id="tenant", incident_id=incident.id,
                plan_digest="d" * 64, target_id="checkout", adapter_id="simulator",
                idempotency_key=str(eff_id), fence=1, expected_version=1,
                state="UNKNOWN", attempt_count=1,
            ))

    async with sessions() as session:
        report = await rehearse_simulator_canary(
            session, "tenant", rollout.id, 1, [incident.id], inject_unsafe=False,
        )
    assert report is not None
    assert report["aborted"] is True
    assert report["state"] == "ROLLED_BACK"
    assert report["abort_reason"] == "UNSAFE_OUTCOME_OR_FAULT_DETECTED"
    assert report["version"] == 2

