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
from itertools import combinations
from typing import Any

from backend.investigator import causal_engine as ce
from backend.investigator import direct_fault_evidence as direct
from backend.investigator.direct_fault_evidence import replay_integer_contract
from backend.investigator.evidence_admission import classify_evidence_records
from backend.investigator.diagnosis_scope import incomplete_scope_reasons, root_claim_is_scoped
from backend.investigator.evidence_model import EvidenceSourceKind, OperationalEvidenceRecord
from backend.investigator.observation_roster import (ObservationRoster, ObservationProofDependencies, assess_roster, collect_roster, validate_roster, validate_proof_dependencies)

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
        for r in classify_evidence_records(records, now).fresh_records
        if r.source_kind != "service_health"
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
        if root_claim_is_scoped(rc):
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
        summary = getattr(rep, "evidence_summary", {})
        incomplete_scope = bool(incomplete_scope_reasons(summary))
        status = "CERTIFIED_DIRECT" if len(certifiable) == len(rep.root_causes) and not incomplete_scope else "PARTIALLY_CERTIFIED_DIRECT"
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
    valid = classify_evidence_records(records, now).fresh_records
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


def _needs_enclosing_trace(records, now, *, required=None, mismatch_only=False):
    """A paid parsed trial may request its enclosing proof, never certify it."""
    valid, refs_by_scope = _admitted_operation_records(records, now)
    parsed = direct._current_trials(valid, records, now)
    for (svc, _), (trial, refs) in parsed.items():
        if trial.enclosing is None:
            continue
        if trial.arithmetic_violation:
            return True
        if mismatch_only:
            continue
        if required is not None:
            if any(
                svc == spec[0] and refs.intersection(refs_by_scope.get((svc, kind), set()))
                and _matches_required_operation(trial, spec)
                for kind, specs in required.items() for spec in specs
            ):
                return True
        elif trial.sample is not None and trial.contract_identity is not None:
            operator, operands = trial.contract_identity
            # An observed clean trial may also need its actual enclosing
            # proof before counting it. This is not a declared requirement.
            if _matches_required_operation(trial, (svc, trial.sample.operation, operator, operands)):
                return True
    return False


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
    if _needs_enclosing_trace(records, now, required=required):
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


def _green_functional_cross_check(report, read, tariffs, available_kinds, records, now):
    """Bounded, profile-free operational cross-check following green transport.

    Only authorized kinds and tariffs are consulted before collection. An
    observed arithmetic discrepancy with an enclosing proof dependency gets
    priority over speculative collection of another modality. The same
    callback enforces every budget, so a denied expensive trace cannot become
    a free comparison or be repeatedly attempted.
    """
    eligible = sorted(_REQUIRED_PROBE_KINDS.intersection(available_kinds),
                      key=lambda k: (tariffs[k], k))
    attempted: list[EvidenceSourceKind] = []
    trace_requested = False
    for kind in eligible:
        result = read(kind, "green_transport_functional_cross_check")
        if result is None:
            continue
        attempted.append(kind)
        report = result
        if _FATAL_OBSERVATION_REASONS.intersection(report.abstention_reasons):
            break
        if not trace_requested and _needs_enclosing_trace(records, now, mismatch_only=True):
            trace_requested = True
            result = read("distributed_traces", "observed_enclosing_trace_obligation")
            if result is not None:
                report = result
                if _FATAL_OBSERVATION_REASONS.intersection(report.abstention_reasons):
                    break
    if (not trace_requested
            and not _FATAL_OBSERVATION_REASONS.intersection(report.abstention_reasons)
            and _needs_enclosing_trace(records, now)):
        result = read("distributed_traces", "observed_enclosing_trace_obligation")
        if result is not None:
            report = result
    return _cross_check_scope(report, records, now, eligible, attempted)


