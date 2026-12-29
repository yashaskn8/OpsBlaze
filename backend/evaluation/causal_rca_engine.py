"""Large-mesh multi-modal causal RCA engine with Tarjan SCC condensation,
request-level OTel attribution, TORAI-style blind-spot reasoning, competing
hypotheses, and calibrated confidence.

Pure Python standard library + OpsBlaze sustained_shift_indicator_score ONLY
(zero numpy/scipy/networkx runtime imports) so the exact same causal engine runs
in `[dev]`-only CI, offline evaluation, and live OpsBlaze production runtime.

Zero dataset names, zero service names, zero fault labels, and zero scenario IDs
appear anywhere in inference decisions.
"""

from __future__ import annotations

import math
from collections import defaultdict, deque
from dataclasses import dataclass, replace
from typing import Any

from backend.evaluation.causal_evidence_contract import (
    finite_number,
    resolve_metric_entity,
    validate_decision_evidence,
    validate_metric_input,
    validate_modal_input,
)
from backend.evaluation.multimodal_rca import (
    _indicator_channel,
    _indicator_service,
    _log_anomaly_evidence,
    _trace_anomaly_evidence,
)
from backend.evaluation.telemetry_benchmark import (
    MAX_SAMPLES,
    sustained_shift_indicator_score,
)


@dataclass(frozen=True)
class CausalEngineConfig:
    """Ablation-controllable configuration for the large-mesh causal RCA engine."""

    enable_v2_features: bool = True
    enable_service_local_specificity: bool = True
    enable_request_level_causal: bool = True
    enable_multihop_graph: bool = True
    enable_graph_independent: bool = True
    enable_adaptive_fusion: bool = True
    enable_calibrated_selection: bool = True
    use_logs_and_traces: bool = True
    use_topology: bool = True
    # Optional Platt calibration parameters fitted exclusively on dev+val partitions:
    # P(correct) = sigmoid(cal_slope * raw_conf + cal_intercept)
    cal_slope: float | None = None
    cal_intercept: float | None = None
    abstain_margin_threshold: float = 0.06
    max_hop_depth: int = 3
    # TITAN OMEGA X v3 domain-agnostic generalization upgrades (default False for exact v2 backward parity)
    enable_kpi_specificity_normalization: bool = False
    enable_coarse_bin_onset: bool = False
    enable_edge_latency_attribution: bool = False
    enable_uncertainty_aware_calibration: bool = False
    # TITAN OMEGA XI v4 enterprise coarse-bin & monotonic-counter recovery upgrades
    enable_trend_detrended_shift: bool = False
    enable_boundary_step_contrast: bool = False
    # TITAN OMEGA XII v5 fleet-peer KPI-family specificity & SNR-gated dual-horizon onset
    enable_peer_kpi_specificity: bool = False
    # OMEGA XIII challenger only: compare directional shifts to other measured entities.
    enable_directional_peer_control: bool = False
    # Research-only successor: require exact observed phase/outcome support
    # before interpreting slow fan-out as a caller-side fault. Historical
    # version factories deliberately retain their frozen ranking semantics.
    require_observed_fanout_evidence: bool = False
    # Opt-in research challenger. The matching extractor supplies measured
    # operation-conditioned changes without historical missingness heuristics.
    require_observed_trace_comparability: bool = False
    # Further opt-in: admit only explicitly closed spans whose receipt clock is
    # available before the phase decision. Unverified event time is insufficient.
    require_closed_span_receipts: bool = False
    # Research-only: direct edge error contrasts under worst-case missing
    # statuses, no inferred path or mixed-clock temporal attribution.
    require_edge_local_corroboration: bool = False

    @classmethod
    def omega_x_v3(
        cls,
        *,
        cal_slope: float | None = None,
        cal_intercept: float | None = None,
    ) -> CausalEngineConfig:
        """Full TITAN OMEGA X v3 configuration addressing coarse-bin & shared-infra generalization."""
        return cls(
            enable_v2_features=True,
            enable_service_local_specificity=True,
            enable_request_level_causal=True,
            enable_multihop_graph=True,
            enable_graph_independent=True,
            enable_adaptive_fusion=True,
            enable_calibrated_selection=True,
            cal_slope=cal_slope,
            cal_intercept=cal_intercept,
            enable_kpi_specificity_normalization=True,
            enable_coarse_bin_onset=True,
            enable_edge_latency_attribution=True,
            enable_uncertainty_aware_calibration=True,
        )

    @classmethod
    def omega_xi_v4(
        cls,
        *,
        cal_slope: float | None = None,
        cal_intercept: float | None = None,
    ) -> CausalEngineConfig:
        """TITAN OMEGA XI v4 generalized enterprise causal configuration (zero service-name hardcoding)."""
        return cls(
            enable_v2_features=True,
            enable_service_local_specificity=True,
            enable_request_level_causal=True,
            enable_multihop_graph=True,
            enable_graph_independent=True,
            enable_adaptive_fusion=True,
            enable_calibrated_selection=True,
            cal_slope=cal_slope,
            cal_intercept=cal_intercept,
            enable_kpi_specificity_normalization=True,
            enable_coarse_bin_onset=True,
            enable_edge_latency_attribution=True,
            enable_uncertainty_aware_calibration=True,
            enable_trend_detrended_shift=True,
            enable_boundary_step_contrast=True,
        )

    @classmethod
    def omega_xii_v5(
        cls,
        *,
        cal_slope: float | None = None,
        cal_intercept: float | None = None,
    ) -> CausalEngineConfig:
        """TITAN OMEGA XII v5 fleet-peer KPI-specificity + SNR-gated dual-horizon causal configuration."""
        return cls(
            enable_v2_features=True,
            enable_service_local_specificity=True,
            enable_request_level_causal=True,
            enable_multihop_graph=True,
            enable_graph_independent=True,
            enable_adaptive_fusion=True,
            enable_calibrated_selection=True,
            cal_slope=cal_slope,
            cal_intercept=cal_intercept,
            enable_kpi_specificity_normalization=True,
            enable_coarse_bin_onset=True,
            enable_edge_latency_attribution=True,
            enable_uncertainty_aware_calibration=True,
            enable_trend_detrended_shift=True,
            enable_boundary_step_contrast=True,
            enable_peer_kpi_specificity=True,
        )

    @classmethod
    def omega_xiii_v6(cls) -> CausalEngineConfig:
        """Experimental challenger; the incumbent and v5 remain reproducible."""
        return replace(cls.omega_xi_v4(), enable_directional_peer_control=True)


def tarjan_scc(nodes: list[str], adj: dict[str, set[str]]) -> list[list[str]]:
    """Iterative Tarjan's strongly connected components in O(|V| + |E|) time.

    Iterative implementation prevents Python recursion-depth errors on 1,000+ node graphs.
    """
    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    sccs: list[list[str]] = []

    for start in nodes:
        if start in indices:
            continue
        call_stack: list[tuple[str, list[str], int]] = []
        indices[start] = lowlink[start] = index_counter
        index_counter += 1
        stack.append(start)
        on_stack.add(start)
        call_stack.append((start, sorted(adj.get(start, ())), 0))

        while call_stack:
            v, nbrs, pos = call_stack[-1]
            if pos < len(nbrs):
                call_stack[-1] = (v, nbrs, pos + 1)
                w = nbrs[pos]
                if w not in indices:
                    indices[w] = lowlink[w] = index_counter
                    index_counter += 1
                    stack.append(w)
                    on_stack.add(w)
                    call_stack.append((w, sorted(adj.get(w, ())), 0))
                elif w in on_stack:
                    lowlink[v] = min(lowlink[v], indices[w])
            else:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    lowlink[parent] = min(lowlink[parent], lowlink[v])
                if lowlink[v] == indices[v]:
                    comp: list[str] = []
                    while True:
                        w = stack.pop()
                        on_stack.remove(w)
                        comp.append(w)
                        if w == v:
                            break
                    sccs.append(sorted(comp))
    return sccs


def _condense_dag(
    nodes: list[str],
    fwd_adj: dict[str, set[str]],
) -> tuple[dict[str, int], list[list[str]], dict[int, set[int]], dict[int, set[int]]]:
    """Condense a possibly cyclic directed call graph into a DAG of SCCs."""
    sccs = tarjan_scc(nodes, fwd_adj)
    node_to_scc: dict[str, int] = {}
    for sid, comp in enumerate(sccs):
        for n in comp:
            node_to_scc[n] = sid
    dag_fwd: dict[int, set[int]] = defaultdict(set)
    dag_rev: dict[int, set[int]] = defaultdict(set)
    for u, nbrs in fwd_adj.items():
        su = node_to_scc.get(u)
        if su is None:
            continue
        for v in nbrs:
            sv = node_to_scc.get(v)
            if sv is not None and su != sv:
                dag_fwd[su].add(sv)
                dag_rev[sv].add(su)
    return node_to_scc, sccs, dag_fwd, dag_rev


def _bounded_distances(start: int, edges: dict[int, set[int]], max_depth: int) -> dict[int, int]:
    """Shortest hop count along the supplied direction, excluding the origin."""
    dist = {start: 0}
    queue = deque([start])
    while queue:
        current = queue.popleft()
        if dist[current] >= max_depth:
            continue
        for neighbor in edges.get(current, ()):
            if neighbor not in dist:
                dist[neighbor] = dist[current] + 1
                queue.append(neighbor)
    del dist[start]
    return dist


def _snr_ratio(values: dict[str, float]) -> float:
    """Compute top-1 / top-2 separation ratio for modality reliability weighting."""
    pos = sorted((v for v in values.values() if v > 0.0), reverse=True)
    if not pos:
        return 0.0
    if len(pos) == 1:
        return min(6.0, 1.0 + pos[0])
    return min(6.0, pos[0] / max(pos[1], 1e-6))


