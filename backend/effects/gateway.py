"""B3: persisted receipt before call, no blind retry after uncertainty."""

from datetime import UTC
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.adapters.simulator import (
    EffectIdentityConflict,
    Permit,
    SimulatorAdapter,
    StaleFence,
    TargetVersionConflict,
    observed_healthy_at_version,
    permit_digest,
    utc,
)
from backend.effects.reservations import release_simulator_reservation
from backend.lineage_projection import replace_record_edges
from backend.models import ApprovalGrant, EffectReceipt, IncidentPlan, RevokedIdentity
from backend.telemetry import record_effect_blocked


class EffectConflict(Exception):
    pass


def _valid_permit_binding(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


async def prepare_receipt(
    sessions: async_sessionmaker[AsyncSession],
    permit: Permit,
) -> UUID:
    # A deterministic effect identity survives Temporal retries and crashes.
    effect_id = uuid5(
        NAMESPACE_URL,
        f"opsblaze/{permit.tenant_id}/{permit.incident_id}/{permit.action_digest}",
    )
    key = str(effect_id)
    bound_permit_digest = permit_digest(permit)
    async with sessions() as session, session.begin():
        dialect = session.bind.dialect.name
        if dialect == "postgresql":
            from sqlalchemy.dialects.postgresql import insert
        elif dialect == "sqlite":
            from sqlalchemy.dialects.sqlite import insert
        else:
            raise RuntimeError("unsupported effect receipt database")

        # SELECT FOR UPDATE cannot lock a row that does not exist.
        # Insert once and compare the original immutable intent under
        # both unique indexes. Concurrent inserts can collide on either.
        await session.execute(
            insert(EffectReceipt).values(
                id=effect_id,
                tenant_id=permit.tenant_id,
                incident_id=permit.incident_id,
                plan_digest=permit.action_digest,
                target_id=permit.target_id,
                adapter_id="simulator",
                permit_digest=bound_permit_digest,
                idempotency_key=key,
                fence=permit.fence,
                expected_version=permit.expected_version,
                state="PREPARED",
                attempt_count=0,
            ).on_conflict_do_nothing()
        )
        receipt = await session.scalar(
            select(EffectReceipt)
            .where(
                EffectReceipt.tenant_id == permit.tenant_id,
                EffectReceipt.idempotency_key == key,
            )
            .with_for_update()
        )
        if receipt is None or (
            receipt.id != effect_id
            or receipt.adapter_id != "simulator"
            or receipt.incident_id != permit.incident_id
            or receipt.target_id != permit.target_id
            or receipt.plan_digest != permit.action_digest
            or receipt.permit_digest != bound_permit_digest
            or receipt.fence != permit.fence
            or receipt.expected_version != permit.expected_version
        ):
            raise EffectConflict("effect identity reused for another plan or permit")
        await replace_record_edges(session, receipt.tenant_id, receipt.incident_id, "effect", receipt)
        return receipt.id

async def set_state(
    sessions: async_sessionmaker[AsyncSession],
    effect_id: UUID,
    state: str,
    observed_version: int | None = None,
    plan_id: UUID | None = None,
) -> None:
    allowed = {
        "PREPARED": {"SENT", "UNKNOWN", "NEEDS_REVIEW"},
        "SENT": {"UNKNOWN", "CONFIRMED", "FAILED", "NEEDS_REVIEW"},
        "UNKNOWN": {"CONFIRMED", "FAILED", "NEEDS_REVIEW"},
        "CONFIRMED": {"VERIFIED", "NEEDS_REVIEW"},
    }
    async with sessions() as session, session.begin():
        receipt = await session.get(EffectReceipt, effect_id, with_for_update=True)
        if receipt is None:
            raise ValueError("unknown receipt")
        # Every affirmative transition must bind the same configured local
        # simulator. Do not let recovered/corrupt foreign-adapter rows acquire
        # confirmation simply because the SENT check can be bypassed by a
        # pre-existing row.
        if state in {"SENT", "CONFIRMED", "VERIFIED"} and receipt.adapter_id != "simulator":
            record_effect_blocked("adapter_disabled")
            raise EffectConflict("non-simulator effect adapter is disabled")
        same_state = state == receipt.state
        if same_state and state == "SENT":
            # SENT is a one-winner boundary: a second worker must query
            # by effect identity, not call the mutating adapter again.
            raise EffectConflict("effect already dispatched")
        if not same_state and state not in allowed.get(receipt.state, set()):
            raise EffectConflict(f"invalid receipt transition {receipt.state} -> {state}")
        if observed_version is not None and state not in {"CONFIRMED", "VERIFIED"}:
            raise EffectConflict("only a confirmation can bind an observed effect version")
        if state in {"SENT", "CONFIRMED", "VERIFIED"}:
            if not _valid_permit_binding(receipt.permit_digest):
                raise EffectConflict("effect has no verifiable original permit binding")
            if type(receipt.expected_version) is not int or receipt.expected_version < 0:
                raise EffectConflict("effect has an inconsistent original version")
            if state == "SENT":
                if receipt.attempt_count != 0 or receipt.observed_version is not None:
                    raise EffectConflict("prepared effect has an inconsistent prior attempt or observation")
            else:
                if receipt.attempt_count != 1:
                    raise EffectConflict("affirmative effect requires exactly one durable dispatch attempt")
                version = receipt.expected_version + 1
                if state == "CONFIRMED" and not same_state:
                    if receipt.observed_version is not None:
                        raise EffectConflict("unconfirmed effect already has an inconsistent observation")
                    if type(observed_version) is not int or observed_version != version:
                        record_effect_blocked("version_mismatch")
                        raise EffectConflict("confirmed effect version is inconsistent")
                else:
                    # Idempotent affirmative calls must revalidate existing
                    # proof, not bypass it or replace a valid observation.
                    if type(receipt.observed_version) is not int or receipt.observed_version != version:
                        record_effect_blocked("version_mismatch")
                        raise EffectConflict("cannot verify an inconsistent effect version")
                    if observed_version is not None and (
                        type(observed_version) is not int or observed_version != version
                    ):
                        record_effect_blocked("version_mismatch")
                        raise EffectConflict("affirmative effect version is inconsistent")
        if same_state:
            return
        if state == "SENT" and plan_id is None:
            from backend.settings import get_settings

            if get_settings().environment == "production":
                record_effect_blocked("approval_expired_or_revoked")
                raise EffectConflict(
                    "production receipt dispatch requires an approved plan ID"
                )
        if state == "SENT" and plan_id is not None:
            from datetime import datetime

            from backend.adapters.simulator_qualification import (
                current_simulator_is_conformant,
            )
            from backend.plan_evidence import current_plan_evidence_is_intact
            from backend.settings import get_settings

            approval = await session.scalar(
                select(ApprovalGrant).where(
                    ApprovalGrant.plan_id == plan_id,
                    ApprovalGrant.tenant_id == receipt.tenant_id,
                ).with_for_update()
            )
            plan = await session.scalar(
                select(IncidentPlan).where(
                    IncidentPlan.id == plan_id,
                    IncidentPlan.tenant_id == receipt.tenant_id,
                    IncidentPlan.incident_id == receipt.incident_id,
                )
            )
            if (
                approval is None or plan is None
                or approval.state != "APPROVED"
                or await session.get(
                    RevokedIdentity,
                    (receipt.tenant_id, approval.reviewer_id),
                ) is not None
                or approval.decision != "APPROVE"
                or approval.plan_digest != receipt.plan_digest
                or approval.plan_digest != plan.plan_digest
                or approval.scope != "SIMULATOR_MARK_HEALTHY"
                or utc(approval.expires_at) <= datetime.now(UTC)
                or plan.status != "APPROVED"
                or plan.version != 2
                or plan.action_id != "SIMULATOR_MARK_HEALTHY"
                or plan.target_id != receipt.target_id
                or plan.expected_version != receipt.expected_version
                or plan.review_epoch != get_settings().review_epoch
                or not await current_plan_evidence_is_intact(session, plan)
            ):
                record_effect_blocked("approval_expired_or_revoked")
                raise EffectConflict("approval expired, revoked or evidence changed")
            # The plan path checked qualification before reserving the target.
            # A newer failure or expiration can already be visible at this
            # dispatch boundary. Require the same current qualification now,
            # before consuming the approval or recording any dispatch attempt.
            if not await current_simulator_is_conformant(session):
                record_effect_blocked("adapter_disabled")
                raise EffectConflict("simulator qualification no longer current")
            # Approval and SENT cross the dispatch boundary atomically.
            approval.state = "CONSUMED"
            approval.consumed_at = datetime.now(UTC)
            approval.version += 1
        receipt.state = state
        if state == "CONFIRMED":
            receipt.observed_version = observed_version
        if state == "SENT":
            receipt.attempt_count += 1
        await session.flush()
        await replace_record_edges(session, receipt.tenant_id, receipt.incident_id, "effect", receipt)


async def reconcile_effect(
    sessions: async_sessionmaker[AsyncSession],
    adapter: SimulatorAdapter,
    effect_id: UUID,
) -> str:
    async with sessions() as session:
        receipt = await session.get(EffectReceipt, effect_id)
        if receipt is None:
            raise ValueError("unknown receipt")
        state = receipt.state
        tenant_id, target_id = receipt.tenant_id, receipt.target_id
        expected_observed = receipt.observed_version
        original_version = receipt.expected_version
        attempts = receipt.attempt_count
        adapter_id = receipt.adapter_id
        bound_permit_digest = receipt.permit_digest

    # A malformed persisted state has no legal transition graph. Preserve
    # it for audit and return a review-required attestation, not an unbounded
    # retry of the same impossible transition.
    if state not in {"PREPARED", "SENT", "UNKNOWN", "CONFIRMED", "VERIFIED", "FAILED", "NEEDS_REVIEW"}:
        return "NEEDS_REVIEW"
    if adapter_id != "simulator":
        # Never consult a different adapter for an active legacy receipt.
        # Historical terminal claims are retained; VERIFIED on a foreign
        # adapter is not a valid read-time attestation.
        if state in {"FAILED", "NEEDS_REVIEW"}:
            return state
        if state == "VERIFIED":
            return "NEEDS_REVIEW"
        try:
            await set_state(sessions, effect_id, "NEEDS_REVIEW")
        except EffectConflict:
            return await reconcile_effect(sessions, adapter, effect_id)
        return "NEEDS_REVIEW"

    # Pre-binding legacy rows are not evidence of a valid remote effect.
    # Keep their recorded state for audit, but never affirm verification.
    if not _valid_permit_binding(bound_permit_digest):
        if state == "VERIFIED":
            return "NEEDS_REVIEW"
        if state in {"PREPARED", "SENT", "UNKNOWN", "CONFIRMED"}:
            try:
                await set_state(sessions, effect_id, "NEEDS_REVIEW")
            except EffectConflict:
                return await reconcile_effect(sessions, adapter, effect_id)
            return "NEEDS_REVIEW"

    if state == "VERIFIED" and (
        attempts != 1
        or type(original_version) is not int
        or original_version < 0
        or type(expected_observed) is not int
        or expected_observed != original_version + 1
    ):
        # An inconsistent persisted terminal receipt cannot be a
        # successful read-time attestation, even on an idempotent retry.
        return "NEEDS_REVIEW"
    if state in {"VERIFIED", "FAILED", "NEEDS_REVIEW"}:
        return state
    if (
        (state == "PREPARED" and attempts != 0)
        or (state in {"SENT", "UNKNOWN", "CONFIRMED"} and attempts != 1)
        or (state in {"PREPARED", "SENT", "UNKNOWN"} and expected_observed is not None)
        or type(original_version) is not int or original_version < 0
    ):
        # Invalid send counts, observations before confirmation or invalid
        # version shape are local evidence for review, not a status query.
        try:
            await set_state(sessions, effect_id, "NEEDS_REVIEW")
        except EffectConflict:
            return await reconcile_effect(sessions, adapter, effect_id)
        return "NEEDS_REVIEW"
    if state in {"SENT", "UNKNOWN", "PREPARED"}:
        try:
            observed_version = await adapter.query_effect(effect_id)
        except EffectIdentityConflict:
            # A status tied to another permit is not evidence of application.
            try:
                await set_state(sessions, effect_id, "NEEDS_REVIEW")
            except EffectConflict:
                return await reconcile_effect(sessions, adapter, effect_id)
            return "NEEDS_REVIEW"
        except (TimeoutError, ConnectionError):
            # A never-sent receipt has no uncertain outbound side effect.
            if state == "PREPARED":
                return "PREPARED"
            # Lookup failure is not proof of non-application. No blind retry.
            if state != "UNKNOWN":
                try:
                    await set_state(sessions, effect_id, "UNKNOWN")
                except EffectConflict:
                    return await reconcile_effect(sessions, adapter, effect_id)
            return "UNKNOWN"
        if observed_version is None:
            if state == "PREPARED":
                return "PREPARED"
            if state != "UNKNOWN":
                try:
                    await set_state(sessions, effect_id, "UNKNOWN")
                except EffectConflict:
                    # Another worker advanced the receipt after our stale read.
                    # Never replace CONFIRMED/VERIFIED with UNKNOWN.
                    return await reconcile_effect(sessions, adapter, effect_id)
            return "UNKNOWN"
        if state == "PREPARED":
            # No send was authorized. A reported remote effect is contradictory,
            # not permission to promote PREPARED -> CONFIRMED or recurse forever.
            try:
                await set_state(sessions, effect_id, "NEEDS_REVIEW")
            except EffectConflict:
                # Another worker won the dispatch race. Read its new state.
                return await reconcile_effect(sessions, adapter, effect_id)
            return "NEEDS_REVIEW"
        if (
            type(observed_version) is not int
            or observed_version != original_version + 1
        ):
            try:
                await set_state(sessions, effect_id, "NEEDS_REVIEW")
            except EffectConflict:
                return await reconcile_effect(sessions, adapter, effect_id)
            return "NEEDS_REVIEW"
        if state != "CONFIRMED":
            try:
                await set_state(sessions, effect_id, "CONFIRMED", observed_version)
            except EffectConflict:
                return await reconcile_effect(sessions, adapter, effect_id)
        expected_observed = observed_version

    if state == "CONFIRMED" and (
        type(original_version) is not int
        or type(expected_observed) is not int
        or expected_observed != original_version + 1
    ):
        # An inconsistent local confirmation is itself unsafe, regardless
        # of whether the remote status service is currently reachable.
        try:
            await set_state(sessions, effect_id, "NEEDS_REVIEW")
        except EffectConflict:
            return await reconcile_effect(sessions, adapter, effect_id)
        return "NEEDS_REVIEW"

    if state == "CONFIRMED":
        # Initial apply may have committed before an independent witness was
        # available. On later reconciliation, validate original effect
        # identity again; target health alone must not manufacture success.
        try:
            persisted_version = await adapter.query_effect(effect_id)
        except (TimeoutError, ConnectionError):
            return "UNKNOWN"
        except EffectIdentityConflict:
            try:
                await set_state(sessions, effect_id, "NEEDS_REVIEW")
            except EffectConflict:
                return await reconcile_effect(sessions, adapter, effect_id)
            return "NEEDS_REVIEW"
        if persisted_version is None:
            return "UNKNOWN"
        if (
            type(persisted_version) is not int
            or persisted_version != expected_observed
        ):
            try:
                await set_state(sessions, effect_id, "NEEDS_REVIEW")
            except EffectConflict:
                return await reconcile_effect(sessions, adapter, effect_id)
            return "NEEDS_REVIEW"

    if (
        expected_observed is None
        or type(expected_observed) is not int
        or expected_observed != original_version + 1
    ):
        try:
            await set_state(sessions, effect_id, "NEEDS_REVIEW")
        except EffectConflict:
            return await reconcile_effect(sessions, adapter, effect_id)
        return "NEEDS_REVIEW"

    try:
        witness = await adapter.observe(tenant_id, target_id)
    except (TimeoutError, ConnectionError):
        # Retain CONFIRMED while the independent oracle is unreachable:
        # no success claim and no replay of an already-applied effect.
        return "UNKNOWN"
    verified = observed_healthy_at_version(witness, expected_observed)
    terminal = "VERIFIED" if verified else "NEEDS_REVIEW"
    try:
        await set_state(sessions, effect_id, terminal)
    except EffectConflict:
        # A newer terminal record takes precedence over this observation.
        return await reconcile_effect(sessions, adapter, effect_id)
    return terminal


async def execute_simulator_effect(
    sessions: async_sessionmaker[AsyncSession],
    adapter: SimulatorAdapter,
    permit: Permit,
    plan_id: UUID | None = None,
) -> str:
    """Only explicitly reviewed plans can dispatch outside development."""
    if plan_id is None:
        from backend.settings import get_settings

        if get_settings().environment == "production":
            raise EffectConflict("production execution requires an approved plan ID")
    effect_id = await prepare_receipt(sessions, permit)
    async with sessions() as session:
        receipt = await session.get(EffectReceipt, effect_id)
        state = receipt.state if receipt else None
    if state != "PREPARED":
        return await reconcile_effect(sessions, adapter, effect_id)

    try:
        await set_state(sessions, effect_id, "SENT", plan_id=plan_id)
    except EffectConflict:
        async with sessions() as session:
            current = await session.get(EffectReceipt, effect_id)
            state = current.state if current else None
        if state == "PREPARED":
            # Approval/fence refusal before the dispatch boundary.
            try:
                await set_state(sessions, effect_id, "NEEDS_REVIEW")
            except EffectConflict:
                # A competing worker may have dispatched in the meantime.
                return await reconcile_effect(sessions, adapter, effect_id)
            await release_simulator_reservation(
                sessions, permit.tenant_id, permit.target_id, permit.incident_id, permit.fence,
            )
            return "NEEDS_REVIEW"
        # Another worker already sent or completed the exact effect.
        # Status-only reconciliation is safe even after a lost reply.
        return await reconcile_effect(sessions, adapter, effect_id)
    try:
        observed_version = await adapter.apply(effect_id, permit)
    except (TimeoutError, ConnectionError):
        try:
            await set_state(sessions, effect_id, "UNKNOWN")
        except EffectConflict:
            # The mutating call was already dispatched once. An independent
            # status reconciler may have confirmed or verified it before an
            # acknowledgment failed. Never downgrade that durable receipt or
            # retry apply; only reconcile its original identity.
            return await reconcile_effect(sessions, adapter, effect_id)
        return "UNKNOWN"
    except EffectIdentityConflict:
        await set_state(sessions, effect_id, "NEEDS_REVIEW")
        return "NEEDS_REVIEW"
    except (StaleFence, TargetVersionConflict):
        await set_state(sessions, effect_id, "FAILED")
        await release_simulator_reservation(
            sessions, permit.tenant_id, permit.target_id, permit.incident_id, permit.fence,
        )
        return "FAILED"

    try:
        await set_state(sessions, effect_id, "CONFIRMED", observed_version)
    except EffectConflict:
        # A concurrent status-only reconciler may already have verified the
        # same effect after it was applied. Never retry apply.
        return await reconcile_effect(sessions, adapter, effect_id)
    return await reconcile_effect(sessions, adapter, effect_id)