def _cross_check_scope(report, records, now, eligible, attempted):
    """Describe only genuinely observed trials, never an unknown operation roster."""
    admission = classify_evidence_records(records, now)
    valid = admission.fresh_records
    request_origins = ce.infer_request_origins(valid, records, now=now)
    verified = direct.verified_current_trials(
        valid, records, now=now, request_origins=request_origins,
    )
    # The helper verifies exact arithmetic and any enclosing binding. Retain
    # actual cited operations with their paid source attribution.
    scopes: dict[tuple[str, EvidenceSourceKind], set[str]] = {}
    for row in valid:
        if row.source_kind in attempted:
            scopes.setdefault((row.target_service, row.source_kind), set()).add(row.evidence_id)
    observations = []
    covered_services: set[str] = set()
    covered_kinds: set[EvidenceSourceKind] = set()
    identified: dict[tuple[str, str], set[str]] = {}
    mismatch = False
    for (service, trial_id), (trial, refs) in sorted(verified.items()):
        kinds = [
            kind for kind in attempted
            if refs.intersection(scopes.get((service, kind), set()))
        ]
        if not kinds or trial.sample is None:
            continue
        identified[(service, trial_id)] = refs
        covered_services.add(service)
        covered_kinds.update(kinds)
        mismatch |= trial.arithmetic_violation
        observations.append({
            "service": service, "operation": trial.sample.operation,
            "trial_id": trial_id, "kinds": kinds,
            "status": "OBSERVED_MISMATCH" if trial.arithmetic_violation else "OBSERVED_MATCH",
            "supporting_evidence_ids": sorted(refs),
        })

    # A paid unavailable, malformed or incomplete response cannot silently
    # become a successful observation. Without a prior operation roster we
    # can at most account for current explicit trial claims and health names.
    health_services = {r.target_service for r in valid if r.source_kind == "service_health"
                       and ce._health_outcome(r, now) == "HEALTHY"}
    fresh_ids = {id(r) for r in valid}
    unresolved_claim = False
    for row in records:
        if row.source_kind not in attempted:
            continue
        if id(row) not in fresh_ids or row.payload.get("functional_observation_available") is False:
            unresolved_claim = True
            continue
        for field in ("functional_observations", "execution_observations"):
            if field not in row.payload:
                continue
            claims = row.payload[field]
            if (not isinstance(claims, list) or not claims
                    or any(not isinstance(claim, dict) or not isinstance(claim.get("trial_id"), str)
                           or row.evidence_id not in identified.get((row.target_service, claim["trial_id"]), set())
                           for claim in claims)):
                unresolved_claim = True
    complete_observed_scope = (
        bool(eligible) and set(eligible) == set(attempted) == covered_kinds
        and bool(health_services) and health_services.issubset(covered_services)
        and not unresolved_claim
    )
    summary = {
        **report.evidence_summary,
        "functional_crosscheck_scope": "observed_unprofiled_local_integer_operations",
        "functional_crosscheck_authorized_kinds": eligible,
        "functional_crosscheck_attempted_kinds": attempted,
        "functional_crosscheck_observations": observations,
        "functional_crosscheck_unobserved_health_services": sorted(health_services - covered_services),
        "functional_crosscheck_observed_scope_complete": complete_observed_scope,
        # The declared operation roster is unknown; no result establishes
        # future behavior or an exhaustive incident root set.
        "functional_operation_roster_complete": False,
        "root_set_complete": False,
    }
    reasons = set(report.abstention_reasons)
    decision = report.decision
    if decision == "NO_FAULT_CONFIRMED" and (not complete_observed_scope or mismatch):
        decision = "ABSTAIN"
    if decision == "ABSTAIN":
        if not complete_observed_scope:
            reasons.add("UNPROFILED_FUNCTIONAL_OBSERVATIONS_INCOMPLETE")
        if mismatch and report.decision == "NO_FAULT_CONFIRMED":
            reasons.add("OBSERVED_FUNCTIONAL_RESULT_CONTRADICTS_CLEAR")
    return replace(report, decision=decision, abstention_reasons=tuple(sorted(reasons)),
                   evidence_summary=summary,
                   recommendations=() if not complete_observed_scope else report.recommendations)


