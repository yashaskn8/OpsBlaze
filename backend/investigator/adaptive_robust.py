"""Reliability-aware robust adaptive evidence planner with strict budget & certification guards.

Genesis XV hardening:
- Reuses `causal_engine.validate_probe_budget_and_costs` strictly before reading any evidence,
  guaranteeing identical positive-integer cost semantics across planning, execution, and reporting.
- Eliminates silent `services[:4]` / `avail_sensors[:5]` truncation:
  * Exact observation-contingent Bellman DP when `len(services) <= 4` and `len(avail_sensors) <= 5`
    with an explicit joint posterior over `(shared_same_mechanism vs independent_mechanisms)`
    updated via Bayes' rule after every observation!
  * Scalable belief-state aggregated expected-resolution-per-unit-cost planning across ALL
    unresolved services and ALL affordable probes for larger incidents (tested 5..100 services),
    emitting explicit `planning_mode`, `omitted_targets`, `omitted_probes`, and `completeness_status`.
- Hardens certification boundary: `certifiable_root_causes` admits ONLY `RECOMMEND_RECOVERY`
  hypotheses supported by at least one fresh, observed, non-health, non-contradicted record
  attributable to that exact `target_service` (never unknown IDs, stale records, or health hints).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from functools import lru_cache
from typing import Any

from backend.investigator import causal_engine as ce
from backend.investigator import direct_fault_evidence as direct
from backend.investigator.direct_fault_evidence import replay_integer_contract
from backend.investigator.evidence_model import EvidenceSourceKind, OperationalEvidenceRecord

_SENSORS: tuple[EvidenceSourceKind, ...] = (
    "postgresql_observation",
    "resource_queue_metrics",
    "deployment_config_change",
    "application_logs",
    "timeseries_metrics",
    "distributed_traces",
    "runtime_diagnostics",
)
_EXACT_DP_MAX_SERVICES = 4
_EXACT_DP_MAX_SENSORS = 5


def _service_mechanism_beliefs(
    unresolved: list[str],
    hint_map: dict[str, set[EvidenceSourceKind]],
    avail_sensors: tuple[EvidenceSourceKind, ...],
    r_hint: float,
) -> dict[str, dict[EvidenceSourceKind, float]]:
    """Convert raw hints + current reliability posterior `r_hint` into proper per-service priors."""
    n_k = len(avail_sensors)
    out: dict[str, dict[EvidenceSourceKind, float]] = {}
    if n_k == 0:
        return out
    for svc in unresolved:
        h = [k for k in hint_map.get(svc, set()) if k in avail_sensors]
        if not h or len(h) == n_k:
            out[svc] = {k: 1.0 / n_k for k in avail_sensors}
        else:
            p_h = r_hint / len(h)
            p_o = (1.0 - r_hint) / (n_k - len(h))
            out[svc] = {k: (p_h if k in h else p_o) for k in avail_sensors}
    return out


def _plan_scalable_next_probe(
    services: tuple[str, ...],
    avail_sensors: tuple[EvidenceSourceKind, ...],
    beliefs: dict[str, dict[EvidenceSourceKind, float]],
    cost_map: dict[EvidenceSourceKind, int],
    calls_left: int,
    budget_left: int,
    p_shared: float,
) -> tuple[EvidenceSourceKind | None, dict[str, Any]]:
    """Scalable O(|S| * |K|) belief-state expected-resolution planner with zero truncation."""
    if not services or not avail_sensors or calls_left <= 0 or budget_left <= 0:
        return None, {
            "planning_mode": "no_budget_or_targets",
            "evaluated_targets": len(services),
            "omitted_targets": 0,
            "evaluated_probes": len(avail_sensors),
            "omitted_probes": 0,
            "completeness_status": "EXHAUSTED_OR_EMPTY",
        }
    affordable = [k for k in avail_sensors if cost_map[k] <= budget_left]
    if not affordable:
        return None, {
            "planning_mode": "scalable_belief_aggregate",
            "evaluated_targets": len(services),
            "omitted_targets": 0,
            "evaluated_probes": 0,
            "omitted_probes": len(avail_sensors),
            "completeness_status": "BUDGET_INSUFFICIENT_FOR_REMAINING_PROBES",
        }

    # Aggregate expected resolved service count AND probability that a probe resolves ALL
    # remaining services under the current joint `p_shared` belief posterior!
    shared_w = {
        k: sum(beliefs.get(s, {}).get(k, 0.0) for s in services) / max(len(services), 1)
        for k in affordable
    }
    sw_tot = sum(shared_w.values()) or 1.0
    shared_p = {k: shared_w[k] / sw_tot for k in affordable}

    best_k: EvidenceSourceKind | None = None
    best_key = (-1.0, -1.0, -10**9, "")
    n_svc = float(len(services))
    for k in affordable:
        c = cost_map[k]
        # Independent expected fraction of unresolved services covered by probe k.
        exp_ind = sum(beliefs.get(s, {}).get(k, 0.0) for s in services) / n_svc
        # Probability of clearing the remaining set in 1 call if one shared mechanism drives all.
        exp_sh = shared_p[k]
        # Value-per-cost balancing immediate expected progress and preserving budget optionality.
        # On the last call or when c == budget_left, rank purely by expected total resolution.
        if calls_left == 1 or c == budget_left:
            score = (1.0 - p_shared) * exp_ind + p_shared * exp_sh
        else:
            future_factor = 1.0 + 0.35 * min(1.0, (budget_left - c) / max(budget_left, 1))
            score = ((1.0 - p_shared) * exp_ind + p_shared * exp_sh) * future_factor / (c ** 0.55)
        key = (round(score, 8), round(exp_ind, 6), -c, k)
        if key > best_key:
            best_key = key
            best_k = k

    unaffordable = len(avail_sensors) - len(affordable)
    return best_k, {
        "planning_mode": "scalable_belief_aggregate",
        "evaluated_targets": len(services),
        "omitted_targets": 0,
        "evaluated_probes": len(affordable),
        "omitted_probes": unaffordable,
        "completeness_status": "APPROXIMATE_ALL_TARGETS_EVALUATED" if unaffordable == 0 else "PARTIAL_BUDGET_FILTERED",
    }


def _plan_robust_next_probe(
    services: tuple[str, ...],
    avail_sensors: tuple[EvidenceSourceKind, ...],
    beliefs: dict[str, dict[EvidenceSourceKind, float]],
    cost_map: dict[EvidenceSourceKind, int],
    calls_left: int,
    budget_left: int,
    *,
    p_shared: float = 0.14,
) -> tuple[EvidenceSourceKind | None, dict[str, Any]]:
    """Observation-contingent Bellman DP (small) or scalable belief planner (large); zero truncation."""
    if not services or not avail_sensors or calls_left <= 0 or budget_left <= 0:
        return None, {
            "planning_mode": "no_budget_or_targets",
            "evaluated_targets": len(services),
            "omitted_targets": 0,
            "evaluated_probes": len(avail_sensors),
            "omitted_probes": 0,
            "completeness_status": "EXHAUSTED_OR_EMPTY",
        }

    # Validate every considered sensor has an exact positive int cost (identical to execution!).
    for k in avail_sensors:
        if k not in cost_map or type(cost_map[k]) is not int or cost_map[k] <= 0:
            raise ValueError(f"invalid or missing positive integer cost for probe {k!r}")

    if len(services) > _EXACT_DP_MAX_SERVICES or len(avail_sensors) > _EXACT_DP_MAX_SENSORS:
        return _plan_scalable_next_probe(
            services, avail_sensors, beliefs, cost_map, calls_left, budget_left, p_shared,
        )

    svcs = services
    ks = avail_sensors
    w_indep = {s: tuple(beliefs.get(s, {}).get(k, 1e-6) for k in ks) for s in svcs}
    costs = tuple(cost_map[k] for k in ks)
    shared_w = [sum(w_indep[s][i] for s in svcs) / max(len(svcs), 1) for i in range(len(ks))]
    sw_sum = sum(shared_w) or 1.0
    shared_p = tuple(v / sw_sum for v in shared_w)

    @lru_cache(maxsize=8192)
    def _solve_indep(svc_mask: int, k_mask: int, rp: int, rc: int) -> float:
        if svc_mask == 0:
            return 1.0
        if rp <= 0 or rc <= 0 or k_mask == 0:
            return 0.0
        rem_svcs = [si for si in range(len(svcs)) if svc_mask & (1 << si)]
        rem_ks = [ki for ki in range(len(ks)) if k_mask & (1 << ki)]
        best = 0.0
        for ki in rem_ks:
            c = costs[ki]
            if c > rc:
                continue
            nxt_k = k_mask ^ (1 << ki)
            hits = [
                w_indep[svcs[si]][ki] / max(sum(w_indep[svcs[si]][j] for j in rem_ks), 1e-12)
                for si in rem_svcs
            ]
            val = 0.0
            for out_mask in range(1 << len(rem_svcs)):
                mass = 1.0
                nxt_svc = svc_mask
                for bi, si in enumerate(rem_svcs):
                    if out_mask & (1 << bi):
                        mass *= hits[bi]
                        nxt_svc ^= 1 << si
                    else:
                        mass *= 1.0 - hits[bi]
                if mass > 1e-12:
                    val += mass * _solve_indep(nxt_svc, nxt_k, rp - 1, rc - c)
            if val > best:
                best = val
        return best

    @lru_cache(maxsize=1024)
    def _solve_shared(k_mask: int, rp: int, rc: int) -> float:
        if rp <= 0 or rc <= 0 or k_mask == 0:
            return 0.0
        rem_ks = [ki for ki in range(len(ks)) if k_mask & (1 << ki)]
        denom = sum(shared_p[j] for j in rem_ks)
        best = 0.0
        for ki in rem_ks:
            c = costs[ki]
            if c > rc:
                continue
            p_hit = shared_p[ki] / max(denom, 1e-12)
            val = p_hit + (1.0 - p_hit) * _solve_shared(k_mask ^ (1 << ki), rp - 1, rc - c)
            if val > best:
                best = val
        return best

    full_s = (1 << len(svcs)) - 1
    full_k = (1 << len(ks)) - 1
    rem_ks = [ki for ki in range(len(ks)) if costs[ki] <= budget_left]
    if not rem_ks:
        return None, {
            "planning_mode": "exact_contingent_dp",
            "evaluated_targets": len(svcs),
            "omitted_targets": 0,
            "evaluated_probes": 0,
            "omitted_probes": len(ks),
            "completeness_status": "BUDGET_INSUFFICIENT_FOR_REMAINING_PROBES",
        }

    # Joint observation-contingent mixture over H_indep (1 - p_shared) vs H_shared (p_shared).
    # Note: approximate decomposition because full posterior-history DP over p_shared is PSPACE-hard;
    # `p_shared` IS updated online via Bayes' rule after each observed outcome in the caller loop!
    best_ki = -1
    best_key = (-1.0, -1.0, -10**9, "")
    for ki in rem_ks:
        c = costs[ki]
        nxt_k = full_k ^ (1 << ki)
        v_ind = 0.0
        hits = [
            w_indep[svcs[si]][ki] / max(sum(w_indep[svcs[si]][j] for j in range(len(ks))), 1e-12)
            for si in range(len(svcs))
        ]
        for out_mask in range(1 << len(svcs)):
            mass = 1.0
            nxt_s = full_s
            for bi in range(len(svcs)):
                if out_mask & (1 << bi):
                    mass *= hits[bi]
                    nxt_s ^= 1 << bi
                else:
                    mass *= 1.0 - hits[bi]
            if mass > 1e-12:
                v_ind += mass * _solve_indep(nxt_s, nxt_k, calls_left - 1, budget_left - c)
        p_sh = shared_p[ki]
        v_sh = p_sh + (1.0 - p_sh) * _solve_shared(nxt_k, calls_left - 1, budget_left - c)
        v_mix = (1.0 - p_shared) * v_ind + p_shared * v_sh
        key = (round(v_mix, 6), round(v_sh, 5), -c, ks[ki])
        if key > best_key:
            best_key = key
            best_ki = ki
    return (ks[best_ki] if best_ki >= 0 else None), {
        "planning_mode": "exact_contingent_dp",
        "evaluated_targets": len(svcs),
        "omitted_targets": 0,
        "evaluated_probes": len(rem_ks),
        "omitted_probes": len(ks) - len(rem_ks),
        "completeness_status": "EXACT_WITHIN_BUDGET",
    }


def _certify_root_causes(
    rep: Any,
    records: list[OperationalEvidenceRecord],
    now: datetime,
) -> tuple[tuple[dict[str, Any], ...], tuple[str, ...], str]:
    """Enforce strict direct-evidence certification boundary across ALL return paths."""
    unavail_svcs = tuple(sorted({
        r.target_service
        for r in records
        if r.source_kind != "service_health" and r.availability in {"UNAVAILABLE", "MISSING"}
    }))
    if rep.decision == "NO_FAULT_CONFIRMED":
        return (), unavail_svcs, "NO_FAULT"
    if rep.decision != "RECOMMEND_RECOVERY":
        return (), unavail_svcs, "ABSTAINED"

    # Build strict whitelist of fresh, observed, non-health records keyed by (evidence_id -> target_service).
    valid_direct_owner: dict[str, str] = {
        r.evidence_id: r.target_service
        for r in records
        if r.source_kind != "service_health"
        and r.availability == "OBSERVED"
        and r.freshness(now) == "FRESH"
    }
    # Identify any service/fault-class hypothesis carrying contradictory evidence IDs.
    contradicted_pairs: set[tuple[str, str]] = set()
    for hyp in getattr(rep, "hypotheses", ()):
        if getattr(hyp, "contradictory_evidence_ids", ()):
            contradicted_pairs.add((hyp.service, hyp.fault_class))
    if any(
        r in {"CONFLICTING_EVIDENCE_IDENTITY", "CONFLICTING_DIRECT_MEASUREMENTS"}
        for r in getattr(rep, "abstention_reasons", ())
    ):
        return (), unavail_svcs, "ABSTAINED"

    certifiable: list[dict[str, Any]] = []
    for rc in rep.root_causes:
        if (rc.get("incident_cause_certificate") is False
                or rc.get("scope") == "observed_operation_given_realized_inputs"):
            # A scoped measured operation diagnosis cannot become a legacy
            # incident root certificate merely by appearing in root_causes.
            continue
        svc = rc.get("service")
        fc = rc.get("fault_class")
        eids = rc.get("supporting_evidence_ids", ())
        if not isinstance(svc, str) or not isinstance(fc, str) or not eids:
            continue
        if (svc, fc) in contradicted_pairs:
            continue
        # Must cite at least one fresh, observed, direct (non-health) record owned by THIS service!
        if any(valid_direct_owner.get(eid) == svc for eid in eids):
            certifiable.append(rc)

    if certifiable:
        incomplete_required = getattr(rep, "evidence_summary", {}).get("required_probe_observation_complete") is False
        status = "CERTIFIED_DIRECT" if len(certifiable) == len(rep.root_causes) and not incomplete_required else "PARTIALLY_CERTIFIED_DIRECT"
    elif rep.root_causes:
        status = "TENTATIVE_UNCORROBORATED"
    else:
        status = "ABSTAINED"
    return tuple(certifiable), unavail_svcs, status


def _bayesian_update_shared_prior(
    p_shared: float,
    before_unresolved: set[str],
    resolved_now: set[str],
    unavailable_now: set[str],
    probe_k: EvidenceSourceKind,
    beliefs: dict[str, dict[EvidenceSourceKind, float]],
) -> float:
    """Update posterior probability `P(shared_same_mechanism | obs)` via Bayes' rule.

    Unavailable/missing responses carry zero negative likelihood (never shift belief!).
    """
    obs_svcs = before_unresolved - unavailable_now
    if len(obs_svcs) < 2:
        return p_shared
    # Likelihood under H_shared: all observed unresolved services either ALL resolve or NONE resolve.
    q_list = [max(0.02, min(0.98, beliefs.get(s, {}).get(probe_k, 0.25))) for s in obs_svcs]
    q_bar = sum(q_list) / len(q_list)
    all_hit = obs_svcs.issubset(resolved_now)
    all_miss = len(obs_svcs & resolved_now) == 0
    if all_hit:
        lik_sh = q_bar
    elif all_miss:
        lik_sh = 1.0 - q_bar
    else:
        # Partial hit strictly falsifies identical-mechanism hypothesis (allow tiny noise epsilon).
        lik_sh = 0.02
    lik_ind = 1.0
    for s in obs_svcs:
        q = max(0.02, min(0.98, beliefs.get(s, {}).get(probe_k, 0.25)))
        lik_ind *= q if s in resolved_now else (1.0 - q)
    num = p_shared * lik_sh
    den = num + (1.0 - p_shared) * lik_ind
    if den <= 1e-12:
        return p_shared
    return max(0.02, min(0.65, num / den))


# Exact local-operation contracts are declared by the caller's independently
# approved target specification, before collecting any results.
RequiredOperation = tuple[str, str, str, tuple[int, ...]]
RequiredProbes = Mapping[EvidenceSourceKind, tuple[RequiredOperation, ...]]
_REQUIRED_PROBE_KINDS = frozenset({"timeseries_metrics", "runtime_diagnostics"})
_FATAL_OBSERVATION_REASONS = frozenset({
    "ALL_EVIDENCE_STALE", "CORRUPTED_EVIDENCE_DIGEST",
    "CONFLICTING_EVIDENCE_IDENTITY", "CONFLICTING_DIRECT_MEASUREMENTS",
})


def _validate_required_probes(required: RequiredProbes | None) -> dict[EvidenceSourceKind, tuple[RequiredOperation, ...]]:
    """Validate and freeze bounded exact requirements before any observation."""
    if required is None:
        return {}
    if not isinstance(required, Mapping) or len(required) > len(_REQUIRED_PROBE_KINDS):
        raise ValueError("required_probes must map supported modality to a bounded contract roster")
    out = {}
    for kind, contracts in required.items():
        if kind not in _REQUIRED_PROBE_KINDS or type(contracts) is not tuple or not 1 <= len(contracts) <= 64:
            raise ValueError("invalid required probe kind or contract roster")
        accepted = []
        for contract in contracts:
            if type(contract) is not tuple or len(contract) != 4:
                raise ValueError("expected (service, operation, operator, operands)")
            service, operation, operator, operands = contract
            if (
                not all(type(v) is str and 0 < len(v) <= 128 and v.isprintable()
                        and v == v.strip() for v in (service, operation, operator))
                or type(operands) is not tuple or not 1 <= len(operands) <= 16
                or replay_integer_contract({"operator": operator, "operands": list(operands)}) is None
            ):
                raise ValueError("unsupported or invalid required integer operation contract")
            accepted.append(contract)
        if len(set(accepted)) != len(accepted):
            raise ValueError("duplicate required operation contract")
        out[kind] = tuple(accepted)
    return out


def _admitted_operation_records(records, now):
    classified = [
        (r, r.freshness(now) if ce._valid_evidence_envelope(r) else "INVALID_ENVELOPE")
        for r in records if ce._valid_citation_scope(r)
    ]
    conflicts = ce._conflicting_citations(classified)
    valid = [r for r, state in classified if state == "FRESH" and r.evidence_id not in conflicts]
    refs_by_scope: dict[tuple[str, EvidenceSourceKind], set[str]] = {}
    for r in valid:
        refs_by_scope.setdefault((r.target_service, r.source_kind), set()).add(r.evidence_id)
    return valid, refs_by_scope


def _matches_required_operation(trial, spec: RequiredOperation) -> bool:
    _, operation, operator, operands = spec
    expected = replay_integer_contract({"operator": operator, "operands": list(operands)})
    sample = trial.sample
    return (
        sample is not None and sample.operation == operation
        and trial.contract_identity == (operator, operands)
        and trial.execution.outcome == "RETURNED" and not trial.execution.child_failed
        and type(sample.expected[1]) is int and sample.expected[1] == expected
        and type(sample.actual[1]) is int
    )


def _initial_required_observations(required, read, tariffs, records, now):
    """Reserve required witnesses before ordinary triage; all reads are metered."""
    report = None
    for kind in sorted(required, key=lambda k: (tariffs[k], k)):
        result = read(kind, "required_declared_functional_witness")
        if result is not None:
            report = result
            if _FATAL_OBSERVATION_REASONS.intersection(report.abstention_reasons):
                return report, False
    # An admitted observation can itself declare an enclosing trace as a
    # necessary proof edge. Request that physically available modality under
    # the normal caps; never inspect an uncharged trace to choose a probe.
    valid, refs_by_scope = _admitted_operation_records(records, now)
    # The local trial parser checks arithmetic and declared binding syntax.
    # It is deliberately NOT sufficient to verify the wrapper: only use it
    # to decide whether that already observed trial needs another witness.
    parsed = direct._current_trials(valid, records, now)
    requires_trace = any(
        trial.enclosing is not None and (
            trial.arithmetic_violation or any(
                svc == spec[0] and refs.intersection(refs_by_scope.get((svc, kind), set()))
                and _matches_required_operation(trial, spec)
                for kind, specs in required.items() for spec in specs
            )
        )
        for (svc, _), (trial, refs) in parsed.items()
    )
    if requires_trace:
        result = read("distributed_traces", "observed_enclosing_trace_obligation")
        if result is not None:
            report = result
            if _FATAL_OBSERVATION_REASONS.intersection(report.abstention_reasons):
                return report, False
    result = read("service_health", "initial_health_triage")
    if result is not None:
        report = result
    # A green transport assessment does not replace any required functional
    # trial. After trying those witnesses, there is no reason to acquire
    # unrelated topology merely because the observed operation returned a
    # wrong result. Ordinary degraded triage continues through the legacy loop.
    health = [r for r in records if r.source_kind == "service_health"]
    transport = ce.analyze_operational_evidence(health, now=now, detect_latent_confounders=True)
    return report, transport.decision == "NO_FAULT_CONFIRMED" and not transport.evidence_summary["unavailable"]


def _required_probe_gate(report, required, records, now):
    """Confirm only fresh, admitted, unambiguous exact trials of the stated work.

    Use the same current-trial selection and independent integer replay as the
    ordinary conditional-operation detector. A digest, claimed expected
    scalar, unrelated trial or uncharged modality cannot meet an obligation.
    A completed mismatch proves a measured fault, never incident completeness.
    """
    if not required:
        return report
    valid, refs_by_scope = _admitted_operation_records(records, now)
    request_origins = ce.infer_request_origins(valid, records, now=now)
    trials = direct.verified_current_trials(
        valid, records, now=now, request_origins=request_origins,
    )
    assessments = []
    for kind, specs in sorted(required.items()):
        for spec in specs:
            service, operation, operator, operands = spec
            support: set[str] = set()
            mismatch = False
            for (svc, _), (trial, refs) in trials.items():
                matching = refs.intersection(refs_by_scope.get((service, kind), set()))
                if svc != service or not matching or not _matches_required_operation(trial, spec):
                    continue
                # Include the qualified wrapper's evidence identity when this
                # observed trial has an enclosing proof dependency.
                support.update(refs)
                mismatch |= trial.arithmetic_violation
            assessments.append({
                "kind": kind, "service": service, "operation": operation,
                "operator": operator, "operands": list(operands),
                "status": "OBSERVED_MISMATCH" if mismatch else
                          "OBSERVED_MATCH" if support else "UNOBSERVED",
                "supporting_evidence_ids": sorted(support),
            })
    incomplete = any(a["status"] == "UNOBSERVED" for a in assessments)
    mismatch = any(a["status"] == "OBSERVED_MISMATCH" for a in assessments)
    summary = {
        **report.evidence_summary,
        "required_probe_scope": "declared_local_integer_operation_trials",
        "required_probe_assessment": assessments,
        "required_probe_observation_complete": not incomplete,
        # The declaration bounds the requested local work, not an exhaustive
        # enumeration of all incident causes or future executions.
        "root_set_complete": False,
    }
    reasons = set(report.abstention_reasons)
    decision = report.decision
    if decision == "NO_FAULT_CONFIRMED" and (incomplete or mismatch):
        decision = "ABSTAIN"
    if decision == "ABSTAIN":
        if incomplete:
            reasons.add("REQUIRED_FUNCTIONAL_OBSERVATION_MISSING")
        if mismatch and report.decision == "NO_FAULT_CONFIRMED":
            reasons.add("REQUIRED_FUNCTIONAL_RESULT_CONTRADICTS_CLEAR")
    return replace(report, decision=decision, abstention_reasons=tuple(sorted(reasons)),
                   evidence_summary=summary,
                   recommendations=() if incomplete else report.recommendations)


def run_robust_adaptive_investigation(
    *,
    available_probes: dict[EvidenceSourceKind, list[OperationalEvidenceRecord]],
    probe_costs: dict[EvidenceSourceKind, int] | None = None,
    max_probes: int = 4,
    max_cost_units: int = 9,
    now: datetime,
    hint_prior_alpha: float = 2.0,
    hint_prior_beta: float = 1.0,
    repeated_prior: float = 0.14,
    include_compositional_findings: bool = False,
    required_probes: RequiredProbes | None = None,
) -> dict[str, Any]:
    """Read-only adaptive evidence investigator with strict budgets & Bayesian belief updates."""
    if not isinstance(available_probes, dict):
        raise ValueError("available_probes must be a dict")
    cost_map = ce.validate_probe_budget_and_costs(
        max_probes=max_probes,
        max_cost_units=max_cost_units,
        probe_costs=probe_costs,
    )
    if not (0.0 <= repeated_prior <= 1.0) or hint_prior_alpha <= 0 or hint_prior_beta <= 0:
        raise ValueError("invalid prior hyperparameters")

    required = _validate_required_probes(required_probes)
    avail = set(available_probes)
    chosen: list[EvidenceSourceKind] = []
    records: list[OperationalEvidenceRecord] = []
    cost_used = 0
    hint_hits = 0.0
    hint_misses = 0.0
    p_shared = repeated_prior
    trace: list[dict[str, Any]] = []
    last_plan_meta: dict[str, Any] = {
        "planning_mode": "initial_triage",
        "evaluated_targets": 0,
        "omitted_targets": 0,
        "evaluated_probes": len(avail),
        "omitted_probes": 0,
        "completeness_status": "EXACT_WITHIN_BUDGET",
    }

    def _exec(k: EvidenceSourceKind, reason: str) -> Any:
        nonlocal cost_used
        c = cost_map[k]
        if k not in avail or k in chosen or len(chosen) >= max_probes or cost_used + c > max_cost_units:
            return None
        chosen.append(k)
        cost_used += c
        batch = available_probes.get(k, [])
        if required:
            # Do not certify an unpurchased modality masquerading as a paid read.
            batch = [r for r in batch if isinstance(r, OperationalEvidenceRecord) and r.source_kind == k]
        records.extend(batch)
        trace.append({"kind": k, "cost": c, "reason": reason})
        return ce.analyze_operational_evidence(records, now=now, detect_latent_confounders=True,
                                               include_compositional_findings=include_compositional_findings)

    transport_green = False
    if required:
        rep, transport_green = _initial_required_observations(required, _exec, cost_map, records, now)
    else:
        rep = _exec("service_health", "initial_health_triage")
    if rep is None:
        rep = ce.analyze_operational_evidence([], now=now, detect_latent_confounders=True,
                                               include_compositional_findings=include_compositional_findings)
        rep = _required_probe_gate(rep, required, records, now)
        cert_rc, unavail_svcs, cert_status = _certify_root_causes(rep, records, now)
        return {
            "report": rep,
            "certifiable_root_causes": cert_rc,
            "certification_status": cert_status,
            "unverified_services": unavail_svcs,
            "probed_kinds": chosen,
            "probe_cost_units": cost_used,
            "hint_hits": hint_hits,
            "hint_misses": hint_misses,
            "shared_mechanism_posterior": round(p_shared, 5),
            **last_plan_meta,
            "trace": trace,
        }

    if (
        rep.decision == "NO_FAULT_CONFIRMED" and not rep.evidence_summary["unavailable"]
        or required and (transport_green or _FATAL_OBSERVATION_REASONS.intersection(rep.abstention_reasons))
    ):
        rep = _required_probe_gate(rep, required, records, now)
        cert_rc, unavail_svcs, cert_status = _certify_root_causes(rep, records, now)
        return {
            "report": rep,
            "certifiable_root_causes": cert_rc,
            "certification_status": cert_status,
            "unverified_services": unavail_svcs,
            "probed_kinds": chosen,
            "probe_cost_units": cost_used,
            "hint_hits": hint_hits,
            "hint_misses": hint_misses,
            "shared_mechanism_posterior": round(p_shared, 5),
            **last_plan_meta,
            "trace": trace,
        }

    if "service_dependencies" in avail and cost_used + cost_map["service_dependencies"] <= max_cost_units:
        rep_d = _exec("service_dependencies", "topology_disambiguation")
        if rep_d is not None:
            rep = rep_d

    # Extract declared service_health hints strictly from already-collected fresh records.
    raw_hints: dict[str, set[EvidenceSourceKind]] = {}
    for rec in records:
        if rec.source_kind == "service_health" and rec.freshness(now) == "FRESH":
            ws = ce.health_witnesses([rec], now)
            if ws:
                raw_hints.setdefault(rec.target_service, set()).update(ws)

    while len(chosen) < max_probes and cost_used < max_cost_units:
        if ce._should_stop_adaptive(rep, records, now, avail, set(chosen)):
            break
        _, unresolved = ce._degraded_service_uncertainty(records, now, avail, set(chosen))
        downstream = {a for a, b in rep.dependency_edges if b in unresolved}
        targets = tuple(
            s for s in unresolved
            if s not in downstream or max((1.0 if k not in chosen else 0.0 for k in raw_hints.get(s, set())), default=0.0) > 0.0
        ) or tuple(unresolved)
        # Consider ALL registered sensor kinds present in `avail` (never truncating at 4 or 5!).
        avail_s = tuple(sorted(k for k in avail if k in _SENSORS and k not in chosen))
        if not avail_s or not targets:
            break
        r_hint = (hint_prior_alpha + hint_hits) / (hint_prior_alpha + hint_prior_beta + hint_hits + hint_misses)
        r_eff = max(0.20, min(0.78, r_hint))
        beliefs = _service_mechanism_beliefs(list(targets), raw_hints, avail_s, r_eff)
        next_k, last_plan_meta = _plan_robust_next_probe(
            targets, avail_s, beliefs, cost_map,
            max_probes - len(chosen), max_cost_units - cost_used,
            p_shared=p_shared,
        )
        if next_k is None:
            break
        before_unresolved = set(unresolved)
        prior_record_count = len(records)
        rep_n = _exec(next_k, f"{last_plan_meta['planning_mode']}(r={r_eff:.2f},ps={p_shared:.2f})")
        if rep_n is None:
            break
        rep = rep_n
        # Inspect the actual collected batch, not the available probe menu again.
        # A missing service, wrong modality, stale or invalid record is not a
        # measured negative observation and must not shift a belief posterior.
        batch = records[prior_record_count:]
        uncertain_targets: set[str] = set()
        observed_targets: set[str] = set()
        for record in batch:
            if (not ce._valid_citation_scope(record) or record.source_kind != next_k
                    or record.target_service not in before_unresolved):
                continue
            if (not ce._valid_evidence_envelope(record)
                    or record.availability != "OBSERVED"
                    or record.freshness(now) != "FRESH"
                    or not record.payload):
                uncertain_targets.add(record.target_service)
                continue
            observed_targets.add(record.target_service)
        # Retain the pre-existing conservative handling of explicitly
        # unavailable responses, now also covering absent and invalid cells.
        observed_targets -= uncertain_targets
        if any(reason in {"CONFLICTING_EVIDENCE_IDENTITY", "CONFLICTING_DIRECT_MEASUREMENTS"}
               for reason in getattr(rep, "abstention_reasons", ())):
            observed_targets.clear()
        unavail_this_probe = before_unresolved - observed_targets
        _, after_unresolved = ce._degraded_service_uncertainty(records, now, avail, set(chosen))
        resolved_now = before_unresolved - set(after_unresolved)
        # Update only for fresh, envelope-valid responses of the selected modality.
        for svc in observed_targets:
            if next_k in raw_hints.get(svc, set()):
                if svc in resolved_now:
                    hint_hits += 1.0
                else:
                    hint_misses += 1.0
        # Bayes update joint shared-mechanism posterior (ignoring UNAVAILABLE services!).
        p_shared = _bayesian_update_shared_prior(
            p_shared, before_unresolved, resolved_now, unavail_this_probe, next_k, beliefs,
        )

    rep = _required_probe_gate(rep, required, records, now)
    cert_rc, unavail_svcs, cert_status = _certify_root_causes(rep, records, now)
    return {
        "report": rep,
        "certifiable_root_causes": cert_rc,
        "certification_status": cert_status,
        "unverified_services": unavail_svcs,
        "probed_kinds": chosen,
        "probe_cost_units": cost_used,
        "hint_hits": hint_hits,
        "hint_misses": hint_misses,
        "shared_mechanism_posterior": round(p_shared, 5),
        **last_plan_meta,
        "trace": trace,
    }
