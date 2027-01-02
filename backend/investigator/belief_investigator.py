"""Genesis XVI unified belief-state investigator with explicit 6-state observation semantics.

Addresses Genesis XV silent/misleading/mixed-fault weaknesses without weakening any safety gate:
- Explicit observation outcomes recorded per `(probe_kind, service)`:
  `OBSERVED_POSITIVE`, `OBSERVED_NEGATIVE`, `FALSE_NEGATIVE_POSSIBLE`, `NO_EVIDENCE`,
  `UNAVAILABLE`, `MISLEADING_HINT`, and `INSUFFICIENT_EVIDENCE`.
- Eliminates G15's positive-feedback hint lock-in via a conservative 2-component Bayesian
  hint-reliability mixture (`H_reliable: p=0.80` vs `H_noisy: p=0.25`): confirming one
  service's hint gently updates reliability, while ANY contradicted hint immediately
  applies the exact Bayes factor downward AND zeroes the contradicted `(service, probe)` mass.
- Reuses `causal_engine.validate_probe_budget_and_costs` strictly before reading any evidence
  and `adaptive_robust._certify_root_causes` across every return path (zero duplication).
- Evaluates exact contingent DP for small incidents (`|S| <= 4, |K| <= 5`) and scalable
  `O(|S| * |K|)` joint uncertainty reduction for arbitrarily large incidents (zero truncation).
"""

from __future__ import annotations

import math
from datetime import datetime
from functools import lru_cache
from typing import Any

from backend.investigator import causal_engine as ce
from backend.investigator.adaptive_robust import (
    _FATAL_OBSERVATION_REASONS, _SENSORS, RequiredProbes, _certify_root_causes,
    _green_diversified_cross_check, _green_functional_cross_check, _initial_required_observations,
    _mark_diversified_scope, _prioritize_bound_trace,
    _required_probe_gate, _scope_unresolved_bound_mismatches, _validate_required_probes,
)
from backend.investigator.evidence_admission import classify_evidence_records
from backend.investigator.evidence_model import EvidenceSourceKind, OperationalEvidenceRecord
from backend.investigator.observation_roster import (ObservationRoster, ObservationProofDependencies, assess_roster, collect_roster, validate_roster, validate_proof_dependencies)

_EXACT_DP_MAX_SERVICES = 4
_EXACT_DP_MAX_SENSORS = 5
# Conservative 2-component mixture rates for hint reliability:
_P_HINT_RELIABLE = 0.80
_P_HINT_NOISY = 0.25


def _mixture_hint_reliability(
    hits: float,
    contradictions: float,
    *,
    prior_reliable: float = 0.50,
) -> tuple[float, float]:
    """Return `(effective_hint_prob, p_reliable_posterior)` without positive-feedback lock-in.

    Unlike Beta(2, 1) (which starts at 0.67 and jumps to 0.75 on one confirming hit while
    ignoring an adversarial second service), a 2-component mixture caps optimism and
    penalizes contradictions sharply using the exact Bayes likelihood ratio.
    """
    # Cap net confirming hits at 2 so confirming unrelated peers never blinds the planner
    # to a potentially misleading hint on an unverified service!
    eff_hits = min(hits, 2.0)
    log_rel = math.log(max(prior_reliable, 1e-4)) + eff_hits * math.log(_P_HINT_RELIABLE) + contradictions * math.log(1.0 - _P_HINT_RELIABLE)
    log_noi = math.log(max(1.0 - prior_reliable, 1e-4)) + eff_hits * math.log(_P_HINT_NOISY) + contradictions * math.log(1.0 - _P_HINT_NOISY)
    hi = max(log_rel, log_noi)
    p_rel = math.exp(log_rel - hi) / (math.exp(log_rel - hi) + math.exp(log_noi - hi))
    # Also blend hard-contradiction discount: 1 contradiction caps effective belief near uniform-plus.
    r_eff = p_rel * _P_HINT_RELIABLE + (1.0 - p_rel) * _P_HINT_NOISY
    if contradictions >= 1.0:
        r_eff = min(r_eff, 0.36)
    return max(0.15, min(0.72, r_eff)), p_rel