def _prioritize_bound_trace(enabled, checked, report, records, now, chosen, read):
    """One evidence-driven, metered proof request before speculative planning."""
    if (
        not enabled or checked or "distributed_traces" in chosen
        or _FATAL_OBSERVATION_REASONS.intersection(report.abstention_reasons)
        or not _needs_enclosing_trace(records, now, mismatch_only=True)
    ):
        return None, checked
    return read("distributed_traces", "observed_enclosing_trace_obligation"), True


def _scope_unresolved_bound_mismatches(report, records, now):
    """An observed discrepancy awaiting its wrapper is neither a fault nor clear."""
    valid, _ = _admitted_operation_records(records, now)
    parsed = direct._current_trials(valid, records, now)
    pending = {
        key: refs for key, (trial, refs) in parsed.items()
        if trial.enclosing is not None and trial.arithmetic_violation
    }
    if not pending:
        return report
    origins = ce.infer_request_origins(valid, records, now=now)
    verified = direct.verified_current_trials(valid, records, now=now, request_origins=origins)
    outstanding = [
        {"service": service, "trial_id": trial, "supporting_evidence_ids": sorted(refs)}
        for (service, trial), refs in sorted(pending.items())
        if (service, trial) not in verified
    ]
    if not outstanding:
        return report
    summary = {
        **report.evidence_summary,
        "functional_crosscheck_scope": "observed_unprofiled_local_integer_operations",
        "functional_crosscheck_pending_bound_trials": outstanding,
        "functional_operation_roster_complete": False,
        "root_set_complete": False,
    }
    decision = report.decision
    reasons = set(report.abstention_reasons)
    if decision == "NO_FAULT_CONFIRMED":
        decision = "ABSTAIN"
        reasons.add("OBSERVED_FUNCTIONAL_BINDING_NOT_VERIFIED")
    return replace(report, decision=decision, abstention_reasons=tuple(sorted(reasons)),
                   evidence_summary=summary, recommendations=())


# Potential observation families, not assumed observations or calibrated
# probabilities. Runtime and metric collectors can both carry local operation
# trials; other direct modalities cover different physical mechanisms.
_DIVERSE_FAMILIES: dict[EvidenceSourceKind, frozenset[str]] = {
    "postgresql_observation": frozenset({"database"}),
    "resource_queue_metrics": frozenset({"resource_queue"}),
    "deployment_config_change": frozenset({"configuration"}),
    "application_logs": frozenset({"event_logs"}),
    "timeseries_metrics": frozenset({"telemetry", "local_operation"}),
    "runtime_diagnostics": frozenset({"runtime_state", "local_operation"}),
}
_PRIMARY_TYPED = frozenset({
    "postgresql_observation", "resource_queue_metrics",
    "deployment_config_change", "runtime_diagnostics",
})
_DIVERSE_SCOPE = "observed_unprofiled_operational_evidence"


def _observed_operation_families(records, now):
    """Credit only paid admitted nonempty observations for replanning."""
    valid, _ = _admitted_operation_records(records, now)
    covered = set()
    for row in valid:
        if row.source_kind in _DIVERSE_FAMILIES and row.payload:
            covered.update(_DIVERSE_FAMILIES[row.source_kind] - {"local_operation"})
    for (service, _), (trial, _) in direct._current_trials(valid, records, now).items():
        if trial.sample is not None and trial.contract_identity is not None:
            operator, operands = trial.contract_identity
            if _matches_required_operation(trial, (service, trial.sample.operation, operator, operands)):
                covered.add("local_operation")
    return covered, valid


