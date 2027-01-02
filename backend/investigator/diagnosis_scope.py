"""Shared policy for reports that cannot establish a complete recovery scope.

A local observation, an incomplete causal explanation and a complete incident
recovery authorization are distinct. This pure policy does not endorse any
reported claims; it only withholds whole-incident authority for known scopes.
"""
from __future__ import annotations


def root_claim_is_scoped(root: object) -> bool:
    """Scope presence is sufficient to deny whole-incident root authority.

    Local producer shapes may omit the redundant noncertificate flag. Do
    not let any scoped (including unknown or null scope) row acquire more
    authority through a different downstream projection.
    """
    return (not isinstance(root, dict) or "scope" in root
            or root.get("incident_cause_certificate") is False)


def incomplete_scope_reasons(summary: object) -> tuple[str, ...]:
    """Return stable blocking reasons for explicitly scoped/incomplete reports."""
    if not isinstance(summary, dict):
        return ()
    reasons = []
    if summary.get("required_probe_observation_complete") is False:
        reasons.append("REQUIRED_FUNCTIONAL_OBSERVATION_MISSING")
    if summary.get("disputed_direct_mechanisms"):
        reasons.append("UNRESOLVED_DIRECT_MEASUREMENT_CONFLICT")
    if summary.get("functional_crosscheck_scope") == "observed_unprofiled_local_integer_operations":
        reasons.append("UNPROFILED_FUNCTIONAL_SCOPE_NOT_COMPLETE")
    if summary.get("diversified_crosscheck_scope") == "observed_unprofiled_operational_evidence":
        reasons.append("UNPROFILED_OPERATIONAL_SCOPE_NOT_COMPLETE")
    if (summary.get("root_set_scope") == "observed_dependency_rejection_incomplete_cause"
            or summary.get("unresolved_observed_dependency_rejections")):
        reasons.append("UNRESOLVED_OBSERVED_DEPENDENCY_REJECTION")
    if summary.get("observation_roster_scope") == "prospectively_declared_current_local_measurements":
        reasons.append("DECLARED_OBSERVATION_SCOPE_NOT_WHOLE_INCIDENT")
    if (summary.get("root_set_scope") == "observed_direct_transition_incomplete_cause"
            or summary.get("unresolved_direct_measurement_transitions")):
        reasons.append("UNRESOLVED_DIRECT_MEASUREMENT_TRANSITION")
    if (summary.get("root_set_scope") == "unresolved_current_direct_measurements"
            or summary.get("unresolved_direct_measurement_heads")):
        reasons.append("UNRESOLVED_CURRENT_DIRECT_MEASUREMENTS")
    if (summary.get("root_set_scope") == "observed_local_postgresql_failures"
            or summary.get("postgresql_terminal_observations")):
        reasons.append("POSTGRESQL_TERMINAL_OBSERVATION_NOT_WHOLE_INCIDENT")
    # An admitted attempt whose final request disposition is unresolved cannot
    # be reinterpreted as incident-level recovery or evidence of good health.
    if summary.get("unresolved_postgresql_attempts"):
        reasons.append("UNRESOLVED_POSTGRESQL_TERMINAL_ATTEMPTS")
    if summary.get("recovered_postgresql_attempts"):
        reasons.append("RECOVERED_POSTGRESQL_ATTEMPTS_NOT_WHOLE_INCIDENT")
    return tuple(reasons)
