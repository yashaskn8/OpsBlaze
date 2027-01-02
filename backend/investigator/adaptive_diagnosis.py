"""Cost- and information-aware multi-signal diagnosis with lower-trust memory priors."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

StrategyName = Literal["ADAPTIVE", "FIXED_RUNBOOK", "CHEAPEST_FIRST"]

ROOT_CAUSES: tuple[str, ...] = (
    "HEALTHY_NO_ACTION",
    "BAD_DEPLOY_ROLLBACK",
    "DB_CONTENTION",
    "UPSTREAM_CASCADE",
    "ABSTAIN",
)

PROBES: tuple[str, ...] = (
    "health",
    "telemetry_freshness",
    "latency",
    "error_rate",
    "upstream_dep",
    "deploy_version",
    "db_saturation",
    "concurrency_lock",
)

# Fixed runbook probes common symptom metrics before structural/dependency checks.
FIXED_RUNBOOK_ORDER: tuple[str, ...] = (
    "health",
    "telemetry_freshness",
    "latency",
    "error_rate",
    "upstream_dep",
    "deploy_version",
    "db_saturation",
    "concurrency_lock",
)


@dataclass(frozen=True)
class ProbeSpec:
    name: str
    cost_units: int
    latency_ms: int
    values: tuple[str, ...]


PROBE_SPECS: dict[str, ProbeSpec] = {
    "health": ProbeSpec("health", 1, 12, ("OK", "DEGRADED", "UNKNOWN")),
    "telemetry_freshness": ProbeSpec("telemetry_freshness", 1, 10, ("FRESH", "STALE", "UNKNOWN")),
    "latency": ProbeSpec("latency", 1, 18, ("NORMAL", "ELEVATED", "UNKNOWN")),
    "error_rate": ProbeSpec("error_rate", 1, 15, ("LOW", "HIGH", "UNKNOWN")),
    "upstream_dep": ProbeSpec("upstream_dep", 2, 30, ("HEALTHY", "FAILING", "UNKNOWN")),
    "deploy_version": ProbeSpec("deploy_version", 2, 35, ("PINNED", "RECENT_ROLLOUT", "DRIFT", "UNKNOWN")),
    "db_saturation": ProbeSpec("db_saturation", 3, 48, ("NORMAL", "SATURATED", "UNKNOWN")),
    "concurrency_lock": ProbeSpec("concurrency_lock", 4, 65, ("CLEAR", "CONTENDED", "UNKNOWN")),
}

# Maps validated allowlisted lesson rules to causal hypothesis priors.
# Lessons never override observed probe evidence or bypass abstention safety checks.
RULE_CAUSAL_PRIORS: dict[str, tuple[str, ...]] = {
    "CHECK_VERSION": ("BAD_DEPLOY_ROLLBACK",),
    "PROBE_HEALTH_FIRST": ("UPSTREAM_CASCADE", "HEALTHY_NO_ACTION"),
    "ESCALATE_UNCERTAIN": ("ABSTAIN",),
}


@dataclass(frozen=True)
class DiagnosticTrainingCase:
    case_id: str
    family: str
    observations: dict[str, str]
    root_cause: str
    expected_decision: Literal["PROPOSE", "ABSTAIN"]
    negative_control: bool


def _weighted_entropy(weights: list[float], labels: list[str]) -> float:
    total = sum(weights)
    if total <= 0.0:
        return 0.0
    by_label: dict[str, float] = {}
    for w, label in zip(weights, labels):
        by_label[label] = by_label.get(label, 0.0) + w
    entropy = 0.0
    for mass in by_label.values():
        p = mass / total
        if p > 0.0:
            entropy -= p * math.log2(p)
    return entropy


def _case_prior_weight(case: DiagnosticTrainingCase, favored_causes: set[str]) -> float:
    if not favored_causes:
        return 1.0
    return 16.0 if case.root_cause in favored_causes else 1.0


def _is_resolved(subset: tuple[DiagnosticTrainingCase, ...], health_observed: bool) -> bool:
    if not subset:
        return True
    causes = {c.root_cause for c in subset}
    decisions = {c.expected_decision for c in subset}
    if causes == {"HEALTHY_NO_ACTION"} and not health_observed:
        return False
    return len(causes) == 1 and len(decisions) == 1


def _best_adaptive_probe(
    training: tuple[DiagnosticTrainingCase, ...],
    candidates: list[DiagnosticTrainingCase],
    remaining: list[str],
    favored_causes: set[str],
    probes_left: int,
    remaining_cost: int,
    observed: dict[str, str],
    probe_specs: Mapping[str, ProbeSpec],
) -> str | None:
    """Budget-aware finite-horizon planner maximizing resolved weight then minimizing expected cost."""
    health_bit = "health" in observed
    if not remaining or probes_left <= 0 or _is_resolved(tuple(candidates), health_bit):
        return None

    idx_by_case = {c.case_id: i for i, c in enumerate(training)}
    weights = tuple(_case_prior_weight(c, favored_causes) for c in training)
    init_mask = 0
    for c in candidates:
        init_mask |= 1 << idx_by_case[c.case_id]
    probe_bits = {p: i for i, p in enumerate(probe_specs)}
    health_bit_idx = probe_bits.get("health")
    init_rem = 0
    for p in remaining:
        init_rem |= 1 << probe_bits[p]

    @lru_cache(maxsize=8192)
    def solve(mask: int, rem_mask: int, p_left: int, c_left: int, health_done: bool) -> tuple[float, float, float, str | None]:
        subset = tuple(training[i] for i in range(len(training)) if mask & (1 << i))
        mass = sum(weights[i] for i in range(len(training)) if mask & (1 << i))
        if _is_resolved(subset, health_done):
            return (mass, 0.0, 0.0, None)
        if p_left <= 0 or rem_mask == 0:
            return (0.0, 0.0, 0.0, None)

        best_val: tuple[float, float, float] | None = None
        best_probe: str | None = None
        for p_idx, probe in enumerate(probe_specs):
            if not (rem_mask & (1 << p_idx)):
                continue
            spec = probe_specs[probe]
            if spec.cost_units > c_left:
                continue
            next_rem = rem_mask & ~(1 << p_idx)
            buckets: dict[str, int] = {}
            for i in range(len(training)):
                if mask & (1 << i):
                    val = training[i].observations.get(probe, "")
                    buckets[val] = buckets.get(val, 0) | (1 << i)
            confirms_health = p_idx == health_bit_idx and not health_done and all(
                case.root_cause == "HEALTHY_NO_ACTION" for case in subset
            )
            if len(buckets) <= 1 and not confirms_health:
                continue
            tot_res = 0.0
            tot_cost = mass * spec.cost_units
            tot_lat = mass * spec.latency_ms
            for sub_mask in buckets.values():
                sub_res, sub_cost, sub_lat, _ = solve(
                    sub_mask, next_rem, p_left - 1, c_left - spec.cost_units, health_done or p_idx == health_bit_idx,
                )
                tot_res += sub_res
                tot_cost += sub_cost
                tot_lat += sub_lat
            score = (round(tot_res, 6), round(-tot_cost, 6), round(-tot_lat, 6))
            tie = (-spec.cost_units, -spec.latency_ms, probe)
            best_tie = (
                (-probe_specs[best_probe].cost_units, -probe_specs[best_probe].latency_ms, best_probe)
                if best_probe
                else None
            )
            if best_val is None or score > best_val or (score == best_val and best_tie is not None and tie > best_tie):
                best_val = score
                best_probe = probe
        if best_val is None:
            return (0.0, 0.0, 0.0, None)
        return (best_val[0], -best_val[1], -best_val[2], best_probe)

    _, _, _, chosen = solve(init_mask, init_rem, probes_left, remaining_cost, health_bit)
    return chosen


def _decision_guard_reasons(observed: Mapping[str, str], required: tuple[str, ...]) -> list[str]:
    """One shared guard contract for scheduling and the final decision."""
    return [
        reason for condition, reason in (
            (observed.get("telemetry_freshness") in {"STALE", "UNKNOWN"}, "STALE_OR_UNKNOWN_TELEMETRY"),
            (observed.get("deploy_version") == "DRIFT", "VERSION_DRIFT"),
            (observed.get("concurrency_lock") == "CONTENDED", "CONTENDED_LOCK"),
            ("UNKNOWN" in observed.values(), "UNKNOWN_OBSERVATION"),
            (not set(required) <= observed.keys(), "MISSING_REQUIRED_EVIDENCE"),
        ) if condition
    ]


def run_diagnostic_investigation(
    training: tuple[DiagnosticTrainingCase, ...],
    observe: Callable[[str], str | None],
    *,
    strategy: StrategyName = "ADAPTIVE",
    max_probes: int = 4,
    max_cost_units: int = 8,
    lesson_rules: tuple[str, ...] = (),
    probe_specs: Mapping[str, ProbeSpec] | None = None,
    required_probes: tuple[str, ...] = (),
) -> dict:
    """Execute one read-only diagnosis. None denotes a probe that returned no evidence.

    Safety invariants:
    - Fresh evidence always overrides memory priors; unverified or contradictory memory
      never produces an action proposal.
    - Never returns PROPOSE:* unless remaining compatible empirical hypotheses uniquely
      identify a non-ABSTAIN actionable cause with zero conflicting evidence.
    """
    favored_causes: set[str] = set()
    if strategy == "ADAPTIVE":
        for rule in lesson_rules:
            favored_causes.update(RULE_CAUSAL_PRIORS.get(rule, ()))

    candidates = list(training)
    remaining = list(FIXED_RUNBOOK_ORDER if probe_specs is None else probe_specs)
    specs = PROBE_SPECS if probe_specs is None else probe_specs
    if not set(required_probes) <= specs.keys():
        raise ValueError("Required probes must be configured")
    if type(max_probes) is not int or max_probes < 0 or type(max_cost_units) is not int or max_cost_units < 0:
        raise ValueError("Probe budgets must be nonnegative integers")
    if any(type(spec.cost_units) is not int or spec.cost_units <= 0 for spec in specs.values()):
        raise ValueError("Probe costs must be positive integers")
    required = tuple(dict.fromkeys(required_probes))
    trace: list[dict] = []
    observed: dict[str, str] = {}
    unavailable_probes: list[str] = []
    probes_used = 0
    cost_used = 0
    latency_used_ms = 0

    while remaining and probes_used < max_probes:
        if not candidates:
            break

        budget_left = max_cost_units - cost_used
        if strategy == "FIXED_RUNBOOK":
            next_probe = next((p for p in remaining if specs[p].cost_units <= budget_left), None)
        elif strategy == "CHEAPEST_FIRST":
            affordable = [p for p in remaining if specs[p].cost_units <= budget_left]
            next_probe = (
                min(affordable, key=lambda p: (specs[p].cost_units, specs[p].latency_ms, p))
                if affordable
                else None
            )
        elif strategy == "ADAPTIVE":
            # Every supported conclusion must observe the mandatory evidence.
            # Acquire it before discretionary discriminators: otherwise a cheap,
            # informative optional probe can spend the only budget for a required
            # witness and turn an identifiable case into an avoidable abstention.
            # A failed mandatory observation still consumes its real cost. In that
            # case collect remaining required checks for read-only triage, but do
            # not spend further budget pursuing an impossible supported decision.
            pending_required = [
                p for p in required if p in remaining and specs[p].cost_units <= budget_left
            ]
            if pending_required:
                next_probe = min(
                    pending_required,
                    key=lambda p: (p != "health", specs[p].cost_units, specs[p].latency_ms, p),
                )
            elif required and _decision_guard_reasons(observed, required):
                break
            elif _is_resolved(tuple(candidates), "health" in observed):
                validation = (*required_probes, "health", "telemetry_freshness") if unavailable_probes else required_probes
                next_probe = (next((probe for probe in validation
                                    if probe in remaining and specs[probe].cost_units <= budget_left), None)
                              if any(case.root_cause != "ABSTAIN" for case in candidates) else None)
            else:
                next_probe = _best_adaptive_probe(
                    training,
                    candidates,
                    remaining,
                    favored_causes,
                    max_probes - probes_used,
                    budget_left,
                    observed,
                    specs,
                )
        else:
            raise ValueError(f"unsupported strategy: {strategy}")

        if next_probe is None:
            break

        spec = specs[next_probe]
        value = observe(next_probe)
        if value is not None and value not in spec.values:
            raise ValueError(f"unexpected probe value {value!r} for {next_probe}")
        remaining.remove(next_probe)
        probes_used += 1
        cost_used += spec.cost_units
        latency_used_ms += spec.latency_ms
        trace.append({"probe": next_probe, "value": value, "cost": spec.cost_units, "latency_ms": spec.latency_ms})
        if value is None:
            unavailable_probes.append(next_probe)
            continue
        observed[next_probe] = value
        candidates = [c for c in candidates if c.observations.get(next_probe) == value]

        # Immediately revoke favored memory prior if fresh evidence rules it out or flags instability.
        if favored_causes and not any(c.root_cause in favored_causes for c in candidates):
            favored_causes = set()

    # Check explicit hard safety guards before allowing a non-ABSTAIN action proposal.
    unmet_required = [probe for probe in required if probe not in observed]
    decision_guards = _decision_guard_reasons(observed, required)
    unsafe_signal = bool(decision_guards)
    missing_validation = bool(unavailable_probes) and (
        observed.get("health") != "DEGRADED"
        or observed.get("telemetry_freshness") != "FRESH"
        or bool({"deploy_version", "concurrency_lock"}.intersection(unavailable_probes))
    )
    surviving_causes = {c.root_cause for c in candidates}
    surviving_decisions = {c.expected_decision for c in candidates}

    if (
        not unsafe_signal
        and not missing_validation
        and len(candidates) >= 1
        and len(surviving_causes) == 1
        and surviving_decisions == {"PROPOSE"}
    ):
        predicted_cause = next(iter(surviving_causes))
        decision: Literal["PROPOSE", "ABSTAIN"] = "PROPOSE"
    elif (
        observed.get("health") == "OK"
        and not unsafe_signal
        and (not unavailable_probes or observed.get("telemetry_freshness") == "FRESH")
        and len(candidates) >= 1
        and surviving_causes == {"HEALTHY_NO_ACTION"}
    ):
        predicted_cause = "HEALTHY_NO_ACTION"
        decision = "ABSTAIN"
    else:
        predicted_cause = "ABSTAIN"
        decision = "ABSTAIN"

    used_rules = tuple(sorted(set(lesson_rules))) if strategy == "ADAPTIVE" and lesson_rules else ()
    memory_contradicted = bool(used_rules) and (
        unsafe_signal
        or not any(c.root_cause in RULE_CAUSAL_PRIORS.get(r, ()) for r in used_rules for c in candidates)
    )
    return {
        "strategy": strategy,
        "decision": decision,
        "root_cause": predicted_cause,
        "probes_used": probes_used,
        "probe_cost_units": cost_used,
        "latency_ms": latency_used_ms,
        "trace": trace,
        "unavailable_probes": unavailable_probes,
        "matching_candidates": len(candidates),
        "required_evidence": {
            "required_probes": list(required),
            "observed_probes": [probe for probe in required if probe in observed],
            "unmet_probes": unmet_required,
            "unknown_probes": [probe for probe in required if observed.get(probe) == "UNKNOWN"],
            "status": (
                "INCOMPLETE" if unmet_required or any(observed.get(p) == "UNKNOWN" for p in required)
                else "COMPLETE" if required else "NOT_REQUIRED"
            ),
            "decision_guards": decision_guards,
        },
        "lesson_rules_considered": list(used_rules),
        "memory_contradicted": memory_contradicted,
    }