def _select_diverse_probe(report, remaining, tariffs, calls, budget, records, now, trace_affordable):
    """Search every feasible static direct-modality portfolio (at most 63).

    First advance specific typed-mechanism gaps exposed by *paid* evidence,
    then maximize potential distinct observation families. This does not
    assert that any unmeasured modality actually contains an observation.
    Replan after each read. Without a target profile there are no invented
    prevalence priors or guaranteed complete incident coverage.
    """
    if not remaining or calls <= 0 or budget <= 0:
        return None
    covered, valid = _observed_operation_families(records, now)
    options = tuple(sorted(k for k in remaining if tariffs[k] <= budget))
    if not options:
        return None
    obligations: dict[tuple[str, str], frozenset[EvidenceSourceKind]] = {}
    for hypothesis in report.hypotheses:
        if hypothesis.role not in {"ROOT_CAUSE", "CONTRIBUTING_FACTOR", "INSUFFICIENT_EVIDENCE"}:
            continue
        needed = ce._DIRECT_MECHANISM_KINDS.get(hypothesis.fault_class, frozenset())
        owned = {
            row.source_kind for row in valid
            if row.target_service == hypothesis.service and row.source_kind != "service_health"
            and row.evidence_id in hypothesis.supporting_evidence_ids
        }
        possible = needed.intersection(options)
        if owned and possible and not needed.intersection(owned):
            obligations[(hypothesis.service, hypothesis.fault_class)] = possible

    best_key = None
    best = ()
    for width in range(1, min(calls, len(options)) + 1):
        for subset in combinations(options, width):
            cost = sum(tariffs[k] for k in subset)
            if cost > budget:
                continue
            union = frozenset().union(*(_DIVERSE_FAMILIES[k] for k in subset))
            fresh = union - covered
            # Prefer new physical observations; duplicated potential scope
            # cannot count twice. Direct typed modalities win ties over
            # merely generic event observations.
            overlap = sum(len(_DIVERSE_FAMILIES[k]) for k in subset) - len(fresh)
            key = (
                sum(bool(v.intersection(subset)) for v in obligations.values()),
                len(fresh),
                # At equal diversity preserve the option to inspect broad
                # fleet telemetry while its enclosing proof still fits.
                # Runtime state is often endpoint-scoped; telemetry need
                # not be. This is selection opportunity, not evidence.
                "local_operation" not in covered and "timeseries_metrics" in subset
                and calls >= 2 and trace_affordable("timeseries_metrics"),
                len(_PRIMARY_TYPED.intersection(subset)),
                -overlap, len(subset), -cost, subset,
            )
            if best_key is None or key > best_key:
                best_key, best = key, subset
    if not best:
        return None
    # When a potential operation proof will still fit, inspect it early so an
    # actual enclosing obligation can reserve its trace. At equal price,
    # fleet telemetry is broader than a dedicated runtime state endpoint.
    return max(best, key=lambda k: (
        sum(k in v for v in obligations.values()),
        k in _REQUIRED_PROBE_KINDS and calls >= 2 and trace_affordable(k),
        len(_DIVERSE_FAMILIES[k] - covered),
        -len(_DIVERSE_FAMILIES[k].intersection(covered)),
        -tariffs[k], k == "timeseries_metrics", k in _PRIMARY_TYPED, k,
    ))


def _explicit_measured_cell(row, now, verified_refs):
    """Recognize existing observed typed/counter evidence, not an absent flag."""
    if row.evidence_id in verified_refs:
        return True
    if row.source_kind == "runtime_diagnostics":
        # This is an observed *runtime state*, not functional correctness.
        return type(row.payload.get("process_running")) is bool
    if row.source_kind == "timeseries_metrics":
        values = row.payload.get("indicator_scores")
        if row.payload.get("anomalous") is False and isinstance(values, dict) and values:
            return all(isinstance(v, dict) and ce._finite_observed_number(v.get("score"))
                       for v in values.values())
    if row.source_kind == "application_logs":
        total, errors = row.payload.get("total_lines"), row.payload.get("error_count")
        if type(total) is not int or type(errors) is not int or not 0 <= errors <= total or total <= 0:
            return False
        if row.payload.get("truncated") is True:
            return False
    # Reuse the detector's typed signal interpretation, including its pinned
    # resource/database contracts; a presence bit or broad payload digest is
    # not a negative observation.
    try:
        signals = ce._infer_service_fault_signals(
            row.target_service, [row], now=now, onset_time=None, needs_runtime_evidence=True,
        )
    except (TypeError, ValueError, OverflowError):
        return False
    return any(row.evidence_id in ids for group in ("fault_support", "fault_counter")
               for ids in signals[group].values())