def _joint_service_priors(
    unresolved: tuple[str, ...],
    hint_map: dict[str, set[EvidenceSourceKind]],
    contradicted_map: dict[str, set[EvidenceSourceKind]],
    avail_sensors: tuple[EvidenceSourceKind, ...],
    r_hint: float,
) -> dict[str, dict[EvidenceSourceKind, float]]:
    n_k = len(avail_sensors)
    out: dict[str, dict[EvidenceSourceKind, float]] = {}
    if n_k == 0:
        return out
    for svc in unresolved:
        bad = contradicted_map.get(svc, set())
        # Remaining plausible hints exclude contradicted ones (never re-trust a falsified hint!).
        h = [k for k in hint_map.get(svc, set()) if k in avail_sensors and k not in bad]
        if not h or len(h) == n_k:
            out[svc] = {k: 1.0 / n_k for k in avail_sensors}
        else:
            p_h = r_hint / len(h)
            p_o = (1.0 - r_hint) / (n_k - len(h))
            out[svc] = {k: (p_h if k in h else p_o) for k in avail_sensors}
    return out


def _plan_belief_next_probe(
    services: tuple[str, ...],
    avail_sensors: tuple[EvidenceSourceKind, ...],
    beliefs: dict[str, dict[EvidenceSourceKind, float]],
    cost_map: dict[EvidenceSourceKind, int],
    calls_left: int,
    budget_left: int,
    *,
    p_shared: float,
    has_contradiction: bool,
    hint_count_by_svc: dict[str, int],
) -> tuple[EvidenceSourceKind | None, dict[str, Any]]:
    if not services or not avail_sensors or calls_left <= 0 or budget_left <= 0:
        return None, {
            "planning_mode": "no_budget_or_targets",
            "evaluated_targets": len(services),
            "omitted_targets": 0,
            "evaluated_probes": len(avail_sensors),
            "omitted_probes": 0,
            "completeness_status": "EXHAUSTED_OR_EMPTY",
        }
    affordable = tuple(k for k in avail_sensors if cost_map[k] <= budget_left)
    if not affordable:
        return None, {
            "planning_mode": "belief_state_dp",
            "evaluated_targets": len(services),
            "omitted_targets": 0,
            "evaluated_probes": 0,
            "omitted_probes": len(avail_sensors),
            "completeness_status": "BUDGET_INSUFFICIENT_FOR_REMAINING_PROBES",
        }

    # Scalable O(|S| * |K|) expected joint-resolution-per-unit-cost planner for large incidents.
    if len(services) > _EXACT_DP_MAX_SERVICES or len(avail_sensors) > _EXACT_DP_MAX_SENSORS:
        n_s = float(len(services))
        shared_w = {k: sum(beliefs.get(s, {}).get(k, 0.0) for s in services) / max(n_s, 1.0) for k in affordable}
        sw_tot = sum(shared_w.values()) or 1.0
        shared_p = {k: shared_w[k] / sw_tot for k in affordable}
        best_k: EvidenceSourceKind | None = None
        best_key = (-1.0, -1.0, -10**9, "")
        for k in affordable:
            c = cost_map[k]
            exp_ind = sum(beliefs.get(s, {}).get(k, 0.0) for s in services) / n_s
            exp_sh = shared_p[k]
            # Expected joint probability of clearing unresolved services when remaining calls are tight.
            joint_hit = 1.0
            for s in services:
                joint_hit *= max(1e-4, beliefs.get(s, {}).get(k, 0.0))
            if calls_left == 1 or c == budget_left:
                score = (1.0 - p_shared) * (0.65 * exp_ind + 0.35 * joint_hit) + p_shared * exp_sh
            else:
                # Preserve budget headroom when a hint contradiction occurred or costs are heterogeneous.
                reserve = (budget_left - c) / max(budget_left, 1)
                cost_exp = 0.78 if has_contradiction else 0.55
                score = ((1.0 - p_shared) * exp_ind + p_shared * exp_sh) * (1.0 + 0.40 * reserve) / (c ** cost_exp)
            key = (round(score, 8), round(exp_ind, 6), -c, k)
            if key > best_key:
                best_key = key
                best_k = k
        return best_k, {
            "planning_mode": "scalable_belief_joint",
            "evaluated_targets": len(services),
            "omitted_targets": 0,
            "evaluated_probes": len(affordable),
            "omitted_probes": len(avail_sensors) - len(affordable),
            "completeness_status": "APPROXIMATE_ALL_TARGETS_EVALUATED" if len(affordable) == len(avail_sensors) else "PARTIAL_BUDGET_FILTERED",
        }

    # Exact observation-contingent Bellman DP optimizing joint complete identification probability!
    svcs = services
    ks = avail_sensors
    costs = tuple(cost_map[k] for k in ks)
    w_indep = {s: tuple(beliefs.get(s, {}).get(k, 1e-6) for k in ks) for s in svcs}
    # When any hint was contradicted, penalize committing the whole remaining budget to a single
    # expensive unverified probe on a hinted service when cheaper alternatives remain feasible!
    shared_w = [sum(w_indep[s][i] for s in svcs) / max(len(svcs), 1) for i in range(len(ks))]
    sw_sum = sum(shared_w) or 1.0
    shared_p = tuple(v / sw_sum for v in shared_w)

    # Also compute exact uniform (adversarial minimax) value so when hints fail/contradict,
    # tie-breaking and regret hedging stay aligned with budget feasibility!
    n_k = len(ks)
    u_p = 1.0 / max(n_k, 1)

    @lru_cache(maxsize=8192)
    def _solve_indep(svc_mask: int, k_mask: int, rp: int, rc: int, adv: bool) -> float:
        if svc_mask == 0:
            return 1.0
        if rp <= 0 or rc <= 0 or k_mask == 0:
            return 0.0
        rem_s = [si for si in range(len(svcs)) if svc_mask & (1 << si)]
        rem_k = [ki for ki in range(len(ks)) if k_mask & (1 << ki)]
        best = 0.0
        for ki in rem_k:
            c = costs[ki]
            if c > rc:
                continue
            nxt_k = k_mask ^ (1 << ki)
            if adv:
                p_k = 1.0 / len(rem_k)
                hits = [p_k for _ in rem_s]
            else:
                hits = [
                    w_indep[svcs[si]][ki] / max(sum(w_indep[svcs[si]][j] for j in rem_k), 1e-12)
                    for si in rem_s
                ]
            val = 0.0
            for out_mask in range(1 << len(rem_s)):
                mass = 1.0
                nxt_s = svc_mask
                for bi, si in enumerate(rem_s):
                    if out_mask & (1 << bi):
                        mass *= hits[bi]
                        nxt_s ^= 1 << si
                    else:
                        mass *= 1.0 - hits[bi]
                if mass > 1e-12:
                    val += mass * _solve_indep(nxt_s, nxt_k, rp - 1, rc - c, adv)
            if val > best:
                best = val
        return best

    @lru_cache(maxsize=1024)
    def _solve_shared(k_mask: int, rp: int, rc: int) -> float:
        if rp <= 0 or rc <= 0 or k_mask == 0:
            return 0.0
        rem_k = [ki for ki in range(len(ks)) if k_mask & (1 << ki)]
        denom = sum(shared_p[j] for j in rem_k)
        best = 0.0
        for ki in rem_k:
            c = costs[ki]
            if c > rc:
                continue
            p_hit = shared_p[ki] / max(denom, 1e-12)
            val = p_hit + (1.0 - p_hit) * _solve_shared(k_mask ^ (1 << ki), rp - 1, rc - c)
            if val > best:
                best = val
        return best

    # Weight adversarial/uniform hedging strictly after a contradiction or silent service;
    # when every unresolved service carries an uncontradicted hint, trust the Bayesian mixture.
    n_silent = sum(1 for s in svcs if hint_count_by_svc.get(s, 0) == 0)
    adv_weight = 0.55 if has_contradiction else (0.25 if n_silent > 0 else 0.0)
    full_s = (1 << len(svcs)) - 1
    full_k = (1 << len(ks)) - 1
    rem_ks = [ki for ki in range(len(ks)) if costs[ki] <= budget_left]
    best_ki = -1
    best_key = (-1.0, -1.0, -10**9, "")
    for ki in rem_ks:
        c = costs[ki]
        nxt_k = full_k ^ (1 << ki)
        v_ind = 0.0
        v_adv = 0.0
        hits = [
            w_indep[svcs[si]][ki] / max(sum(w_indep[svcs[si]][j] for j in range(len(ks))), 1e-12)
            for si in range(len(svcs))
        ]
        for out_mask in range(1 << len(svcs)):
            m_ind = 1.0
            m_adv = 1.0
            nxt_s = full_s
            for bi in range(len(svcs)):
                if out_mask & (1 << bi):
                    m_ind *= hits[bi]
                    m_adv *= u_p
                    nxt_s ^= 1 << bi
                else:
                    m_ind *= 1.0 - hits[bi]
                    m_adv *= 1.0 - u_p
            if m_ind > 1e-12:
                v_ind += m_ind * _solve_indep(nxt_s, nxt_k, calls_left - 1, budget_left - c, False)
            if m_adv > 1e-12:
                v_adv += m_adv * _solve_indep(nxt_s, nxt_k, calls_left - 1, budget_left - c, True)
        p_sh = shared_p[ki]
        v_sh = p_sh + (1.0 - p_sh) * _solve_shared(nxt_k, calls_left - 1, budget_left - c)
        v_ind_rob = (1.0 - adv_weight) * v_ind + adv_weight * v_adv
        v_total = (1.0 - p_shared) * v_ind_rob + p_shared * v_sh
        # Tie-break by lower cost to preserve budget headroom for verification probes!
        key = (round(v_total, 6), round(v_adv, 5), -c, ks[ki])
        if key > best_key:
            best_key = key
            best_ki = ki
    return (ks[best_ki] if best_ki >= 0 else None), {
        "planning_mode": "exact_belief_regret_dp",
        "evaluated_targets": len(svcs),
        "omitted_targets": 0,
        "evaluated_probes": len(rem_ks),
        "omitted_probes": len(ks) - len(rem_ks),
        "completeness_status": "EXACT_WITHIN_BUDGET",
        "adversarial_hedge_weight": round(adv_weight, 3),
    }