def _sigmoid(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    ex = math.exp(x)
    return ex / (1.0 + ex)


def _v2_log_scores(
    candidates: list[str],
    log_v2: dict[str, dict[str, Any]],
    *,
    enable_service_local_specificity: bool,
) -> tuple[
    dict[str, float],
    dict[str, float],
    dict[str, float],
    dict[str, float | None],
    dict[str, list[str]],
    dict[str, bool],
]:
    """Compute bounded service-local log evidence separating origin vs propagated symptoms.

    Returns:
      - err_score: service-local error & template-IDF evidence
      - behav_score: cardinality-guarded behavioral/structural template novelty
      - drop_score: specificity-weighted localized traffic collapse
      - earliest_onset: earliest post-onset log anomaly timestamp (seconds)
      - reasons: human-readable evidence citations per service
      - mostly_remote_client_err: True when a service's log errors are predominantly remote/upstream call failures
    """
    err_score: dict[str, float] = {s: 0.0 for s in candidates}
    behav_score: dict[str, float] = {s: 0.0 for s in candidates}
    drop_score: dict[str, float] = {s: 0.0 for s in candidates}
    earliest_onset: dict[str, float | None] = {s: None for s in candidates}
    reasons: dict[str, list[str]] = {s: [] for s in candidates}
    mostly_remote: dict[str, bool] = {s: False for s in candidates}

    # Count mesh-wide traffic drops to distinguish a localized crash (k_drop<=2)
    # from downstream starvation caused by an upstream/auth outage (k_drop>=3).
    k_drop = sum(
        1
        for s in candidates
        if s in log_v2
        and bool(log_v2[s].get("anomalous_traffic_drop"))
        and float(log_v2[s].get("log_drop_ratio") or 0.0) >= 0.65
    )
    if enable_service_local_specificity:
        drop_spec = 0.0 if k_drop >= 4 else (1.0 / (1.0 + 1.5 * max(0, k_drop - 1)))
    else:
        drop_spec = 1.0

    for svc in candidates:
        ls = log_v2.get(svc)
        if not ls:
            continue
        nov_err_idf = float(ls.get("novel_err_idf_score") or 0.0)
        surge_err_idf = float(ls.get("err_template_surge_idf_score") or 0.0)
        nov_behav_idf = float(ls.get("novel_behav_idf_score") or 0.0)
        nov_err_uniq = int(ls.get("novel_err_unique_count") or 0)
        nov_behav_uniq = int(ls.get("novel_behav_unique_count") or 0)
        remote_d = int(ls.get("remote_client_err_delta") or 0)
        local_d = int(ls.get("local_internal_err_delta") or 0)
        err_ratio = float(ls.get("err_surge_ratio") or 0.0)
        drop_ratio = float(ls.get("log_drop_ratio") or 0.0)

        # Detect whether error logs are predominantly client-side downstream call failures
        is_remote_only = remote_d >= 3 and local_d == 0 and nov_err_uniq <= 1
        mostly_remote[svc] = is_remote_only

        # 1. Service-local error template IDF (preserves df=1 origin errors even under mesh storms!)
        e_pts = 0.0
        if enable_service_local_specificity:
            if nov_err_idf > 0.0 or surge_err_idf > 0.0:
                e_pts = min(14.0, 2.8 * math.log1p(nov_err_idf + 0.7 * surge_err_idf))
                if local_d >= 2:
                    e_pts += min(2.5, 0.8 * math.log1p(local_d))
                if is_remote_only:
                    # Remote client error is a symptom of a failing callee, not primary root cause
                    e_pts *= 0.35
                    reasons[svc].append(f"log_remote_client_err(delta={remote_d})")
                else:
                    reasons[svc].append(
                        f"log_local_err_idf({nov_err_idf:.1f},uniq={nov_err_uniq},surge={surge_err_idf:.1f})"
                    )
            elif err_ratio >= 2.5 and int(ls.get("post_errors") or 0) >= 3:
                e_pts = min(6.0, 1.2 * math.log1p(err_ratio))
                reasons[svc].append(f"log_err_surge({err_ratio:.1f}x)")
        else:
            raw_l, raw_r = _log_anomaly_evidence(ls)
            e_pts = raw_l
            reasons[svc].extend(raw_r)

        err_score[svc] = e_pts

        # 2. Cardinality-guarded behavioral / deployment log template novelty (df-weighted)
        if nov_behav_idf >= 1.5 and nov_behav_uniq >= 1:
            b_pts = min(13.0, 2.6 * math.log1p(nov_behav_idf))
            behav_score[svc] = b_pts
            reasons[svc].append(f"log_behav_novelty_idf({nov_behav_idf:.1f},uniq={nov_behav_uniq})")

        # 3. Localized traffic collapse (starvation-guarded!)
        if bool(ls.get("anomalous_traffic_drop")) and drop_ratio >= 0.65 and drop_spec > 0.0:
            d_pts = 8.5 * min(1.0, drop_ratio) * drop_spec
            drop_score[svc] = d_pts
            reasons[svc].append(f"log_localized_drop({drop_ratio:.2f},k={k_drop})")

        t_err = ls.get("first_novel_err_onset_s")
        t_beh = ls.get("first_novel_behav_onset_s")
        onsets = [float(x) for x in (t_err, t_beh) if x is not None]
        if onsets:
            earliest_onset[svc] = min(onsets)

    return err_score, behav_score, drop_score, earliest_onset, reasons, mostly_remote


def _admitted_trace_source(
    trace: dict[str, Any] | None, candidates: list[str],
) -> dict[str, Any] | None:
    """A bounded prefix or metadata-only summary cannot become a modality.

    Historical dense summaries may not carry observation counters. An
    explicitly incomplete observed receipt is unavailable, not evidence.
    Topology-only context remains available but is not measured status support.
    """
    if not isinstance(trace,dict):
        return None
    counts,stats = trace.get("observation_counts"),trace.get("service_stats",{})
    if ("observation_counts" in trace and (
        not isinstance(counts,dict) or type(counts.get("row_budget_reached")) is not int
        or counts["row_budget_reached"] != 0
    )) or not isinstance(stats,dict):
        return None
    if (not any(isinstance(stats.get(s),dict) and bool(stats[s]) for s in candidates)
            and not (trace.get("edges") or trace.get("edges_v2"))):
        return None
    return trace


def _valid_expected_closed_span_window(expected: object) -> bool:
    from backend.evaluation.closed_span_observations import valid_scope_token

    if not isinstance(expected, tuple) or len(expected) != 4 or not valid_scope_token(expected[0]):
        return False
    r, b, q = expected[1:]
    return all(finite_number(v) and abs(v) <= 253402300799 for v in (r, b, q)) and r < b < q


def _closed_span_receipt_compatible(
    trace: dict[str, Any], expected: tuple[str, float, float, float] | None
) -> bool:
    """Check caller-bound clock/roster consistency, not cryptographic provenance."""
    r = trace.get("closed_span_receipt")
    if (expected is None or not isinstance(r, dict) or r.get("schema") != "closed-span-receipt-v2"
            or r.get("clock_policy") != "receipt_bound" or r.get("case_token") != expected[0]):
        return False
    clocks = tuple(r.get(k) for k in ("reference_start_s", "boundary_s", "query_end_s"))
    if not all(finite_number(v) and abs(v) <= 253402300799 for v in clocks) or clocks != expected[1:]:
        return False
    counters = ("invalid", "outside_start_window", "incomplete_by_boundary",
                "receipt_unknown", "invalid_receipt_chronology", "receipt_after_boundary", "retained")
    values = tuple(r.get(k) for k in (*counters, "scanned", "retained_receipt_known"))
    if any(type(v) is not int or not 0 <= v <= 500_000 for v in values):
        return False
    counts = trace.get("observation_counts")
    if not (r["scanned"] == sum(r[k] for k in counters)
            and r["retained_receipt_known"] == r["retained"]
            and isinstance(counts, dict) and type(counts.get("rows_read")) is int
            and counts["rows_read"] == r["retained"]
            and type(counts.get("row_budget_reached")) is int and counts["row_budget_reached"] == 0):
        return False
    stats = trace.get("service_stats")
    if not isinstance(stats, dict) or len(stats) > 500_000:
        return False
    total = known = 0
    for row in stats.values():
        if not isinstance(row, dict):
            return False
        for side in ("pre", "post"):
            n, k, err = (row.get(f"{side}_{key}") for key in ("spans", "known_statuses", "errors"))
            if (any(type(v) is not int for v in (n, k, err)) or not 0 <= err <= k <= n <= r["retained"]):
                return False
            total += n
            known += k
    coverage = trace.get("status_code_coverage")
    return (total <= r["retained"] and finite_number(coverage)
            and coverage == round(known / max(1, total), 4))


def _observed_operation_trace_scores(
    candidates: list[str], trace: dict[str, Any]
) -> tuple[dict[str, float], dict[str, float], dict[str, float | None], dict[str, list[str]]]:
    """Score operation-conditioned symptom change, not proof of span origin.

    Scope: summaries from extract_observed_trace_features. Missing operation,
    phase, status support or invalid numeric fields are not negative evidence.
    A complete observed span roster is not a complete request or dependency roster.
    """
    from backend.evaluation.observation_bounds import observed_rate_bounds

    scores = dict.fromkeys(candidates, 0.0)
    novelty = dict.fromkeys(candidates, 0.0)
    onset = dict.fromkeys(candidates)
    reasons: dict[str, list[str]] = {svc: [] for svc in candidates}
    stats = trace.get("service_stats")
    counts = trace.get("observation_counts")
    if (not isinstance(counts, dict) or type(counts.get("row_budget_reached")) is not int
            or counts["row_budget_reached"] != 0 or not isinstance(stats, dict)):
        return scores, novelty, onset, reasons
    for svc in candidates:
        row = stats.get(svc)
        if not isinstance(row, dict):
            continue
        pre, post = row.get("pre_spans"), row.get("post_spans")
        if not all(type(n) is int and 5 <= n <= 10**12 for n in (pre, post)):
            continue
        # Invariants constrain aggregate claims, without pretending arbitrary
        # supplied summaries are authenticated raw span observations.
        counts_bound = min(pre, post) // 5
        pre_status = observed_rate_bounds(row.get("pre_errors"), row.get("pre_known_statuses"), pre)
        post_status = observed_rate_bounds(row.get("post_errors"), row.get("post_known_statuses"), post)
        support = row.get("matched_op_status_bounds")
        delta = row.get("max_op_err_delta_lower_bound")
        if (
            pre_status is not None and post_status is not None and row["post_errors"] >= 3
            and type(support) is int and 1 <= support <= counts_bound
            and finite_number(delta) and 0.15 <= delta <= 1.0
        ):
            scores[svc] += min(7.0, 12.0 * delta)
            reasons[svc].append(f"trace_matched_operation_observed_error_lower_bound({delta:.2f})")
        duration_support = row.get("matched_op_duration_comparisons")
        ratio = row.get("max_matched_op_duration_ratio")
        if (
            type(duration_support) is int and 1 <= duration_support <= counts_bound
            and finite_number(ratio) and 2.2 <= ratio <= 2**53 / 500
        ):
            scores[svc] += min(7.5, 2.2 * math.log1p(ratio))
            reasons[svc].append(f"trace_matched_operation_inclusive_latency({ratio:.1f}x)")
    return scores, novelty, onset, reasons


def _v2_trace_scores(
    candidates: list[str],
    trace_v2: dict[str, Any],
    *,
    enable_request_level_causal: bool,
    enable_service_local_specificity: bool,
) -> tuple[
    dict[str, float],
    dict[str, float],
    dict[str, float | None],
    dict[str, list[str]],
]:
    """Compute request-level OTel causal trace evidence (leaf errors, self-time, novel ops)."""
    err_lat_score: dict[str, float] = {s: 0.0 for s in candidates}
    nov_op_score: dict[str, float] = {s: 0.0 for s in candidates}
    earliest_onset: dict[str, float | None] = {s: None for s in candidates}
    reasons: dict[str, list[str]] = {s: [] for s in candidates}

    stats = trace_v2.get("service_stats") or {}
    if not stats:
        return err_lat_score, nov_op_score, earliest_onset, reasons

    k_span_drop = sum(
        1
        for s in candidates
        if s in stats
        and int(stats[s].get("pre_spans") or 0) >= 20
        and int(stats[s].get("post_spans") or 0) <= max(1, int(0.10 * int(stats[s].get("pre_spans") or 0)))
    )
    span_drop_spec = (0.0 if k_span_drop >= 4 else 1.0 / (1.0 + 1.5 * max(0, k_span_drop - 1))) if enable_service_local_specificity else 1.0

    for svc in candidates:
        st = stats.get(svc)
        if not st:
            continue
        pts = 0.0
        if enable_request_level_causal:
            # 1. Request-level leaf error localization (failing span with zero failing children)
            leaf_pre = max(0, int(st.get("local_leaf_pre_errors") or 0))
            leaf_post = max(0, int(st.get("local_leaf_post_errors") or 0))
            prop_post = max(0, int(st.get("propagated_post_errors") or 0))
            pre_s = max(1, int(st.get("pre_spans") or 0))
            post_s = max(1, int(st.get("post_spans") or 0))
            if leaf_post >= 3 and (leaf_post / post_s) >= max(0.03, 2.0 * (leaf_pre / pre_s)):
                # Penalize if service mostly propagates child errors instead of originating leaf errors
                origin_ratio = leaf_post / max(1, leaf_post + prop_post)
                leaf_pts = min(10.0, 2.6 * math.log1p(leaf_post / max(1, leaf_pre)) * (0.4 + 0.6 * origin_ratio))
                pts += leaf_pts
                reasons[svc].append(f"trace_leaf_errors(leaf={leaf_post},prop={prop_post})")
            elif float(st.get("max_op_err_delta") or 0.0) >= 0.15:
                op_err_pts = min(7.0, 12.0 * float(st["max_op_err_delta"]))
                pts += op_err_pts
                reasons[svc].append(f"trace_op_err_delta({float(st['max_op_err_delta']):.2f})")

            # 2. Span self-time jump (local processing slowness, NOT waiting on slow callees!)
            pre_self_p90 = float(st.get("pre_self_p90_us") or 0.0)
            post_self_p90 = float(st.get("post_self_p90_us") or 0.0)
            op_self_ratio = float(st.get("max_op_self_lat_ratio") or 1.0)
            if pre_self_p90 >= 500.0 and post_self_p90 >= max(pre_self_p90 * 2.0, pre_self_p90 + 5000.0):
                self_pts = min(8.5, 2.6 * math.log1p(post_self_p90 / pre_self_p90))
                pts += self_pts
                reasons[svc].append(f"trace_self_p90_jump({post_self_p90 / pre_self_p90:.1f}x)")
            elif op_self_ratio >= 2.2:
                op_lat_pts = min(7.5, 2.2 * math.log1p(op_self_ratio))
                pts += op_lat_pts
                reasons[svc].append(f"trace_op_self_lat({op_self_ratio:.1f}x)")

            # 3. Localized span drop (starvation-guarded)
            if (
                int(st.get("pre_spans") or 0) >= 20
                and int(st.get("post_spans") or 0) <= max(1, int(0.10 * int(st.get("pre_spans") or 0)))
                and span_drop_spec > 0.0
            ):
                pts += 5.5 * span_drop_spec
                reasons[svc].append(f"trace_localized_span_drop(k={k_span_drop})")

            # 4. Per-operation structural novelty (new operations post-onset, cross-service IDF)
            nov_op_idf = float(st.get("novel_ops_idf_score") or 0.0)
            if nov_op_idf > 0.0:
                nop_pts = min(11.0, 2.8 * math.log1p(nov_op_idf))
                nov_op_score[svc] = nop_pts
                reasons[svc].append(f"trace_novel_ops_idf({nov_op_idf:.1f},n={int(st.get('novel_ops_count') or 0)})")
        else:
            raw_t, raw_r = _trace_anomaly_evidence(st)
            pts = raw_t
            reasons[svc].extend(raw_r)

        err_lat_score[svc] = pts
        t_le = st.get("first_leaf_err_onset_s")
        t_no = st.get("first_novel_op_onset_s")
        onsets = [float(x) for x in (t_le, t_no) if x is not None]
        if onsets:
            earliest_onset[svc] = min(onsets)

    return err_lat_score, nov_op_score, earliest_onset, reasons


def _mann_whitney_step_score(pre: list[float], post: list[float]) -> float:
    """Domain-agnostic non-parametric rank-biserial step separation for coarse-binned series.

    Detects sharp regime shifts on short (60s-binned) windows while down-weighting chronic
    pre-fault volatility / pre-existing linear drift.
    """
    n1, n2 = len(pre), len(post)
    if n1 < 4 or n2 < 4:
        return 0.0
    # Compute rank-biserial separation U / (n1*n2) in [0, 1] -> distance from 0.5 in [0, 1]
    greater = 0.0
    for y in post:
        for x in pre:
            if y > x:
                greater += 1.0
            elif y == x:
                greater += 0.5
    auc = greater / (n1 * n2)
    rb = abs(2.0 * auc - 1.0)  # 0 = overlapping, 1 = complete separation
    # Measure immediate step sharpness vs pre-fault internal variability
    s_pre = sorted(pre)
    med_pre = s_pre[n1 >> 1]
    mad_pre = sorted(abs(x - med_pre) for x in pre)[n1 >> 1]
    scale = max(1.4826 * mad_pre, 0.05 * abs(med_pre), 1e-6)
    s_post_early = sorted(post[: min(4, n2)])
    med_early = s_post_early[len(s_post_early) >> 1]
    jump_z = abs(med_early - med_pre) / scale
    # Penalize pre-fault drift (first half vs second half of pre-window)
    half = max(2, n1 // 2)
    pre_first = sorted(pre[:half])[half // 2]
    pre_second = sorted(pre[half:])[len(pre[half:]) // 2]
    pre_drift = abs(pre_second - pre_first) / scale
    stability = 1.0 / (1.0 + 0.35 * max(0.0, pre_drift - 1.5))
    return min(24.0, rb * (1.0 + 2.4 * math.log1p(jump_z)) * stability * 4.0)


def _detrend_monotonic_or_linear_series(pre: list[float], post: list[float]) -> tuple[list[float], list[float], bool]:
    """Detect monotonic counters or strong linear pre-trends and return detrended residuals.

    Eliminates false anomaly inflation on cumulative OS/DB counters without harming genuine
    step-change or slope-break faults.
    """
    n = len(pre)
    if n < 5:
        return pre, post, False
    diffs = [pre[i + 1] - pre[i] for i in range(n - 1)]
    non_zero = [d for d in diffs if abs(d) > 1e-12]
    if not non_zero:
        return pre, post, False
    up_frac = sum(1 for d in diffs if d >= -1e-12) / len(diffs)
    dn_frac = sum(1 for d in diffs if d <= 1e-12) / len(diffs)
    t_mean = (n - 1) / 2.0
    y_mean = sum(pre) / n
    s_tt = sum((i - t_mean) ** 2 for i in range(n))
    if s_tt <= 1e-12:
        return pre, post, False
    slope = sum((i - t_mean) * (pre[i] - y_mean) for i in range(n)) / s_tt
    intercept = y_mean - slope * t_mean
    ss_tot = sum((y - y_mean) ** 2 for y in pre)
    ss_res = sum((pre[i] - (intercept + slope * i)) ** 2 for i in range(n))
    r2 = 1.0 - (ss_res / ss_tot) if ss_tot > 1e-12 else 0.0
    if r2 >= 0.72 or max(up_frac, dn_frac) >= 0.85:
        pre_res = [pre[i] - (intercept + slope * i) for i in range(n)]
        post_res = [post[j] - (intercept + slope * (n + j)) for j in range(len(post))]
        return pre_res, post_res, True
    return pre, post, False


def _boundary_step_multiplier(pre: list[float], post: list[float]) -> float:
    """Reward sharp discontinuities right at the pre->post boundary and attenuate pre-existing drift."""
    n1, n2 = len(pre), len(post)
    if n1 < 5 or n2 < 3:
        return 1.0
    s_pre = sorted(pre)
    med_all = s_pre[n1 >> 1]
    mad_all = sorted(abs(x - med_all) for x in pre)[n1 >> 1]
    scale = max(1.4826 * mad_all, 0.05 * abs(med_all), 1e-6)

    k_pre = min(4, max(2, n1 // 3))
    k_post = min(4, n2)
    early_pre = sorted(pre[:k_pre])[k_pre >> 1]
    late_pre = sorted(pre[-k_pre:])[k_pre >> 1]
    early_post = sorted(post[:k_post])[k_post >> 1]

    pre_drift = abs(late_pre - early_pre) / scale
    boundary_jump = abs(early_post - late_pre) / scale

    # If the shift happened BEFORE fault onset (large pre_drift, small boundary_jump), strongly attenuate
    if pre_drift >= 2.0 and boundary_jump < 0.75 * pre_drift:
        return max(0.20, boundary_jump / max(pre_drift, 1e-6))
    # If pre-window was calm and a crisp step occurred immediately at onset, reward specificity
    if boundary_jump >= 3.5 and pre_drift <= 1.2:
        return min(1.35, 1.0 + 0.08 * math.log1p(boundary_jump))
    return 1.0


def _kpi_family_key(col: str, svc: str) -> str:
    """Extract normalized KPI family name (stripping entity prefix and trailing numeric sensor IDs)."""
    suffix = col[len(svc) + 1:] if col.startswith(f"{svc}_") else col
    if "_" in suffix:
        head, tail = suffix.rsplit("_", 1)
        if tail.isdigit():
            return head
    return suffix


def _directional_peer_residual(
    records: list[tuple[str, str, str, float, int, int]],
) -> list[tuple[str, str, str, float, int]]:
    """Suppress common-mode signals only with at least three *other* measured entities.

    Unlike positive-only pooling, unchanged peers supply genuine observations with
    score zero. Opposite directions are not corroborating evidence of common drift.
    One peer contributes at most one score per family/direction despite many sensors.
    Leave-one-entity-out medians use sorted rank indices (not quadratic pair tables).
    Half the local shift is retained: propagated symptoms do not refute a local cause.
    """
    peers: dict[str, dict[str, dict[int, float]]] = defaultdict(dict)
    for svc, _col, family, score, _onset, sign in records:
        directions = peers[family].setdefault(svc, {})
        if sign:
            directions[sign] = max(score, directions.get(sign, 0.0))
    reference: dict[tuple[str, int, str], float] = {}
    for family, members in peers.items():
        if len(members) < 4:
            continue
        for sign in (-1, 1):
            values = sorted(
                (directions.get(sign, 0.0), svc) for svc, directions in members.items()
            )
            n = len(values) - 1
            lo, hi = (n - 1) // 2, n // 2
            for i, (_, svc) in enumerate(values):
                reference[family, sign, svc] = 0.5 * (
                    values[lo + (i <= lo)][0] + values[hi + (i <= hi)][0]
                )
    return [
        (
            svc,
            col,
            family,
            score - 0.5 * min(score, reference.get((family, sign, svc), 0.0)),
            onset,
        )
        for svc, col, family, score, onset, sign in records
    ]


def _admitted_metric_series(
    candidates: list[str], series: dict[str, tuple[list[float], list[float]]], *, strict_entity: bool,
) -> dict[str, tuple[list[float], list[float]]]:
    """Keep only candidate-bound, numerically bounded sources, not fake zeros.

    The legacy whole-case input is not strict-v6 validated; isolate an
    unrepresentable column so independent source evidence remains usable. The
    established strict numeric bound protects downstream squares, sums and
    relative shifts as well as the original float representation.
    """
    admitted = {}
    roster = set(candidates)
    for col, pair in series.items():
        if not isinstance(col, str):
            continue
        svc = resolve_metric_entity(col, roster) if strict_entity else _indicator_service(col, candidates)
        if svc not in roster or not isinstance(pair, (list, tuple)) or len(pair) != 2:
            continue
        if any(not isinstance(window, (list, tuple)) for window in pair):
            continue
        if len(pair[0]) + len(pair[1]) > MAX_SAMPLES or not all(finite_number(v) for window in pair for v in window):
            continue
        # The scoring kernel accepts lists; strict input validation already
        # permits tuples as well. Preserve exact values and chronological order.
        admitted[col] = tuple(window if isinstance(window, list) else list(window) for window in pair)
    return admitted


def _candidate_precomputed_metrics(
    candidates: list[str], metrics: tuple[dict[str, tuple[float, int, str]], dict[str, int]],
) -> tuple[dict[str, tuple[float, int, str]], dict[str, int]]:
    """Bind compatibility caches to the current candidate roster and types."""
    measured, counts = metrics
    bound = {}
    for svc in candidates:
        value = measured.get(svc)
        if not isinstance(value, (list, tuple)) or len(value) != 3:
            continue
        score, onset, channel = value
        if finite_number(score) and score >= 0 and type(onset) is int and 0 <= onset <= 10**9 and isinstance(channel, str):
            bound[svc] = (score, onset, channel)
    return bound, {svc: counts[svc] for svc in bound if type(counts.get(svc)) is int and counts[svc] >= 0}


def compute_metric_signals(
    candidates: list[str],
    series_by_column: dict[str, tuple[list[float], list[float]]],
    *,
    enable_kpi_specificity_normalization: bool = False,
    enable_coarse_bin_onset: bool = False,
    enable_trend_detrended_shift: bool = False,
    enable_boundary_step_contrast: bool = False,
    enable_peer_kpi_specificity: bool = False,
    enable_directional_peer_control: bool = False,
) -> tuple[dict[str, tuple[float, int, str]], dict[str, int]]:
    """Compute per-service sustained-shift metric best scores & anomalous column counts."""
    metric_best: dict[str, tuple[float, int, str]] = {}
    anomalous_cols_per_svc: dict[str, int] = defaultdict(int)
    kpi_counts_per_svc: dict[str, int] = defaultdict(int)
    if enable_directional_peer_control:
        validate_metric_input(candidates, series_by_column)
    series_by_column = _admitted_metric_series(candidates, series_by_column, strict_entity=enable_directional_peer_control)
    cand_set = set(candidates)

    if enable_kpi_specificity_normalization:
        for col, (pre, post) in series_by_column.items():
            if len(pre) >= 5 and len(post) >= 5:
                svc = resolve_metric_entity(col, cand_set) if enable_directional_peer_control else _indicator_service(col, candidates)
                if svc in cand_set:
                    kpi_counts_per_svc[svc] += 1

    # Collect per-column scores so v5 fleet-peer KPI-family normalization can cancel common-mode fleet drift!
    col_records: list[tuple[str, str, str, float, int]] = []
    signed_records: list[tuple[str,str,str,float,int,int]] = []
    for col, (raw_pre, raw_post) in series_by_column.items():
        if len(raw_pre) < 5 or len(raw_post) < 5:
            continue
        svc = resolve_metric_entity(col, cand_set) if enable_directional_peer_control else _indicator_service(col, candidates)
        if svc not in cand_set:
            continue

        pre, post = raw_pre, raw_post
        was_detrended = False
        if enable_trend_detrended_shift:
            pre, post, was_detrended = _detrend_monotonic_or_linear_series(raw_pre, raw_post)

        # For detrended monotonic counters, anchor floor to original pre-magnitude so tiny rounding noise never explodes
        base_floor = (
            max(1e-6, 0.02 * abs(sorted(raw_pre)[len(raw_pre) >> 1]))
            if was_detrended else 1e-6
        )
        sc, onset = sustained_shift_indicator_score(
            pre,
            post,
            persistence=min(5, len(post)),
            threshold=3.5,
            relative_floor=0.05,
            floor=base_floor,
            early_weight=0.45,
            early_horizon=60,
        )

        # Coarse-bin onset enhancement (active only on low-sample coarse windows e.g. 60s bins)
        is_coarse = enable_coarse_bin_onset and len(pre) <= 20 and len(post) <= 15
        if is_coarse:
            mw_sc = _mann_whitney_step_score(pre, post)
            sc = 0.55 * sc + 0.45 * mw_sc
            # OMEGA XII v5: SNR-gated early-onset check (catches crisp 2-4 min faults with calm pre-window
            # without admitting noisy pre-drifting blips!)
            if enable_peer_kpi_specificity and len(post) >= 4:
                post_early = post[: min(5, len(post))]
                sc_early, onset_early = sustained_shift_indicator_score(
                    pre,
                    post_early,
                    persistence=min(2, len(post_early)),
                    threshold=4.5,
                    relative_floor=0.05,
                    floor=base_floor,
                    early_weight=0.45,
                    early_horizon=10,
                )
                b_mult = _boundary_step_multiplier(pre, post_early)
                if b_mult >= 1.10 and sc_early > sc:
                    sc = 0.70 * sc_early + 0.30 * sc
                    onset = min(onset, onset_early)

        # Pre->post boundary continuity contrast (attenuates pre-existing drift, rewards onset-aligned steps)
        if enable_boundary_step_contrast:
            sc *= _boundary_step_multiplier(pre, post)

        # Multiple-testing & pre-fault instability normalization (prevents shared high-KPI hubs dominating)
        if enable_kpi_specificity_normalization:
            k_cnt = max(1, kpi_counts_per_svc[svc])
            alpha_k = 0.22 if enable_trend_detrended_shift else 0.14
            bonf_factor = 1.0 / (1.0 + alpha_k * math.log(float(k_cnt)))
            # Down-weight KPIs with high pre-fault baseline jitter/drift
            half = max(2, len(pre) // 2)
            p1 = sorted(pre[:half])[half // 2]
            p2 = sorted(pre[half:])[len(pre[half:]) // 2]
            med = sorted(pre)[len(pre) >> 1]
            mad = max(1.4826 * sorted(abs(x - med) for x in pre)[len(pre) >> 1], 0.05 * abs(med), 1e-6)
            drift_ratio = abs(p2 - p1) / mad
            drift_pen = 1.0 / (1.0 + 0.25 * max(0.0, drift_ratio - 2.0))
            sc *= bonf_factor * drift_pen

        record = (svc, col, _kpi_family_key(col, svc), sc, onset)
        col_records.append(record)
        if enable_directional_peer_control:
            diff = sorted(post)[len(post)//2] - sorted(pre)[len(pre)//2]
            signed_records.append((*record, (diff>0) - (diff<0)))

    if enable_directional_peer_control:
        col_records = _directional_peer_residual(signed_records)

    # OMEGA XII v5: Cross-entity fleet-peer KPI-family specificity (CIRCA/RCD local-intervention principle)
    # Cancels common-mode fleet drift when >=3 peer entities share the same KPI family!
    if enable_peer_kpi_specificity and col_records:
        fam_by_svc: dict[str, dict[str, float]] = defaultdict(dict)
        for svc, _col, fam, sc, _onset in col_records:
            prev_f = fam_by_svc[fam].get(svc, 0.0)
            if sc > prev_f:
                fam_by_svc[fam][svc] = sc

        fam_peer_med: dict[str, float] = {}
        fam_peer_q75: dict[str, float] = {}
        for fam, svc_map in fam_by_svc.items():
            if len(svc_map) >= 3:
                vals = sorted(svc_map.values())
                fam_peer_med[fam] = vals[len(vals) // 2]
                fam_peer_q75[fam] = vals[int(0.75 * (len(vals) - 1))]

        adjusted: list[tuple[str, str, str, float, int]] = []
        for svc, col, fam, sc, onset in col_records:
            if fam in fam_peer_med:
                p_med = fam_peer_med[fam]
                p_q75 = fam_peer_q75[fam]
                # Subtract common-mode fleet median; reward isolated outlier standing far above peer Q75
                excess = max(0.0, sc - 0.85 * p_med)
                peer_ratio = (excess / max(0.5, p_q75)) if excess > 0 else 0.0
                specificity_boost = min(1.35, 1.0 + 0.12 * math.log1p(max(0.0, peer_ratio - 1.5)))
                sc = excess * specificity_boost
            adjusted.append((svc, col, fam, sc, onset))
        col_records = adjusted

    for svc, col, _fam, sc, onset in col_records:
        if sc >= 3.5:
            anomalous_cols_per_svc[svc] += 1
        prev = metric_best.get(svc)
        if prev is None or sc > prev[0] or (sc == prev[0] and onset < prev[1]):
            metric_best[svc] = (sc, onset, _indicator_channel(col, svc))
    return metric_best, anomalous_cols_per_svc


def _observed_fanout_callee_compatible(stats: dict[str, Any]) -> bool:
    """A narrow observational gate, never proof that a callee is healthy.

    Exact per-service counts are emitted by the observed-span extractor. A
    rounded global coverage, missing phase, or numeric sentinel is not enough.
    """
    pre, post = stats.get("pre_spans"), stats.get("post_spans")
    known_pre, known_post = stats.get("pre_known_statuses"), stats.get("post_known_statuses")
    leaf_errors = stats.get("local_leaf_post_errors")
    if not (
        type(pre) is int and type(post) is int and min(pre, post) >= 5
        and type(known_pre) is int and known_pre == pre
        and type(known_post) is int and known_post == post
        and type(leaf_errors) is int and 0 <= leaf_errors < 3
    ):
        return False
    pre_self, post_self = stats.get("pre_self_p90_us"), stats.get("post_self_p90_us")
    return (
        type(pre_self) in (int, float) and type(post_self) in (int, float)
        and 0 < pre_self <= 1e100 and 0 <= post_self <= 1e100
        and post_self < 1.8 * pre_self
    )


def _observed_fanout_edge_supported(edge: dict[str, Any]) -> bool:
    pre, post, ratio = edge.get("pre_calls"), edge.get("post_calls"), edge.get("lat_ratio")
    return (
        type(pre) is int and type(post) is int and min(pre, post) >= 5
        and type(ratio) in (int, float) and 2.0 <= ratio <= 1e100
    )


def _hypothesis_modalities(
    service: str, metrics: dict[str, tuple[float, int, str]],
    logs: dict[str, dict[str, Any]] | None, traces: dict[str, Any] | None,
    trace_is_v2: bool,
) -> tuple[list[str], list[str]]:
    """Report observed modalities for this exact candidate, never cohort totals."""
    stats = ((traces or {}).get("service_stats") or {}).get(service)
    present = []
    missing = []
    for name, seen in (("metrics", service in metrics), ("logs", bool((logs or {}).get(service))), ("traces", bool(stats))):
        (present if seen else missing).append(name)
    if trace_is_v2 and stats:
        pre, post = stats.get("pre_known_statuses"), stats.get("post_known_statuses")
        pre_total, post_total = stats.get("pre_spans"), stats.get("post_spans")
        if all(type(n) is int for n in (pre, post, pre_total, post_total)) and 0 <= pre <= pre_total and 0 <= post <= post_total:
            if pre + post == 0:
                missing.append("trace_status_codes_null")
            elif pre < pre_total or post < post_total:
                missing.append("trace_status_codes_partial")
        elif (traces or {}).get("status_code_coverage") == 0.0:
            missing.append("trace_status_codes_null")
    return present, missing


def rank_causal_case(
    *,
    candidates: list[str],
    series_by_column: dict[str, tuple[list[float], list[float]]],
    log_summary: dict[str, dict[str, Any]] | None = None,
    trace_summary: dict[str, Any] | None = None,
    log_v2: dict[str, dict[str, Any]] | None = None,
    trace_v2: dict[str, Any] | None = None,
    change_services: set[str] | None = None,
    config: CausalEngineConfig | None = None,
    precomputed_metrics: tuple[dict[str, tuple[float, int, str]], dict[str, int]] | None = None,
    expected_closed_span_window: tuple[str, float, float, float] | None = None,
) -> dict[str, Any]:
    """Run the modular large-mesh causal RCA engine with competing hypotheses & calibration."""
    cfg = config or CausalEngineConfig()
    if expected_closed_span_window is not None and (
        not cfg.require_closed_span_receipts or not _valid_expected_closed_span_window(expected_closed_span_window)
    ):
        raise ValueError("invalid or unused expected closed span window")
    if cfg.require_closed_span_receipts and not cfg.require_observed_trace_comparability:
        raise ValueError("closed span receipts require observed operation trace mode")
    if type(cfg.require_edge_local_corroboration) is not bool or (
        cfg.require_edge_local_corroboration and not cfg.require_observed_trace_comparability
    ):
        raise ValueError("edge-local corroboration requires observed operation trace mode")
    if cfg.require_observed_trace_comparability and (cfg.cal_slope is not None or cfg.cal_intercept is not None):
        raise ValueError("observed operation trace mode requires separately qualified calibration")
    if cfg.enable_directional_peer_control or cfg.require_closed_span_receipts or cfg.require_edge_local_corroboration:
        if precomputed_metrics is not None:
            if cfg.enable_directional_peer_control:
                raise ValueError("v6 requires source metrics, not unbound precomputed scores")
            if cfg.require_edge_local_corroboration:
                raise ValueError("edge-local corroboration requires source metrics")
            raise ValueError("closed span receipt mode requires source metrics")
        validate_metric_input(candidates, series_by_column)
        validate_modal_input(log_summary, trace_summary, log_v2, trace_v2)
        validate_decision_evidence((log_summary, log_v2), (trace_summary, trace_v2), change_services, candidates)
    if not candidates:
        return {
            "ranking": [],
            "hypotheses": [],
            "confidence": 0.0,
            "raw_confidence": 0.0,
            "abstain": True,
            "abstain_reason": "no_candidate_services",
            "evidence_quality": 0.0,
            "fusion_mode": "empty",
            **({"root_set_complete": False, "confidence_kind": "uncalibrated_ranking_score_not_root_set_probability",
                "possible_root_hypotheses": [], "qualified_direct_edge_contrasts": [],
                "edge_contrast_status": "NO_CANDIDATE_SERVICES"} if cfg.require_edge_local_corroboration else {}),
        }

    # 1. Exact incumbent per-service sustained-shift metric scoring (guarantees 0 regression on RE1!)
    series_by_column = _admitted_metric_series(candidates, series_by_column, strict_entity=cfg.enable_directional_peer_control)
    if precomputed_metrics is not None:
        metric_best, anomalous_cols_per_svc = _candidate_precomputed_metrics(candidates, precomputed_metrics)
    else:
        metric_best, anomalous_cols_per_svc = compute_metric_signals(
            candidates,
            series_by_column,
            enable_kpi_specificity_normalization=cfg.enable_kpi_specificity_normalization,
            enable_coarse_bin_onset=cfg.enable_coarse_bin_onset,
            enable_trend_detrended_shift=cfg.enable_trend_detrended_shift,
            enable_boundary_step_contrast=cfg.enable_boundary_step_contrast,
            enable_peer_kpi_specificity=cfg.enable_peer_kpi_specificity,
            enable_directional_peer_control=cfg.enable_directional_peer_control,
        )

    use_log_src = (log_v2 if (cfg.enable_v2_features and log_v2) else log_summary) if cfg.use_logs_and_traces else None
    use_trace_src = (trace_v2 if (cfg.enable_v2_features and trace_v2) else trace_summary) if cfg.use_logs_and_traces else None
    # An unqualified trace must not alter fusion mode, confidence, metadata
    # presence or the ranking through other modalities just by being supplied.
    if cfg.require_closed_span_receipts and not _closed_span_receipt_compatible(use_trace_src or {}, expected_closed_span_window):
        use_trace_src = None
    use_trace_src = _admitted_trace_source(use_trace_src,candidates)
    # Do not rebuild a causal DAG from call edges. This optional evidence
    # path works on actual direct child outcome contrasts of the strict
    # observed-span summary, without consulting its unqualified onset indices.
    edge_info = None
    edge_cycles: list[list[str]] = []
    cyclic_ids: dict[str, int] = {}
    edge_support: dict[str, set[str]] = defaultdict(set)
    boosted_edges: set[str] = set()
    if cfg.require_edge_local_corroboration:
        from backend.evaluation.edge_local_attribution import qualified_edge_contrasts

        edge_info = qualified_edge_contrasts(use_trace_src if cfg.use_topology else None, candidates)
        observed_adj: dict[str, set[str]] = defaultdict(set)
        roster = set(candidates)
        if cfg.use_topology and edge_info.status == "OBSERVED_EDGE_CONTRASTS_NOT_CAUSAL_PATHS":
            for caller, callee in (use_trace_src or {}).get("edges", ()):
                if caller in roster and callee in roster and caller != callee:
                    observed_adj[caller].add(callee)
        if observed_adj:
            edge_cycles = sorted(c for c in tarjan_scc(candidates, observed_adj) if len(c) > 1)
            cyclic_ids = {svc: i for i, cycle in enumerate(edge_cycles) for svc in cycle}
        for edge in edge_info.contrasts:
            if edge.caller in cyclic_ids and cyclic_ids.get(edge.callee) == cyclic_ids[edge.caller]:
                continue
            edge_support[edge.callee].add(edge.caller)

    def possible_roots(local_hypotheses: set[str]) -> set[str]:
        possible = set(local_hypotheses)
        if edge_info is not None:
            for edge in edge_info.contrasts:
                possible.update((edge.caller, edge.callee))
        return possible

    def edge_fields(local_hypotheses: set[str]) -> dict[str, Any]:
        if edge_info is None:
            return {}
        possible = possible_roots(local_hypotheses)
        return {
            "root_set_complete": False,
            "confidence_kind": "uncalibrated_ranking_score_not_root_set_probability",
            "possible_root_hypotheses": sorted(possible),
            "edge_contrast_status": edge_info.status,
            "edge_evidence_clock_scope": (
                "unavailable" if (use_trace_src is None or not cfg.use_topology
                                  or edge_info.status != "OBSERVED_EDGE_CONTRASTS_NOT_CAUSAL_PATHS") else
                ("receipt_bound_retrospective_not_external_provenance" if cfg.require_closed_span_receipts else
                 "event_time_retrospective_not_as_of")
            ),
            "observed_call_link_count": edge_info.observed_link_count,
            "unidentified_or_insufficient_link_count": edge_info.insufficient_or_unidentified_count,
            "qualified_direct_edge_count": len(edge_info.contrasts),
            "qualified_direct_edge_contrasts": [e.as_evidence() for e in edge_info.contrasts[:128]],
            "direct_edge_output_truncated": len(edge_info.contrasts) > 128,
            "observed_feedback_components_direction_unresolved": edge_cycles,
            "limited_local_corroboration_entities": sorted(boosted_edges),
        }

    has_log_obs = bool(use_log_src)
    admitted_stats = (use_trace_src or {}).get("service_stats") or {}
    has_trace_obs = any(isinstance(admitted_stats.get(s),dict) and bool(admitted_stats[s]) for s in candidates)
    is_v2_log = bool(cfg.enable_v2_features and log_v2 and cfg.use_logs_and_traces)
    is_v2_trace = (bool(use_trace_src) if cfg.require_closed_span_receipts
                   else bool(cfg.enable_v2_features and trace_v2 and cfg.use_logs_and_traces and use_trace_src))

    # Pure metrics-only fast path (bit-for-bit identical ranking to incumbent whenever no log/trace observations exist!)
    if not has_log_obs and not has_trace_obs:
        ranked = sorted(
            candidates,
            key=lambda s: (
                -(metric_best[s][0] if s in metric_best else 0.0),
                (0 if cfg.require_edge_local_corroboration else
                 (metric_best[s][1] if s in metric_best else 10**9)),
                s,
            ),
        )
        top1_s = metric_best[ranked[0]][0] if ranked[0] in metric_best else 0.0
        top2_s = metric_best[ranked[1]][0] if len(ranked) > 1 and ranked[1] in metric_best else 0.0
        margin = (top1_s - top2_s) / max(top1_s, 1e-6) if top1_s > 0 else 0.0
        coverage_ratio = len(metric_best) / max(1, len(candidates))
        raw_conf = min(0.95, max(0.0, (1.0 - math.exp(-top1_s / 8.0)) * (0.45 + 0.55 * margin)))
        conf = (
            _sigmoid(cfg.cal_slope * raw_conf + cfg.cal_intercept)
            if (cfg.enable_calibrated_selection and cfg.cal_slope is not None and cfg.cal_intercept is not None)
            else raw_conf
        )
        abstain = top1_s < 3.5 or margin < cfg.abstain_margin_threshold
        local_hypotheses = {s for s in candidates if s in metric_best and metric_best[s][0] >= 3.5}
        unresolved = cfg.require_edge_local_corroboration and len(possible_roots(local_hypotheses)) > 1
        abstain = abstain or unresolved
        return {
            "ranking": ranked,
            "hypotheses": [
                {
                    "service": s,
                    "score": round(metric_best[s][0], 4) if s in metric_best else 0.0,
                    "metric_score": round(metric_best[s][0], 4) if s in metric_best else 0.0,
                    "log_score": 0.0,
                    "trace_score": 0.0,
                    "supporting_observations": [f"metric:{metric_best[s][2]}({metric_best[s][0]:.2f},{'sample_index' if cfg.require_edge_local_corroboration else 't'}={metric_best[s][1]})"] if s in metric_best and metric_best[s][0] >= 3.5 else [],
                    "contradicting_observations": [],
                    "modalities_available": ["metrics"] if s in metric_best else [],
                    "missing_evidence": ([] if s in metric_best else ["metrics"]) + ["logs", "traces", "topology"],
                    "dependency_consistency": "topology_unavailable",
                    "temporal_consistency": ("onset_clock_unqualified" if cfg.require_edge_local_corroboration else
                                             ("metric_onset_only" if s in metric_best and metric_best[s][0] >= 3.5
                                              and metric_best[s][1] < 1e8 else "onset_unavailable")),
                    "explanation_coverage": 1.0 if s == ranked[0] and top1_s >= 3.5 else 0.0,
                    "explanation_coverage_kind": "metric_leader_proxy_not_causal_coverage",
                    "confidence_limitations": ["metrics_only_no_logs_or_traces"],
                }
                for s in ranked[:5]
            ],
            "confidence": round(conf, 4),
            "raw_confidence": round(raw_conf, 4),
            "abstain": abstain,
            "abstain_reason": (
                "unresolved_multiple_local_or_edge_hypotheses" if unresolved else
                ("no_significant_anomaly" if top1_s < 3.5 else ("ambiguous_competing_hypotheses" if abstain else None))
            ),
            "evidence_quality": round(coverage_ratio, 4),
            "fusion_mode": "metrics_only_incumbent",
            **edge_fields(local_hypotheses),
        }

    # 2. Extract orthogonal per-modality evidence vectors
    if is_v2_log:
        log_err_s, log_behav_s, log_drop_s, log_onset, log_reasons, mostly_remote = _v2_log_scores(
            candidates, use_log_src or {}, enable_service_local_specificity=cfg.enable_service_local_specificity
        )
    else:
        log_err_s = {s: 0.0 for s in candidates}
        log_behav_s = {s: 0.0 for s in candidates}
        log_drop_s = {s: 0.0 for s in candidates}
        log_onset = {s: None for s in candidates}
        log_reasons = {s: [] for s in candidates}
        mostly_remote = {s: False for s in candidates}
        lmap = use_log_src or {}
        k_drop = sum(
            1 for s in candidates
            if s in lmap and bool(lmap[s].get("anomalous_traffic_drop")) and float(lmap[s].get("log_drop_ratio") or 0.0) >= 0.65
        )
        drop_spec = (0.0 if k_drop >= 4 else 1.0 / (1.0 + 1.5 * max(0, k_drop - 1))) if cfg.enable_service_local_specificity else 1.0
        k_log = sum(
            1 for s in candidates
            if s in lmap and (bool(lmap[s].get("anomalous_error_surge")) or float(lmap[s].get("err_surge_ratio") or 0.0) >= 2.5)
        )
        surge_spec = (1.0 / (1.0 + 0.5 * max(0, k_log - 2))) if cfg.enable_service_local_specificity else (0.0 if k_log >= max(4, int(0.25 * len(candidates))) else 1.0 / (1.0 + 0.75 * max(0, k_log - 2)))
        for s in candidates:
            if s not in lmap:
                continue
            ls = lmap[s]
            raw_l, raw_r = _log_anomaly_evidence(ls)
            dr = float(ls.get("log_drop_ratio") or 0.0)
            has_drop = bool(ls.get("anomalous_traffic_drop")) and dr >= 0.65
            d_pts = 8.5 * min(1.0, dr) * drop_spec if has_drop else 0.0
            s_pts = max(0.0, raw_l - (8.5 * min(1.0, dr) if has_drop else 0.0)) * surge_spec
            log_err_s[s] = s_pts
            log_drop_s[s] = d_pts
            if d_pts > 0.0 or s_pts > 0.0:
                log_reasons[s] = list(raw_r)

    if cfg.require_observed_trace_comparability:
        tr_errlat_s, tr_novop_s, tr_onset, tr_reasons = _observed_operation_trace_scores(
            candidates, use_trace_src or {}
        )
    elif is_v2_trace:
        tr_errlat_s, tr_novop_s, tr_onset, tr_reasons = _v2_trace_scores(
            candidates,
            use_trace_src or {},
            enable_request_level_causal=cfg.enable_request_level_causal,
            enable_service_local_specificity=cfg.enable_service_local_specificity,
        )
    else:
        tr_errlat_s = {s: 0.0 for s in candidates}
        tr_novop_s = {s: 0.0 for s in candidates}
        tr_onset = {s: None for s in candidates}
        tr_reasons = {s: [] for s in candidates}
        tstats = (use_trace_src or {}).get("service_stats") or {}
        k_tr = sum(1 for s in candidates if s in tstats and _trace_anomaly_evidence(tstats[s])[0] > 0.0)
        tr_spec = (1.0 / (1.0 + 0.5 * max(0, k_tr - 2))) if cfg.enable_service_local_specificity else (0.0 if k_tr >= max(4, int(0.25 * len(candidates))) else 1.0 / (1.0 + 0.75 * max(0, k_tr - 2)))
        for s in candidates:
            if s in tstats and tr_spec > 0.0:
                rt, rr = _trace_anomaly_evidence(tstats[s])
                tr_errlat_s[s] = rt * tr_spec
                if tr_errlat_s[s] > 0.0:
                    tr_reasons[s] = list(rr)

    # 3. Build weighted directed call graph & Tarjan SCC condensation DAG
    cand_set = set(candidates)
    fwd_adj: dict[str, set[str]] = defaultdict(set)
    rev_adj: dict[str, set[str]] = defaultdict(set)
    edge_meta: dict[tuple[str, str], dict[str, Any]] = {}
    if cfg.use_topology and use_trace_src and not cfg.require_observed_trace_comparability:
        for em in use_trace_src.get("edges_v2") or []:
            u, v = em.get("caller"), em.get("callee")
            if u in cand_set and v in cand_set and u != v:
                fwd_adj[u].add(v)
                rev_adj[v].add(u)
                edge_meta[(u, v)] = em
        for e in use_trace_src.get("edges") or []:
            if len(e) == 2 and e[0] in cand_set and e[1] in cand_set and e[0] != e[1]:
                fwd_adj[e[0]].add(e[1])
                rev_adj[e[1]].add(e[0])

    ingress_nodes = {s for s in candidates if fwd_adj[s] and not rev_adj[s]}

    # 4. Adaptive Evidence Fusion (Negative-Transfer Prevention + High-SNR Multimodal Lifting)
    m_raw_map = {s: (metric_best[s][0] if s in metric_best else 0.0) for s in candidates}
    sorted_m = sorted((v for v in m_raw_map.values() if v > 0.0), reverse=True)
    m_top1 = sorted_m[0] if sorted_m else 0.0
    m_top2 = sorted_m[1] if len(sorted_m) > 1 else 0.0
    m_snr = m_top1 / max(m_top2, 1e-6) if m_top1 > 0 else 0.0

    # Compute SNR of each rich observational channel (label-independent!)
    snr_log_err = _snr_ratio(log_err_s)
    snr_log_behav = _snr_ratio(log_behav_s)
    snr_tr_errlat = _snr_ratio(tr_errlat_s)
    snr_tr_novop = _snr_ratio(tr_novop_s)
    max_log_drop = max(log_drop_s.values(), default=0.0)

    # Strong, unambiguous infrastructure metric shift (CPU/mem/disk/socket/delay) vs ambiguous app fault:
    # Only allow rich logs/traces to override a strong metric leader if they exhibit genuinely high
    # localized SNR (e.g., unique df=1 error/behavioral/op novelty or localized crash drop).
    # Under coarse-binned enterprise telemetry (<=20 pre-bins) with v4 enabled, never short-circuit
    # traces/logs so caller-vs-callee latency & log-IDF attribution always participate!
    is_coarse_enterprise = cfg.enable_trend_detrended_shift and (
        min((len(pre) for pre, _ in series_by_column.values()), default=24) <= 20
    )
    strong_metric_leader = (not is_coarse_enterprise) and m_top1 >= 13.5 and m_snr >= 1.55
    strong_localized_rich = (
        max_log_drop >= 5.5
        or (max(log_err_s.values(), default=0.0) >= 6.5 and snr_log_err >= 1.40)
        or (max(log_behav_s.values(), default=0.0) >= 7.0 and snr_log_behav >= 1.50)
        or (max(tr_novop_s.values(), default=0.0) >= 5.5 and snr_tr_novop >= 1.50)
        or (max(tr_errlat_s.values(), default=0.0) >= 6.5 and snr_tr_errlat >= 1.45)
    )

    if cfg.enable_adaptive_fusion and strong_metric_leader and not strong_localized_rich:
        # Conservative incumbent fallback prevents negative transfer on clean infrastructure faults!
        ranked = sorted(
            candidates,
            key=lambda s: (-m_raw_map[s], (0 if cfg.require_edge_local_corroboration else
                                          (metric_best[s][1] if s in metric_best else 10**9)), s),
        )
        margin = (m_top1 - m_top2) / max(m_top1, 1e-6) if m_top1 > 0 else 0.0
        coverage_ratio = len(metric_best) / max(1, len(candidates))
        raw_conf = min(0.96, max(0.0, (1.0 - math.exp(-m_top1 / 8.0)) * (0.45 + 0.55 * margin)))
        conf = (
            _sigmoid(cfg.cal_slope * raw_conf + cfg.cal_intercept)
            if (cfg.enable_calibrated_selection and cfg.cal_slope is not None and cfg.cal_intercept is not None)
            else raw_conf
        )
        abstain = m_top1 < 3.5 or margin < cfg.abstain_margin_threshold
        local_hypotheses = {s for s in candidates if m_raw_map[s] >= 3.5}
        unresolved = cfg.require_edge_local_corroboration and len(possible_roots(local_hypotheses)) > 1
        abstain = abstain or unresolved
        local_modalities = {
            s: _hypothesis_modalities(s, metric_best, use_log_src, use_trace_src, is_v2_trace)
            for s in ranked[:5]
        }
        return {
            "ranking": ranked,
            "hypotheses": [
                {
                    "service": s,
                    "score": round(m_raw_map[s], 4),
                    "metric_score": round(m_raw_map[s], 4),
                    "log_score": round(log_err_s[s] + log_behav_s[s] + log_drop_s[s], 4),
                    "trace_score": round(tr_errlat_s[s] + tr_novop_s[s], 4),
                    "supporting_observations": [f"metric:{metric_best[s][2]}({m_raw_map[s]:.2f})"] if s in metric_best and m_raw_map[s] >= 3.5 else [],
                    "contradicting_observations": [],
                    "modalities_available": local_modalities[s][0],
                    "missing_evidence": local_modalities[s][1],
                    "dependency_consistency": "metric_dominant_incumbent_preserved",
                    "temporal_consistency": ("onset_clock_unqualified" if cfg.require_edge_local_corroboration else
                                             ("metric_onset_only" if s in metric_best and m_raw_map[s] >= 3.5
                                              and metric_best[s][1] < 1e8 else "onset_unavailable")),
                    "explanation_coverage": 1.0 if s == ranked[0] else 0.0,
                    "explanation_coverage_kind": "metric_leader_proxy_not_causal_coverage",
                    "confidence_limitations": ["metric_dominant_ranking_not_multimodal_propagation"],
                }
                for s in ranked[:5]
            ],
            "confidence": round(conf, 4),
            "raw_confidence": round(raw_conf, 4),
            "abstain": abstain,
            "abstain_reason": ("unresolved_multiple_local_or_edge_hypotheses" if unresolved else
                               (None if not abstain else "ambiguous_competing_hypotheses")),
            "evidence_quality": round(min(1.0, 0.65 * coverage_ratio + 0.35), 4),
            "fusion_mode": "adaptive_metric_dominant_preserved",
            **edge_fields(local_hypotheses),
        }

    # Balanced modality weights: keep F's proven commensurate scale while gently boosting
    # high-SNR modalities when metrics are ambiguous (never over-amplifying low-SNR noise).
    metric_ambiguity = 1.0 if m_snr < 1.35 else (0.50 if m_snr < 1.75 else 0.15)
    w_log_err = (0.85 + 0.25 * metric_ambiguity) * min(1.15, 0.80 + 0.20 * snr_log_err) if cfg.enable_adaptive_fusion else 1.0
    w_log_behav = (0.65 + 0.30 * metric_ambiguity) * min(1.15, 0.70 + 0.25 * snr_log_behav) if cfg.enable_adaptive_fusion else 0.85
    w_tr_errlat = (0.85 + 0.20 * metric_ambiguity) * min(1.15, 0.80 + 0.20 * snr_tr_errlat) if cfg.enable_adaptive_fusion else 1.0
    w_tr_novop = (0.65 + 0.30 * metric_ambiguity) * min(1.15, 0.70 + 0.25 * snr_tr_novop) if cfg.enable_adaptive_fusion else 0.85

    metric_peak = max(m_top1, 1.0)
    earliest_metric_onset = min((v[1] for v in metric_best.values() if v[0] >= 3.5), default=0)

    direct_scores: dict[str, float] = {}
    metric_comp_map: dict[str, float] = {}
    log_comp_map: dict[str, float] = {}
    trace_comp_map: dict[str, float] = {}
    modalities_hit: dict[str, int] = {}
    svc_earliest_onset: dict[str, float] = {}
    scored_changes: set[str] = set()

    for svc in candidates:
        m_raw, m_onset, m_chan = metric_best.get(svc, (0.0, 10**9, "none"))
        m_comp = 4.8 * math.log1p(max(0.0, m_raw)) if m_raw > 0 else 0.0
        if anomalous_cols_per_svc.get(svc, 0) >= 2:
            m_comp += min(2.0, 0.70 * (anomalous_cols_per_svc[svc] - 1))
        rel_metric_bonus = (4.2 if m_snr >= 1.5 else 2.2) * (m_raw / metric_peak) if m_raw >= 3.5 else 0.0

        l_err = log_err_s[svc] * w_log_err
        l_beh = log_behav_s[svc] * w_log_behav
        l_drp = log_drop_s[svc]
        l_tot = l_err + l_beh + l_drp

        t_el = tr_errlat_s[svc] * w_tr_errlat
        t_no = tr_novop_s[svc] * w_tr_novop
        t_tot = t_el + t_no

        # Discount isolated late background disk-I/O spikes with zero log/trace corroboration
        if (
            not cfg.require_edge_local_corroboration
            and m_chan in {"diskio", "disk"}
            and l_tot == 0.0
            and t_tot == 0.0
            and anomalous_cols_per_svc.get(svc, 0) <= 1
            and m_onset > earliest_metric_onset + 90
        ):
            m_comp *= 0.55

        # Dampen pure downstream-error mirroring on ingress/edge nodes without local collapse/novelty
        if (
            (svc in ingress_nodes and l_drp == 0.0 and l_beh == 0.0 and t_no == 0.0)
            and (m_chan in {"error", "none"} or mostly_remote[svc])
        ):
            l_tot *= 0.45
            t_tot *= 0.55

        chg_pts = 2.0 if (change_services and svc in change_services and (m_raw >= 3.5 or l_tot > 0.0 or t_tot > 0.0)) else 0.0
        if chg_pts > 0.0:
            scored_changes.add(svc)
        m_final = m_comp + rel_metric_bonus
        metric_comp_map[svc] = m_final
        log_comp_map[svc] = l_tot
        trace_comp_map[svc] = t_tot
        direct_scores[svc] = m_final + l_tot + t_tot + chg_pts

        # Count orthogonal modalities corroborating this service
        hits = int(m_raw >= 3.5) + int(l_tot >= 2.5) + int(t_tot >= 2.5)
        modalities_hit[svc] = hits
        c_onsets = [x for x in (float(m_onset) if m_raw >= 3.5 else None, log_onset[svc], tr_onset[svc]) if x is not None]
        svc_earliest_onset[svc] = (1e9 if cfg.require_edge_local_corroboration
                                    else (min(c_onsets) if c_onsets else 1e9))

    # 5. Multi-Hop Causal Reasoning on Tarjan SCC Condensation DAG (Section 11)
    final_scores = dict(direct_scores)
    dep_notes: dict[str, str] = {s: "no_verified_topology_edges" for s in candidates}
    contra_notes: dict[str, list[str]] = {s: [] for s in candidates}

    if cfg.enable_multihop_graph and cfg.use_topology and (fwd_adj or rev_adj):
        node_to_scc, sccs, dag_fwd, dag_rev = _condense_dag(candidates, fwd_adj)
        peak_direct = max(direct_scores.values(), default=1.0) or 1.0
        scc_score = {
            sid: max((direct_scores[n] for n in comp), default=0.0)
            for sid, comp in enumerate(sccs)
        }
        scc_onset = {
            sid: min((svc_earliest_onset[n] for n in comp), default=1e9)
            for sid, comp in enumerate(sccs)
        }

        # OMEGA X v3: identify callers exhibiting multi-callee outbound network delay
        # (caller slow to >=2 distinct callees whose own trace self-time did NOT jump).
        # Fan-out slowness from a single caller is causal evidence of a CALLER network fault,
        # NOT evidence blaming each healthy callee!
        caller_fanout_network_faults: set[str] = set()
        if cfg.enable_edge_latency_attribution and edge_meta:
            t_stats_map = (use_trace_src or {}).get("service_stats") or {}
            for caller_cand in candidates:
                out_edges = [edge_meta[(caller_cand, cal)] for cal in fwd_adj.get(caller_cand, ()) if (caller_cand, cal) in edge_meta]
                if len(out_edges) < 2:
                    continue
                slow_healthy_callees = 0
                for em in out_edges:
                    cal = str(em.get("callee"))
                    cst = t_stats_map.get(cal) or {}
                    if cfg.require_observed_fanout_evidence:
                        # Legacy summaries may omit these exact observations.
                        # Only measured compatible callee evidence can qualify.
                        compatible = _observed_fanout_edge_supported(em) and _observed_fanout_callee_compatible(cst)
                    else:
                        # Historical comparator: a missing self-time baseline or
                        # implicit zero error count can qualify. Do not describe
                        # this legacy branch as proven healthy-callee evidence.
                        if float(em.get("lat_ratio") or 1.0) < 2.0:
                            continue
                        pre_st = float(cst.get("pre_self_p90_us") or 0.0)
                        post_st = float(cst.get("post_self_p90_us") or 0.0)
                        compatible = (pre_st <= 0.0 or post_st < 1.8 * pre_st) and int(cst.get("local_leaf_post_errors") or 0) < 3
                    if compatible:
                        slow_healthy_callees += 1
                if slow_healthy_callees >= 2:
                    caller_fanout_network_faults.add(caller_cand)

        for svc in candidates:
            sid = node_to_scc[svc]
            base = direct_scores[svc]
            ancestors = _bounded_distances(sid, dag_rev, cfg.max_hop_depth) if base > 0.5 else {}
            descendants = (_bounded_distances(sid, dag_fwd, cfg.max_hop_depth)
                           if base > 0.5 and svc not in caller_fanout_network_faults else {})

            # A. Common-callee triangulation: callers emitting remote client errors or edge failures
            # corroborate their shared downstream callee even when the callee's own metric shift is small.
            # Exclude callers whose slowness is fan-out caller network delay (not callee-specific).
            direct_callers = rev_adj.get(svc, set())
            failing_callers_remote = [
                c for c in direct_callers
                if c not in caller_fanout_network_faults
                and (
                    mostly_remote[c]
                    or (edge_meta.get((c, svc), {}).get("post_err_calls", 0) >= 3)
                    or (edge_meta.get((c, svc), {}).get("lat_ratio", 1.0) >= 2.0)
                )
            ]
            triangulation_boost = 0.0
            if failing_callers_remote and (base >= 0.5 or len(failing_callers_remote) >= 2):
                frac = len(failing_callers_remote) / max(1, len(direct_callers))
                triangulation_boost = min(0.28, 0.12 * len(failing_callers_remote) * (0.5 + 0.5 * frac)) * peak_direct

            # B. Bounded multi-hop upstream caller corroboration (decays 0.55^(hop-1))
            sup = 0.0
            if ancestors:
                corrobs = []
                for anc_id, hop in ancestors.items():
                    if scc_score[anc_id] >= 0.30 * peak_direct:
                        time_factor = 1.0 if svc_earliest_onset[svc] <= scc_onset[anc_id] + 15.0 else 0.70
                        corrobs.append((scc_score[anc_id] / peak_direct) * (0.55 ** (hop - 1)) * time_factor)
                if corrobs:
                    sup = min(1.0, max(corrobs) + 0.08 * min(4, len(corrobs) - 1))

            # C. Bounded multi-hop downstream causal explanation discount
            # Do NOT discount a caller identified as having multi-callee outbound network delay!
            pen = 0.0
            explaining_desc: list[str] = []
            if descendants:
                expl = []
                for desc_id, hop in descendants.items():
                    if scc_score[desc_id] >= 0.40 * peak_direct:
                        time_factor = 1.0 if scc_onset[desc_id] <= svc_earliest_onset[svc] + 15.0 else 0.55
                        expl.append((scc_score[desc_id] / peak_direct) * (0.60 ** (hop - 1)) * time_factor)
                        explaining_desc.extend(sccs[desc_id][:1])
                if expl:
                    pen = max(expl)

            adj = (0.16 * sup - 0.24 * pen) * peak_direct + triangulation_boost
            # D. OMEGA X v3 asymmetric edge-latency attribution (caller outbound fan-out delay)
            if svc in caller_fanout_network_faults:
                out_cnt = sum(
                    1 for cal in fwd_adj.get(svc, ())
                    if (
                        (_observed_fanout_edge_supported(edge_meta.get((svc, cal), {}))
                         and _observed_fanout_callee_compatible(t_stats_map.get(cal) or {}))
                        if cfg.require_observed_fanout_evidence
                        else float(edge_meta.get((svc, cal), {}).get("lat_ratio") or 1.0) >= 2.0
                    )
                )
                adj += min(0.55, 0.22 * out_cnt) * peak_direct
            final_scores[svc] = max(0.0, base + adj)

            if failing_callers_remote or sup > 0.1:
                dep_notes[svc] = f"corroborated_by_callers(direct_remote={len(failing_callers_remote)},sup={sup:.2f})"
            elif pen > 0.15:
                dep_notes[svc] = f"partially_explained_by_downstream({','.join(explaining_desc[:2])})"
                contra_notes[svc].append(f"downstream_callee_anomalous({','.join(explaining_desc[:2])})")
            elif not direct_callers and not fwd_adj.get(svc):
                dep_notes[svc] = "call_graph_blind_spot_isolated_node"
            else:
                dep_notes[svc] = "topology_consistent_no_propagation_conflict"

    if cfg.require_edge_local_corroboration:
        # An observed edge symptom never creates root evidence or subtracts a
        # competing caller root. At most a small once-per-entity corroboration
        # of a distinct already-positive local modality, not a caller vote count.
        peak_direct = max(direct_scores.values(), default=0.)
        for svc in sorted(edge_support):
            local_log = (use_log_src or {}).get(svc, {}).get("local_internal_err_delta")
            local_measurement = (m_raw_map[svc] >= 3.5 or
                                 (type(local_log) is int and local_log >= 2 and log_comp_map[svc] >= 2.5
                                  and not mostly_remote[svc]))
            if local_measurement and direct_scores[svc] > 0:
                final_scores[svc] += min(.08 * peak_direct, .08 * direct_scores[svc])
                boosted_edges.add(svc)

    # 6. Graph-Independent Intelligence — TORAI-Inspired Blind-Spot Clustering (Section 12)
    # Activate ONLY when topology is absent OR for isolated blind-spot services so graph-independent
    # heuristics complement missing edges without overriding verified directed call-graph attribution.
    if cfg.enable_graph_independent:
        has_verified_graph = bool(cfg.use_topology and (fwd_adj or rev_adj))
        peak_now = max(final_scores.values(), default=1.0) or 1.0
        top_cluster = [s for s in candidates if final_scores[s] >= 0.65 * peak_now and final_scores[s] > 2.0]
        if len(top_cluster) >= 2:
            min_cluster_onset = min(svc_earliest_onset[s] for s in top_cluster)
            for s in top_cluster:
                is_blind_spot = (not has_verified_graph) or (not fwd_adj.get(s) and not rev_adj.get(s))
                if not is_blind_spot:
                    continue
                if modalities_hit[s] >= 2:
                    final_scores[s] += 0.06 * (modalities_hit[s] - 1) * peak_now
                if svc_earliest_onset[s] < 1e8 and min_cluster_onset < 1e8:
                    lag = max(0.0, svc_earliest_onset[s] - min_cluster_onset)
                    final_scores[s] += 0.04 * math.exp(-lag / 25.0) * peak_now
                if mostly_remote[s] and modalities_hit[s] <= 1:
                    final_scores[s] *= 0.85
                    contra_notes[s].append("remote_client_error_only_likely_upstream_symptom")

    # 7. Final deterministic ranking, competing-hypothesis construction & calibrated confidence
    ranked = sorted(
        candidates,
        key=lambda s: (
            -final_scores[s],
            -modalities_hit[s],
            svc_earliest_onset[s],
            -m_raw_map[s],
            s,
        ),
    )

    s1 = final_scores[ranked[0]]
    s2 = final_scores[ranked[1]] if len(ranked) > 1 else 0.0
    margin = (s1 - s2) / max(s1, 1e-6) if s1 > 0 else 0.0
    modalities_present = int(bool(metric_best)) + int(bool(use_log_src)) + int(has_trace_obs)
    coverage_ratio = len(metric_best) / max(1, len(candidates))
    raw_status_cov = (use_trace_src or {}).get("status_code_coverage", 1.0) if is_v2_trace else 1.0
    status_cov = float(raw_status_cov) if has_trace_obs and finite_number(raw_status_cov) and 0 <= raw_status_cov <= 1 else 0.0
    evidence_quality = round(min(1.0, 0.55 * coverage_ratio + 0.30 * (modalities_present / 3.0) + 0.15 * status_cov), 4)

    # Raw confidence from strength, margin over runner-up, cross-modal agreement, and evidence quality
    strength = 1.0 - math.exp(-s1 / 12.0)
    modal_factor = 0.82 + 0.09 * min(2, max(0, modalities_hit[ranked[0]] - 1))
    raw_conf = min(0.98, max(0.0, strength * (0.30 + 0.70 * margin) * modal_factor * (0.6 + 0.4 * evidence_quality)))
    if cfg.enable_uncertainty_aware_calibration:
        # Discount confidence under coarse temporal resolution (<=20 pre-bins) or weak margin
        min_pre_len = min((len(pre) for pre, _ in series_by_column.values()), default=24)
        res_factor = 0.82 if min_pre_len <= 20 else 1.0
        raw_conf = min(0.95, raw_conf * res_factor * (0.70 + 0.30 * min(1.0, margin / 0.25)))
    conf = (
        _sigmoid(cfg.cal_slope * raw_conf + cfg.cal_intercept)
        if (cfg.enable_calibrated_selection and cfg.cal_slope is not None and cfg.cal_intercept is not None)
        else raw_conf
    )

    abstain = s1 < 5.5 or margin < cfg.abstain_margin_threshold
    local_hypotheses = {svc for svc in candidates if direct_scores[svc] >= 3.5}
    unresolved = cfg.require_edge_local_corroboration and len(possible_roots(local_hypotheses)) > 1
    abstain = abstain or unresolved
    abstain_reason = (
        "unresolved_multiple_local_or_edge_hypotheses" if unresolved else
        ("insufficient_anomaly_evidence" if s1 < 5.5 else ("ambiguous_competing_hypotheses" if abstain else None))
    )

    # Build structured competing hypotheses (Section 14)
    total_anomalous = max(1, sum(1 for s in candidates if final_scores[s] >= 3.5))
    # defaultdict lookups above may create empty adjacency entries. A truthy
    # mapping alone does not establish a recorded dependency. Keep the legacy
    # number for reproducibility, label the actual evidence (or lack of it).
    has_observed_topology = any(fwd_adj.values())
    hypotheses: list[dict[str, Any]] = []
    for svc in ranked[:5]:
        supp: list[str] = []
        if m_raw_map[svc] >= 3.5:
            offset_kind = "sample_index" if cfg.require_edge_local_corroboration else "t"
            supp.append(f"metric:{metric_best[svc][2]}({m_raw_map[svc]:.1f},{offset_kind}={metric_best[svc][1]})")
        supp.extend(log_reasons[svc])
        supp.extend(tr_reasons[svc])
        if svc in scored_changes:
            supp.append("recent_change_event")

        mods_avail, missing_ev = _hypothesis_modalities(svc, metric_best, use_log_src, use_trace_src, is_v2_trace)

        # Retain legacy numeric proxies for compatibility. These are not
        # adjudicated causal propagation coverage (nor a transitive path proof).
        if fwd_adj or rev_adj:
            # The legacy calculation only counts direct recorded callers.
            expl_cnt = 1 + sum(
                1 for other in candidates
                if other != svc and final_scores[other] >= 3.5 and (other in rev_adj.get(svc, ()))
            )
            expl_cov = round(min(1.0, expl_cnt / total_anomalous), 4)
            expl_kind = ("direct_topology_proxy_not_causal_coverage" if has_observed_topology
                         else "empty_topology_legacy_proxy_not_causal_coverage")
        else:
            expl_cov = round(min(1.0, final_scores[svc] / max(1e-6, sum(final_scores[x] for x in ranked[:5]))), 4)
            expl_kind = "ranking_score_share_proxy_not_causal_coverage"

        lims: list[str] = []
        if change_services and svc in change_services and svc not in scored_changes:
            lims.append("unscored_change_context")
        if missing_ev:
            lims.append(f"missing_evidence:{','.join(missing_ev)}")
        if not has_observed_topology:
            lims.append("no_observed_topology")
        elif dep_notes[svc] == "call_graph_blind_spot_isolated_node":
            lims.append("uninstrumented_call_graph_blind_spot")
        if cfg.require_observed_trace_comparability and use_trace_src:
            lims.append("matched_observed_operation_symptoms_not_proof_of_causality")
            if cfg.require_closed_span_receipts:
                lims.append("closed_trace_receipt_contract_not_external_provenance")
            if cfg.use_topology:
                lims.append("trace_graph_not_qualified_for_attribution")
        if cfg.require_edge_local_corroboration:
            lims.append("direct_child_error_change_not_identified_origin")
            lims.append("mixed_sample_offsets_not_clock_comparable")
        if abstain:
            lims.append(f"abstain:{abstain_reason}")

        hypotheses.append({
            "service": svc,
            "score": round(final_scores[svc], 4),
            "metric_score": round(metric_comp_map[svc], 4),
            "log_score": round(log_comp_map[svc], 4),
            "trace_score": round(trace_comp_map[svc], 4),
            "modalities_corroborating": modalities_hit[svc],
            "earliest_onset_s": None if svc_earliest_onset[svc] >= 1e8 else round(svc_earliest_onset[svc], 2),
            "supporting_observations": supp,
            "contradicting_observations": contra_notes[svc],
            "modalities_available": mods_avail,
            "missing_evidence": missing_ev,
            "dependency_consistency": (
                ("direct_child_error_and_distinct_local_signal" if svc in boosted_edges else
                 ("direct_child_error_contrast_origin_unresolved" if svc in edge_support else
                  ("observed_feedback_direction_unresolved" if svc in cyclic_ids else
                   "no_qualified_direct_edge_contrast")))
                if cfg.require_edge_local_corroboration else
                (dep_notes[svc] if has_observed_topology else "no_verified_topology_edges")
            ),
            "temporal_consistency": (
                "onset_unavailable" if svc_earliest_onset[svc] >= 1e8
                else ("earliest_in_cluster" if svc_earliest_onset[svc] <= min(svc_earliest_onset[x] for x in ranked[:3]) + 5.0 else "later_onset")
            ),
            "explanation_coverage": expl_cov,
            "explanation_coverage_kind": expl_kind,
            "alternative_causes": [x for x in ranked[:3] if x != svc],
            "confidence_limitations": lims,
        })

    return {
        "ranking": ranked,
        "hypotheses": hypotheses,
        "confidence": round(conf, 4),
        "raw_confidence": round(raw_conf, 4),
        "abstain": abstain,
        "abstain_reason": abstain_reason,
        "evidence_quality": evidence_quality,
        "fusion_mode": "causal_multimodal_v2" if (is_v2_log or is_v2_trace) else "causal_multimodal_v1",
        **edge_fields(local_hypotheses),
    }