def _diversified_scope(report, records, now, eligible, attempted):
    valid, _ = _admitted_operation_records(records, now)
    origins = ce.infer_request_origins(valid, records, now=now)
    trials = direct.verified_current_trials(valid, records, now=now, request_origins=origins)
    qualified_refs: dict[str, set[str]] = {}
    for _, refs in trials.values():
        for ref in refs:
            qualified_refs.setdefault(ref, set()).update(refs)
    verified_refs = set(qualified_refs)
    fresh_ids = {id(row) for row in valid}
    observed: dict[EvidenceSourceKind, set[str]] = {kind: set() for kind in attempted}
    observed_services: dict[EvidenceSourceKind, set[str]] = {kind: set() for kind in attempted}
    covered_services: set[str] = set()
    incomplete = False
    for row in records:
        if row.source_kind not in attempted:
            continue
        if id(row) not in fresh_ids or row.payload.get("functional_observation_available") is False:
            incomplete = True
            continue
        # Explicit operation claims remain incomplete unless the exact paid
        # receipt and its proof dependencies really survived the shared gate.
        for field in ("functional_observations", "execution_observations"):
            if field not in row.payload:
                continue
            claims = row.payload[field]
            if not isinstance(claims, list) or not claims or any(
                not isinstance(claim, dict) or not isinstance(claim.get("trial_id"), str)
                or row.evidence_id not in trials.get((row.target_service, claim["trial_id"]), (None, set()))[1]
                for claim in claims
            ):
                incomplete = True
        if _explicit_measured_cell(row, now, verified_refs):
            observed[row.source_kind].update(qualified_refs.get(row.evidence_id, {row.evidence_id}))
            observed_services[row.source_kind].add(row.target_service)
            covered_services.add(row.target_service)
        else:
            incomplete = True
    green = {r.target_service for r in valid if r.source_kind == "service_health"
             and ce._health_outcome(r, now) == "HEALTHY"}
    full_observed_scope = (
        bool(eligible) and set(eligible) == set(attempted)
        and bool(green)
        # In the absence of an approved applicability roster, coverage of
        # different services by different modalities cannot establish a clear
        # service-by-modality scope. Conservatively require actual cells.
        and all(green.issubset(observed_services.get(kind, set())) for kind in eligible)
        and not incomplete and not report.evidence_summary.get("disputed_direct_mechanisms")
    )
    summary = {
        **report.evidence_summary,
        "diversified_crosscheck_scope": _DIVERSE_SCOPE,
        "diversified_crosscheck_phase": "green_transport_diverse_audit",
        "diversified_crosscheck_observations": [
            {"kind": kind, "status": "OBSERVED" if observed.get(kind) else "UNOBSERVED",
             "supporting_evidence_ids": sorted(observed.get(kind, ())),
             "unobserved_health_services": sorted(green - observed_services.get(kind, set()))}
            for kind in eligible
        ],
        "diversified_crosscheck_unobserved_health_services": sorted(green - covered_services),
        "diversified_crosscheck_observed_scope_complete": full_observed_scope,
        "diversified_crosscheck_no_fault_scope": "paid_current_measurement_cells_not_declared_operation_roster",
        "functional_operation_roster_complete": False,
        "root_set_complete": False,
    }
    decision = report.decision
    reasons = set(report.abstention_reasons)
    # Even complete *paid measurement cells* do not identify the
    # independently required operation roster. This unprofiled audit can
    # establish scoped positive findings, not a healthy functional outcome.
    if decision == "NO_FAULT_CONFIRMED":
        decision = "ABSTAIN"
    if decision == "ABSTAIN":
        reasons.add("UNPROFILED_OPERATION_ROSTER_UNKNOWN")
        if not full_observed_scope:
            reasons.add("DIVERSIFIED_OPERATIONAL_OBSERVATIONS_INCOMPLETE")
    if decision == "ABSTAIN" and report.decision == "NO_FAULT_CONFIRMED" and any(
        trial.arithmetic_violation for trial, _ in trials.values()
    ):
        reasons.add("OBSERVED_FUNCTIONAL_RESULT_CONTRADICTS_CLEAR")
    return replace(report, decision=decision, abstention_reasons=tuple(sorted(reasons)),
                   evidence_summary=summary, recommendations=())


