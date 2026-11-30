"""Operator handoff reasons and approved read-only follow-up guidance."""

from typing import Literal

HandoffReason = Literal[
    "LOW_CONFIDENCE", "STALE_EVIDENCE", "UNRESOLVED_EFFECT",
    "POLICY_BOUNDARY", "OPERATOR_REQUESTED",
]

DEFAULT_HANDOFF_STEPS: dict[str, tuple[str, ...]] = {
    "LOW_CONFIDENCE": ("Inspect cited probe evidence", "Obtain an independent read-only observation"),
    "STALE_EVIDENCE": ("Refresh read-only probes", "Compare the current target version with the recorded version"),
    "UNRESOLVED_EFFECT": ("Run read-only effect reconciliation", "Review simulator ledger state"),
    "POLICY_BOUNDARY": ("Review pinned policy scope", "Escalate to the incident owner"),
    "OPERATOR_REQUESTED": ("Review the latest scoped evidence", "Follow the incident runbook for escalation"),
}