def _bayes_update_shared(
    p_shared: float,
    before_unresolved: set[str],
    resolved_now: set[str],
    unavailable_now: set[str],
    probe_k: EvidenceSourceKind,
    beliefs: dict[str, dict[EvidenceSourceKind, float]],
) -> float:
    obs_svcs = before_unresolved - unavailable_now
    if len(obs_svcs) < 2:
        return p_shared
    q_bar = sum(max(0.02, min(0.98, beliefs.get(s, {}).get(probe_k, 0.25))) for s in obs_svcs) / len(obs_svcs)
    all_hit = obs_svcs.issubset(resolved_now)
    all_miss = len(obs_svcs & resolved_now) == 0
    if all_hit:
        lik_sh = q_bar
    elif all_miss:
        lik_sh = 1.0 - q_bar
    else:
        lik_sh = 0.02
    lik_ind = 1.0
    for s in obs_svcs:
        q = max(0.02, min(0.98, beliefs.get(s, {}).get(probe_k, 0.25)))
        lik_ind *= q if s in resolved_now else (1.0 - q)
    den = p_shared * lik_sh + (1.0 - p_shared) * lik_ind
    if den <= 1e-12:
        return p_shared
    return max(0.02, min(0.65, (p_shared * lik_sh) / den))


def _classify_probe_cells(
    batch: list[OperationalEvidenceRecord],
    targets: set[str],
    kind: EvidenceSourceKind,
    now: datetime,
) -> tuple[set[str], set[str], set[str]]:
    """Use the same local mechanism extractor as the incident assessment.

    Never infer a negative response from missing data or a service that another
    observation happened to explain. A measurement is feedback only for its own
    service, probe modality and admitted typed signal; conflicting, weak or
    incomplete measurements are neutral, not hint contradictions.
    """
    cells: dict[str, list[OperationalEvidenceRecord]] = {}
    unknown: set[str] = set()
    admitted_batch = classify_evidence_records(batch, now)
    admitted_ids = {id(row) for row in admitted_batch.fresh_records}
    for row, _ in admitted_batch.classified:
        if row.source_kind != kind or row.target_service not in targets:
            continue
        if id(row) not in admitted_ids or not row.payload:
            unknown.add(row.target_service)
            continue
        cells.setdefault(row.target_service, []).append(row)
    positive: set[str] = set()
    negative: set[str] = set()
    for service, rows in cells.items():
        if service in unknown:
            continue
        signals = ce._infer_service_fault_signals(
            service, rows, now=now, onset_time=None, needs_runtime_evidence=True
        )
        # Deliberately do not treat generic latency/errors as typed positives.
        supported = signals["direct_faults"]
        counters = {
            f for f, evidence_ids in signals["fault_counter"].items() if evidence_ids
        }
        if supported and not counters:
            positive.add(service)
        elif counters and not any(signals["fault_support"].values()):
            negative.add(service)
    return positive, negative, unknown


