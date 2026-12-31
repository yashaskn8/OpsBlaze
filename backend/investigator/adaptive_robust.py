"""Reliability-aware robust contingent VOI planner for incomplete/misleading operational evidence.

Addresses Genesis XIII `acquisition.json` findings where deterministic hint trust (`0.92`)
regressed `misleading` hints from 12/64 to 6/64 and wasted budget on expensive wrong hints:
- Models an explicit Beta-posterior hint reliability `r = (a + hits) / (a + b + hits + misses)`
  updated online as probes resolve or contradict `service_health` hints.
- Computes finite-horizon observation-contingent Bellman DP over a **robust mixture** of:
  (1) accurate hints (weighted by `r`),
  (2) corrupted/unreliable hints (uniform over remaining unprobed sensors, weighted by `1 - r`),
  (3) correlated repeated-mechanism bonus (same probe resolving multiple degraded services!).
- Accounts honestly for every probe cost and call, never peeks at unrequested probe contents.
"""

from __future__ import annotations

from datetime import datetime
from functools import lru_cache
from typing import Any

from backend.investigator import causal_engine as ce
from backend.investigator.evidence_model import EvidenceSourceKind, OperationalEvidenceRecord

_SENSORS: tuple[EvidenceSourceKind, ...] = (
    "postgresql_observation",
    "resource_queue_metrics",
    "deployment_config_change",
    "application_logs",
)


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
        if not h:
            out[svc] = {k: 1.0 / n_k for k in avail_sensors}
        elif len(h) == n_k:
            out[svc] = {k: 1.0 / n_k for k in avail_sensors}
        else:
            p_h = r_hint / len(h)
            p_o = (1.0 - r_hint) / (n_k - len(h))
            out[svc] = {k: (p_h if k in h else p_o) for k in avail_sensors}
    return out


