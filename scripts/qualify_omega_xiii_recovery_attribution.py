"""Read-only outcome verification against ordinary, independently authorized in-memory simulator transitions."""

from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import UTC, datetime
import json
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from backend.controlled_response import (
    ResponsePreconditionError,
    ControlledDefensiveResponseExecutor,
    IsolatedContainmentSandbox,
    sign_response_authorization,
    verify_recovery_and_outcomes,
)


def probe():
    now = datetime(2026, 12, 26, 12, tzinfo=UTC)
    tenant, target = "simulation", "example-service"
    key = Ed25519PrivateKey.generate()
    box = IsolatedContainmentSandbox()
    box.register_target(tenant=tenant, target_asset=target, owner="fixture-operator")
    executor = ControlledDefensiveResponseExecutor(sandbox=box)

    def apply(n, version, fault="none"):
        inv = f"incident-{n}"
        grant = sign_response_authorization(
            tenant=tenant,
            investigation_id=inv,
            recommendation_id=f"rec-{n:03}",
            action_type="apply_sandbox_rate_limit",
            target_asset=target,
            target_owner="fixture-operator",
            approved_scope=f"asset:{target}",
            authorizer_id="simulator-reviewer",
            private_key=key,
            environment="simulator",
            now=now,
        )
        return executor.execute_authorized_action(
            grant=grant,
            authorizer_public_key=key.public_key(),
            idempotency_key=f"simulator-op-{n}",
            expected_version=version,
            fence=n,
            inject_fault=fault,
            now=now,
        )

    rows = []

    def check(name, inv, receipt, expected, kind="observed transition"):
        try:
            result, _ = verify_recovery_and_outcomes(
                tenant=tenant, investigation_id=inv, sandbox=box, receipt=receipt
            )
            actual = result["incident_closure_eligible"]
            status = result["lifecycle_stage"]
            assert result["effect_authorized"] is False
        except PermissionError:
            actual = False
            status = "scope_rejected"
        rows.append(
            {
                "name": name,
                "kind": kind,
                "expected": expected,
                "observed": actual,
                "state": status,
                "correct": expected == actual,
            }
        )

    def transition_check(name, observation):
        rows.append(
            {
                "name": name,
                "kind": "simulator state preservation",
                "expected": True,
                "observed": observation,
                "state": "inspected target",
                "correct": observation is True,
            }
        )

    first = apply(1, 1)
    check("genuine_confirmed", "incident-1", first, True)
    check(
        "receipt_delivered_to_different_investigation",
        "unrelated-incident",
        first,
        False,
    )
    # Protocol-state negatives are reported separately from natural simulator outputs.
    for state in ("PREPARED", "SENT", "FAILED"):
        check(
            "not_a_verified_apply_" + state,
            "incident-1",
            replace(first, state=state),
            False,
            "typed state control",
        )
    not_applied = apply(2, 2, "uncertain_timeout")
    check(
        "earlier_same_control_is_not_current_timeout", "incident-2", not_applied, False
    )
    before_reapply = box.observe_read_only(tenant=tenant, target_asset=target)
    confirmed_without_ack = apply(3, 2, "lost_ack")
    check("lost_ack_for_current_operation", "incident-3", confirmed_without_ack, True)
    check("old_apply_after_later_control", "incident-1", first, False)
    undone = executor.execute_rollback(
        tenant=tenant, effect_id=confirmed_without_ack.effect_id, now=now
    )
    check("current_rollback", "incident-3", undone, True)
    after_undo = box.observe_read_only(tenant=tenant, target_asset=target)
    transition_check(
        "rollback_preserves_preexisting_control_state",
        all(
            before_reapply[k] == after_undo[k]
            for k in ("active_controls", "contained", "healthy", "continuity_slo_ok")
        ),
    )
    partial = apply(4, 4, "partial_completion")
    check("known_partial", "incident-4", partial, False)
    repaired = executor.execute_rollback(
        tenant=tenant, effect_id=partial.effect_id, now=now
    )
    check("partial_then_rollback", "incident-4", repaired, True)
    check("superseded_older_rollback", "incident-3", undone, False)
    final_state = box.observe_read_only(tenant=tenant, target_asset=target)
    executor.execute_rollback(tenant=tenant, effect_id=partial.effect_id, now=now)
    transition_check(
        "duplicate_rollback_does_not_advance_version",
        box.observe_read_only(tenant=tenant, target_asset=target) == final_state,
    )
    stale_rejected = False
    before_stale = box.observe_read_only(tenant=tenant, target_asset=target)
    try:
        executor.execute_rollback(tenant=tenant, effect_id=first.effect_id, now=now)
    except ResponsePreconditionError:
        stale_rejected = True
    transition_check(
        "superseded_unrolled_operation_cannot_change_current_state",
        stale_rejected
        and box.observe_read_only(tenant=tenant, target_asset=target) == before_stale,
    )
    return rows


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--out", required=True, type=Path)
    dest = p.parse_args().out
    rows = probe()
    dest.write_text(json.dumps(rows, sort_keys=True, indent=2) + "\n")
    print(sum(r["correct"] for r in rows), "/", len(rows))