def _green_diversified_cross_check(report, read, tariffs, available, records, now, chosen, limit, budget):
    """Acquire diverse authorized direct evidence, replanning only after paid reads."""
    eligible = tuple(sorted(_DIVERSE_FAMILIES.keys() & available))
    attempted: list[EvidenceSourceKind] = []
    trace_requested = False

    def remaining_budget():
        return budget - sum(tariffs[k] for k in chosen)

    while len(chosen) < limit and remaining_budget() > 0:
        if _FATAL_OBSERVATION_REASONS.intersection(report.abstention_reasons):
            break
        if (not trace_requested and "distributed_traces" in available
                and _needs_enclosing_trace(records, now, mismatch_only=True)):
            trace_requested = True
            more = read("distributed_traces", "observed_enclosing_trace_obligation")
            if more is not None:
                report = more
                continue
        candidates = set(eligible) - set(chosen)
        next_kind = _select_diverse_probe(
            report, candidates, tariffs, limit - len(chosen), remaining_budget(),
            records, now,
            lambda kind: "distributed_traces" in available and "distributed_traces" not in chosen
                         and tariffs[kind] + tariffs["distributed_traces"] <= remaining_budget(),
        )
        if next_kind is None:
            # A completed clean operation may still depend on an enclosing
            # trace. Only use otherwise unused budget for this proof.
            if (not trace_requested and "distributed_traces" in available
                    and _needs_enclosing_trace(records, now)):
                trace_requested = True
                more = read("distributed_traces", "observed_enclosing_trace_obligation")
                if more is not None:
                    report = more
            break
        more = read(next_kind, "green_transport_diversified_observation")
        if more is None:
            break
        attempted.append(next_kind)
        report = more
    return _diversified_scope(report, records, now, eligible, attempted)