def _plan_robust_next_probe(
    services: tuple[str, ...],
    avail_sensors: tuple[EvidenceSourceKind, ...],
    beliefs: dict[str, dict[EvidenceSourceKind, float]],
    cost_map: dict[EvidenceSourceKind, int],
    calls_left: int,
    budget_left: int,
    *,
    repeated_prior: float = 0.14,
) -> EvidenceSourceKind | None:
    """Exact contingent Bellman DP maximizing posterior probability of complete resolution.

    Includes a conservative `repeated_prior` mixture so probes covering multiple degraded
    services simultaneously gain value without assuming hints are infallible!
    """
    if not services or not avail_sensors or calls_left <= 0 or budget_left <= 0:
        return None
    svcs = services[:4]
    ks = avail_sensors[:5]
    # Precompute independent per-service weights and feasible affordable choices.
    w_indep = {s: tuple(beliefs.get(s, {}).get(k, 1e-6) for k in ks) for s in svcs}
    costs = tuple(max(1, int(cost_map.get(k, 2))) for k in ks)
    # Correlated repeated-mechanism weight: shared single probe solves ALL unresolved svcs.
    shared_w = [0.0] * len(ks)
    for i in range(len(ks)):
        shared_w[i] = sum(w_indep[s][i] for s in svcs) / max(len(svcs), 1)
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
        # Count max affordable future probes; if fewer than needed? Wait, 1 probe CAN resolve multiple svcs!
        best = 0.0
        for ki in rem_ks:
            c = costs[ki]
            if c > rc:
                continue
            nxt_k = k_mask ^ (1 << ki)
            # Independent conditional hit probabilities given remaining unprobed kinds.
            hits = []
            for si in rem_svcs:
                denom = sum(w_indep[svcs[si]][j] for j in rem_ks)
                hits.append(w_indep[svcs[si]][ki] / max(denom, 1e-12))
            val = 0.0
            n_r = len(rem_svcs)
            for out_mask in range(1 << n_r):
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
            val = p_hit * 1.0 + (1.0 - p_hit) * _solve_shared(k_mask ^ (1 << ki), rp - 1, rc - c)
            if val > best:
                best = val
        return best

    full_s = (1 << len(svcs)) - 1
    full_k = (1 << len(ks)) - 1
    rem_ks = [ki for ki in range(len(ks)) if costs[ki] <= budget_left]
    if not rem_ks:
        return None
    best_ki = -1
    # Tie-break toward cheaper probes preserving optionality for contingency recovery!
    best_key = (-1.0, -1.0, -10**9, "")
    for ki in rem_ks:
        c = costs[ki]
        nxt_k = full_k ^ (1 << ki)
        # Independent branch
        v_ind = 0.0
        hits = []
        for si in range(len(svcs)):
            denom = sum(w_indep[svcs[si]][j] for j in range(len(ks)))
            hits.append(w_indep[svcs[si]][ki] / max(denom, 1e-12))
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
        # Shared repeated-mechanism branch
        p_sh = shared_p[ki]
        v_sh = p_sh + (1.0 - p_sh) * _solve_shared(nxt_k, calls_left - 1, budget_left - c)
        v_mix = (1.0 - repeated_prior) * v_ind + repeated_prior * v_sh
        # Secondary tie-break: remaining budget flexibility, then lower cost.
        key = (round(v_mix, 6), round(v_sh, 5), -c, ks[ki])
        if key > best_key:
            best_key = key
            best_ki = ki
    return ks[best_ki] if best_ki >= 0 else None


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
) -> dict[str, Any]:
    """Read-only adaptive evidence investigator with online hint-reliability Beta updates."""
    costs = dict(probe_costs) if probe_costs is not None else dict(ce.PROBE_COSTS)
    avail = set(available_probes)
    chosen: list[EvidenceSourceKind] = []
    records: list[OperationalEvidenceRecord] = []
    cost_used = 0
    hint_hits = 0.0
    hint_misses = 0.0
    trace: list[dict[str, Any]] = []

    def _exec(k: EvidenceSourceKind, reason: str) -> Any:
        nonlocal cost_used
        c = int(costs.get(k, 2))
        if k not in avail or k in chosen or len(chosen) >= max_probes or cost_used + c > max_cost_units:
            return None
        chosen.append(k)
        cost_used += c
        records.extend(available_probes.get(k, []))
        trace.append({"kind": k, "cost": c, "reason": reason})
        return ce.analyze_operational_evidence(records, now=now, detect_latent_confounders=True)

    rep = _exec("service_health", "initial_health_triage")
    if rep is None:
        rep = ce.analyze_operational_evidence([], now=now, detect_latent_confounders=True)
        return {
            "report": rep,
            "certifiable_root_causes": rep.root_causes,
            "unverified_services": (),
            "probed_kinds": chosen,
            "probe_cost_units": cost_used,
            "trace": trace,
        }

    if rep.decision == "NO_FAULT_CONFIRMED" and not rep.evidence_summary["unavailable"]:
        return {
            "report": rep,
            "certifiable_root_causes": rep.root_causes,
            "unverified_services": (),
            "probed_kinds": chosen,
            "probe_cost_units": cost_used,
            "trace": trace,
        }

    if "service_dependencies" in avail and cost_used + int(costs.get("service_dependencies", 1)) <= max_cost_units:
        rep_d = _exec("service_dependencies", "topology_disambiguation")
        if rep_d is not None:
            rep = rep_d

    # Extract declared service_health hints once (strictly from already-collected records!).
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
        avail_s = tuple(k for k in _SENSORS if k in avail and k not in chosen)
        if not avail_s or not targets:
            break
        r_hint = (hint_prior_alpha + hint_hits) / (hint_prior_alpha + hint_prior_beta + hint_hits + hint_misses)
        # Keep reliability strictly bounded inside [0.20, 0.78] so a single misleading hint
        # never triggers blind overconfidence OR throws away genuine hints!
        r_eff = max(0.20, min(0.78, r_hint))
        beliefs = _service_mechanism_beliefs(list(targets), raw_hints, avail_s, r_eff)
        next_k = _plan_robust_next_probe(
            targets, avail_s, beliefs, costs,
            max_probes - len(chosen), max_cost_units - cost_used,
            repeated_prior=repeated_prior,
        )
        if next_k is None:
            break
        before_unresolved = set(unresolved)
        rep_n = _exec(next_k, f"robust_contingent_dp(r={r_eff:.2f})")
        if rep_n is None:
            break
        rep = rep_n
        _, after_unresolved = ce._degraded_service_uncertainty(records, now, avail, set(chosen))
        resolved_now = before_unresolved - set(after_unresolved)
        # Online Beta update of service_health hint reliability whenever a hinted probe runs!
        for svc in before_unresolved:
            if next_k in raw_hints.get(svc, set()):
                if svc in resolved_now:
                    hint_hits += 1.0
                else:
                    hint_misses += 1.0
    unavail_svcs = sorted({
        r.target_service
        for r in records
        if r.source_kind != "service_health" and r.availability in {"UNAVAILABLE", "MISSING"}
    })
    health_only_ids = {r.evidence_id for r in records if r.source_kind == "service_health"}
    # Never certify a root cause supported solely by `service_health` observations
    # (whether its direct diagnostic probe returned UNAVAILABLE/MISSING or was never
    # reached under the probe budget).
    certifiable_rc = tuple(
        rc for rc in rep.root_causes
        if not all(eid in health_only_ids for eid in rc.get("supporting_evidence_ids", ()))
    )
    return {
        "report": rep,
        "certifiable_root_causes": certifiable_rc,
        "unverified_services": tuple(unavail_svcs),
        "probed_kinds": chosen,
        "probe_cost_units": cost_used,
        "hint_hits": hint_hits,
        "hint_misses": hint_misses,
        "trace": trace,
    }