def run_belief_state_investigation(
    *,
    available_probes: dict[EvidenceSourceKind, list[OperationalEvidenceRecord]],
    probe_costs: dict[EvidenceSourceKind, int] | None = None,
    max_probes: int = 4,
    max_cost_units: int = 9,
    now: datetime,
    prior_reliable_hint: float = 0.60,
    repeated_prior: float = 0.14,
    include_compositional_findings: bool = False,
    required_probes: RequiredProbes | None = None,
    functional_cross_check: bool = False,
    diversified_cross_check: bool = False,
    observation_roster: ObservationRoster | None = None,
    observation_proof_dependencies: ObservationProofDependencies | None = None,
) -> dict[str, Any]:
    """Read-only unified belief-state investigator with explicit 6-state observation tracking."""
    if not isinstance(available_probes, dict):
        raise ValueError("available_probes must be a dict")
    cost_map = ce.validate_probe_budget_and_costs(
        max_probes=max_probes,
        max_cost_units=max_cost_units,
        probe_costs=probe_costs,
    )
    if not (0.0 < prior_reliable_hint < 1.0) or not (0.0 <= repeated_prior <= 1.0):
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
    hint_contradictions = 0.0
    p_shared = repeated_prior
    contradicted_map: dict[str, set[EvidenceSourceKind]] = {}
    obs_states: dict[str, dict[str, str]] = {}
    trace: list[dict[str, Any]] = []
    last_meta: dict[str, Any] = {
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
        last_meta.update(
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
            "report": rep, "certifiable_root_causes": cert_rc, "certification_status": cert_status,
            "unverified_services": unavail_svcs, "probed_kinds": chosen, "probe_cost_units": cost_used,
            "hint_hits": hint_hits, "hint_contradictions": hint_contradictions,
            "p_reliable_hint": round(prior_reliable_hint, 5), "shared_mechanism_posterior": round(p_shared, 5),
            "observation_states": obs_states, **last_meta, "trace": trace,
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
            "report": rep, "certifiable_root_causes": cert_rc, "certification_status": cert_status,
            "unverified_services": unavail_svcs, "probed_kinds": chosen, "probe_cost_units": cost_used,
            "hint_hits": hint_hits, "hint_contradictions": hint_contradictions,
            "p_reliable_hint": round(prior_reliable_hint, 5), "shared_mechanism_posterior": round(p_shared, 5),
            "observation_states": obs_states, **last_meta, "trace": trace,
        }

    if "service_dependencies" in avail and cost_used + cost_map["service_dependencies"] <= max_cost_units:
        rep_d = _exec("service_dependencies", "topology_disambiguation")
        if rep_d is not None:
            rep = rep_d

    raw_hints: dict[str, set[EvidenceSourceKind]] = {}
    for rec in records:
        if rec.source_kind == "service_health" and rec.freshness(now) == "FRESH":
            ws = ce.health_witnesses([rec], now)
            if ws:
                raw_hints.setdefault(rec.target_service, set()).update(ws)

    p_rel_post = prior_reliable_hint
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
            if s not in downstream or any(k not in chosen for k in raw_hints.get(s, set()))
        ) or tuple(unresolved)
        avail_s = tuple(sorted(k for k in avail if k in _SENSORS and k not in chosen))
        if not avail_s or not targets:
            break
        r_eff, p_rel_post = _mixture_hint_reliability(hint_hits, hint_contradictions, prior_reliable=prior_reliable_hint)
        beliefs = _joint_service_priors(targets, raw_hints, contradicted_map, avail_s, r_eff)
        hint_counts = {s: len([k for k in raw_hints.get(s, set()) if k not in contradicted_map.get(s, set())]) for s in targets}
        next_k, last_meta = _plan_belief_next_probe(
            targets, avail_s, beliefs, cost_map,
            max_probes - len(chosen), max_cost_units - cost_used,
            p_shared=p_shared,
            has_contradiction=(hint_contradictions >= 1.0),
            hint_count_by_svc=hint_counts,
        )
        if next_k is None:
            break
        before_unresolved = set(unresolved)
        read_start = len(records)
        rep_n = _exec(next_k, f"{last_meta['planning_mode']}(r={r_eff:.2f},pr={p_rel_post:.2f},ps={p_shared:.2f})")
        if rep_n is None:
            break
        rep = rep_n
        positive, negative, unavail_this = _classify_probe_cells(
            records[read_start:], before_unresolved, next_k, now
        )
        if {"CONFLICTING_EVIDENCE_IDENTITY", "CONFLICTING_DIRECT_MEASUREMENTS"}.intersection(
            rep.abstention_reasons
        ):
            positive.clear()
            negative.clear()
        for svc in before_unresolved:
            hinted = next_k in raw_hints.get(svc, set())
            if svc in unavail_this:
                obs_states.setdefault(next_k, {})[svc] = "UNAVAILABLE"
            elif svc in positive:
                obs_states.setdefault(next_k, {})[svc] = "OBSERVED_POSITIVE"
                if hinted:
                    hint_hits += 1.0
            elif svc in negative:
                if hinted:
                    obs_states.setdefault(next_k, {})[svc] = "MISLEADING_HINT"
                    contradicted_map.setdefault(svc, set()).add(next_k)
                    hint_contradictions += 1.0
                else:
                    obs_states.setdefault(next_k, {})[svc] = "OBSERVED_NEGATIVE"
            else:
                obs_states.setdefault(next_k, {})[svc] = (
                    "FALSE_NEGATIVE_POSSIBLE" if hinted else "NO_EVIDENCE"
                )
        p_shared = _bayes_update_shared(
            p_shared, before_unresolved, positive,
            before_unresolved - positive - negative, next_k, beliefs
        )

    rep = _required_probe_gate(rep, required, records, now)
    if functional_cross_check or diversified_cross_check:
        rep = _scope_unresolved_bound_mismatches(rep, records, now)
    if diversified_cross_check:
        rep = _mark_diversified_scope(rep)
    cert_rc, unavail_svcs, cert_status = _certify_root_causes(rep, records, now)
    if cert_status == "ABSTAINED" and any(v for v in obs_states.values()):
        for svc in unavail_svcs:
            obs_states.setdefault("certification", {})[svc] = "INSUFFICIENT_EVIDENCE"
    return {
        "report": rep,
        "certifiable_root_causes": cert_rc,
        "certification_status": cert_status,
        "unverified_services": unavail_svcs,
        "probed_kinds": chosen,
        "probe_cost_units": cost_used,
        "hint_hits": hint_hits,
        "hint_contradictions": hint_contradictions,
        "p_reliable_hint": round(p_rel_post, 5),
        "shared_mechanism_posterior": round(p_shared, 5),
        "observation_states": obs_states,
        **last_meta,
        "trace": trace,
    }