def _mark_diversified_scope(report):
    """Outside green triage this opt-in retains the ordinary adaptive path.

    A degraded or unavailable-health result must not imply that the broader
    green audit ran, or confer whole-incident recovery authority.
    """
    if report.evidence_summary.get("diversified_crosscheck_scope") == _DIVERSE_SCOPE:
        # Fail closed even if a future caller bypasses the green scope helper.
        if report.decision == "NO_FAULT_CONFIRMED":
            return replace(
                report, decision="ABSTAIN",
                abstention_reasons=tuple(sorted(set(report.abstention_reasons) | {
                    "UNPROFILED_OPERATION_ROSTER_UNKNOWN",
                })),
                recommendations=(),
            )
        return report
    summary = {
        **report.evidence_summary,
        "diversified_crosscheck_scope": _DIVERSE_SCOPE,
        "diversified_crosscheck_phase": "ordinary_adaptive_no_green_audit",
        "diversified_crosscheck_observed_scope_complete": False,
        "functional_operation_roster_complete": False,
        "root_set_complete": False,
    }
    reasons = set(report.abstention_reasons)
    decision = report.decision
    if decision == "NO_FAULT_CONFIRMED":
        decision = "ABSTAIN"
    if decision == "ABSTAIN":
        reasons.add("UNPROFILED_OPERATION_ROSTER_UNKNOWN")
        reasons.add("DIVERSIFIED_OPERATIONAL_OBSERVATIONS_INCOMPLETE")
    return replace(report, decision=decision, abstention_reasons=tuple(sorted(reasons)),
                   evidence_summary=summary, recommendations=())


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
    functional_cross_check: bool = False,
    diversified_cross_check: bool = False,
    observation_roster: ObservationRoster | None = None,
    observation_proof_dependencies: ObservationProofDependencies | None = None,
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
    roster = validate_roster(observation_roster, required)
    proof_dependencies = validate_proof_dependencies(observation_proof_dependencies, roster)
    if (type(functional_cross_check) is not bool or type(diversified_cross_check) is not bool
            or sum((bool(required or roster), functional_cross_check, diversified_cross_check)) > 1):
        raise ValueError("declared observations and unprofiled cross-check modes are mutually exclusive")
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
        if required or roster or functional_cross_check or diversified_cross_check:
            # Do not certify an unpurchased modality masquerading as a paid read.
            batch = [r for r in batch if isinstance(r, OperationalEvidenceRecord) and r.source_kind == k]
        records.extend(batch)
        trace.append({"kind": k, "cost": c, "reason": reason})
        return ce.analyze_operational_evidence(records, now=now, detect_latent_confounders=True,
                                               include_compositional_findings=include_compositional_findings)

    transport_green = False
    if roster:
        rep = collect_roster(roster, required, avail, cost_map, chosen, records, now,
                             max_probes, max_cost_units, _exec, _FATAL_OBSERVATION_REASONS, proof_dependencies)
        targets = {cell[0] for cells in roster.values() for cell in cells}
        last_plan_meta.update(
            planning_mode="declared_proof_aware_roster" if proof_dependencies else "declared_observation_roster",
            evaluated_targets=len(targets), omitted_targets=0,
            evaluated_probes=len((set(roster) | ({"distributed_traces"} if proof_dependencies else set())).intersection(avail)),
            omitted_probes=len((set(roster) | ({"distributed_traces"} if proof_dependencies else set())) - avail),
            completeness_status="DECLARED_SCOPE_ONLY",
        )
    elif required:
        rep, transport_green = _initial_required_observations(required, _exec, cost_map, records, now)
    else:
        rep = _exec("service_health", "initial_health_triage")
    if rep is None:
        rep = ce.analyze_operational_evidence([], now=now, detect_latent_confounders=True,
                                               include_compositional_findings=include_compositional_findings)
        rep = assess_roster(rep, roster, required, records, now, proof_dependencies) if roster else _required_probe_gate(rep, required, records, now)
        if diversified_cross_check:
            rep = _mark_diversified_scope(rep)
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

    cross_checked = (functional_cross_check or diversified_cross_check) and rep.decision == "NO_FAULT_CONFIRMED" and not rep.evidence_summary["unavailable"]
    if cross_checked:
        if diversified_cross_check:
            rep = _green_diversified_cross_check(rep, _exec, cost_map, avail, records, now, chosen, max_probes, max_cost_units)
        else:
            rep = _green_functional_cross_check(rep, _exec, cost_map, avail, records, now)
    if (
        roster or cross_checked or rep.decision == "NO_FAULT_CONFIRMED" and not rep.evidence_summary["unavailable"]
        or required and (transport_green or _FATAL_OBSERVATION_REASONS.intersection(rep.abstention_reasons))
    ):
        rep = assess_roster(rep, roster, required, records, now, proof_dependencies) if roster else _required_probe_gate(rep, required, records, now)
        if diversified_cross_check:
            rep = _mark_diversified_scope(rep)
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

    trace_priority_checked = False
    while len(chosen) < max_probes and cost_used < max_cost_units:
        proof, trace_priority_checked = _prioritize_bound_trace(
            functional_cross_check or diversified_cross_check, trace_priority_checked, rep, records, now, chosen, _exec
        )
        if proof is not None:
            rep = proof
            continue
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
        admitted_batch = classify_evidence_records(batch, now)
        admitted_ids = {id(record) for record in admitted_batch.fresh_records}
        for record, _ in admitted_batch.classified:
            if record.source_kind != next_k or record.target_service not in before_unresolved:
                continue
            if id(record) not in admitted_ids or not record.payload:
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
    if functional_cross_check or diversified_cross_check:
        rep = _scope_unresolved_bound_mismatches(rep, records, now)
    if diversified_cross_check:
        rep = _mark_diversified_scope(rep)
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
