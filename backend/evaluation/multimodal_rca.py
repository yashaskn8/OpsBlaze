"""Generalizable multi-modal causal RCA ranker with calibrated uncertainty and abstention.

Combines three orthogonal observational channels without dataset-specific rules:
1. Sustained metric-shift evidence (reusing OpsBlaze's sustained_shift_indicator_score).
2. Independent application-log evidence (novel error surges and severe own-traffic collapse).
3. Independent distributed-trace evidence (span error-rate jumps, p90 latency jumps, span drops).
4. Conservative topology-aware causal attribution (corroborating faulty callees when callers
   fail, and discounting upstream callers whose anomalies are explained by a faulty callee).

Outputs ranked hypotheses, calibrated top-1 confidence, evidence-quality score, and an
explicit abstention signal when competing explanations are indistinguishable or telemetry
is severely degraded.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from backend.evaluation.observation_bounds import observed_rate_bounds
from backend.evaluation.telemetry_benchmark import (
    MetricScoreOverflow,
    sustained_shift_indicator_score,
)


def _indicator_service(col: str, candidates: list[str], _sorted_cands: list[str] | None = None) -> str:
    # A column may itself identify a candidate containing underscores.
    # Never let a shorter candidate's apparent KPI suffix steal that identity.
    if col in candidates:
        return col
    # Fast exact-prefix lookup before falling back to longest-match scan.
    if "_" in col:
        prefix = col.rsplit("_", 1)[0]
        if prefix in candidates:
            return prefix
    ordered = _sorted_cands if _sorted_cands is not None else sorted(candidates, key=len, reverse=True)
    for svc in ordered:
        if col == svc or col.startswith(svc + "_"):
            return svc
    return col.rsplit("_", 1)[0] if "_" in col else col


def _indicator_channel(col: str, service: str) -> str:
    if col.startswith(service + "_"):
        return col[len(service) + 1 :].lower()
    return col.rsplit("_", 1)[-1].lower() if "_" in col else "metric"


def _log_anomaly_evidence(ls: dict[str, Any]) -> tuple[float, list[str]]:
    """Compute bounded additive evidence from per-service log summary."""
    score = 0.0
    reasons: list[str] = []
    err_ratio = float(ls.get("err_surge_ratio") or 0.0)
    novel = int(ls.get("novel_post_error_samples") or 0)
    drop_ratio = float(ls.get("log_drop_ratio") or 0.0)
    err_surge = bool(ls.get("anomalous_error_surge"))
    traffic_drop = bool(ls.get("anomalous_traffic_drop"))

    if err_surge or err_ratio >= 2.5:
        # Log-scaled surge prevents huge ratio outliers from swamping all other modalities,
        # while novel post-onset error templates distinguish origin failures from repeat noise.
        surge_pts = min(10.0, 1.8 * math.log1p(max(0.0, err_ratio)))
        if novel > 0:
            surge_pts += min(3.5, 0.8 * math.log1p(novel))
        score += surge_pts
        reasons.append(f"log_error_surge({err_ratio:.1f}x,novel={novel})")

    if traffic_drop and drop_ratio >= 0.65:
        # Sudden severe drop in a service's own request/activity logs indicates crash or stall.
        drop_pts = 8.5 * min(1.0, drop_ratio)
        score += drop_pts
        reasons.append(f"log_traffic_collapse({drop_ratio:.2f})")

    return score, reasons


def _trace_anomaly_evidence(
    st: dict[str, Any], *, require_observed_comparability: bool = False,
) -> tuple[float, list[str]]:
    """Compute bounded additive evidence from per-service trace span statistics.

    The opt-in observed-comparability branch bounds unknown outcomes, requires
    paired latency observations, and withholds uncertified volume collapse.
    It does not identify a causal intervention or calibrate root confidence.
    """
    score = 0.0
    reasons: list[str] = []
    if require_observed_comparability:
        # Malformed aggregate counts are unavailable, not cast into trials.
        pre_s, post_s, pre_err, post_err = (
            st[k] if type(st.get(k)) is int and 0 <= st[k] <= 10**12 else 0
            for k in ("pre_spans", "post_spans", "pre_errors", "post_errors")
        )
    else:
        pre_s = max(0, int(st.get("pre_spans") or 0))
        post_s = max(0, int(st.get("post_spans") or 0))
        pre_err = max(0, int(st.get("pre_errors") or 0))
        post_err = max(0, int(st.get("post_errors") or 0))
    pre_er = pre_err / max(1, pre_s)
    post_er = post_err / max(1, post_s)
    status_comparable = True
    if require_observed_comparability:
        pre_bounds = observed_rate_bounds(st.get("pre_errors"), st.get("pre_known_statuses"), st.get("pre_spans"))
        post_bounds = observed_rate_bounds(st.get("post_errors"), st.get("post_known_statuses"), st.get("post_spans"))
        status_comparable = pre_bounds is not None and post_bounds is not None
        if status_comparable:
            pre_er, post_er = pre_bounds[1], post_bounds[0]
    if require_observed_comparability:
        pre_p90, post_p90 = (
            st[k] if type(st.get(k)) in (int, float) and 0 <= st[k] <= 1e100 else 0.0
            for k in ("pre_p90_us", "post_p90_us")
        )
    else:
        pre_p90 = float(st.get("pre_p90_us") or 0.0)
        post_p90 = float(st.get("post_p90_us") or 0.0)

    if status_comparable and post_err >= 3 and post_er >= max(0.05, 2.0 * pre_er):
        err_pts = min(8.0, 2.2 * math.log1p(post_err / max(1, pre_err)))
        score += err_pts
        reasons.append(f"trace_error_surge({pre_er:.2f}->{post_er:.2f})")

    if (not require_observed_comparability or min(pre_s, post_s) >= 5) and pre_p90 > 0.0 and post_p90 >= max(pre_p90 * 2.0, pre_p90 + 5000.0):
        lat_pts = min(7.0, 2.5 * math.log1p(post_p90 / pre_p90))
        score += lat_pts
        reasons.append(f"trace_p90_jump({post_p90 / pre_p90:.1f}x)")

    # An observed archive's silence cannot certify equal service/phase
    # collection coverage. The historical volume heuristic stays replayable;
    # the explicit observed-comparability mode never scores absent traffic.
    if not require_observed_comparability and pre_s >= 20 and post_s <= max(1, int(0.10 * pre_s)):
        score += 5.5
        reasons.append(f"trace_span_drop({pre_s}->{post_s})")

    return score, reasons


def rank_multimodal_case(
    *,
    candidates: list[str],
    series_by_column: dict[str, tuple[list[float], list[float]]],
    log_summary: dict[str, dict[str, Any]] | None = None,
    trace_summary: dict[str, Any] | None = None,
    change_services: set[str] | None = None,
    use_logs_and_traces: bool = True,
    use_topology: bool = True,
    abstain_margin_threshold: float = 0.06,
    precomputed_metrics: tuple[dict[str, tuple[float, int, str]], dict[str, int]] | None = None,
    require_observed_trace_comparability: bool = False,
) -> dict[str, Any]:
    """Rank candidate root-cause services with calibrated confidence and abstention.

    Returns a dictionary containing:
    - ``ranking``: ordered list of candidate service names (best first)
    - ``hypotheses``: top-5 structured hypotheses with per-modality evidence breakdown
    - ``confidence``: calibrated top-1 confidence in [0.0, 1.0]
    - ``abstain``: True when evidence is absent or top-2 hypotheses are indistinguishable
    - ``abstain_reason``: human-readable explanation if ``abstain`` is True
    - ``evidence_quality``: completeness/corroboration score in [0.0, 1.0]
    """
    if not candidates:
        return {
            "ranking": [],
            "hypotheses": [],
            "confidence": 0.0,
            "abstain": True,
            "abstain_reason": "no_candidate_services",
            "evidence_quality": 0.0,
        }

    # 1. Per-service metric shift scoring across all observed columns
    if precomputed_metrics is not None:
        # A caller's shared precomputation may contain neighboring services
        # outside this case. Such evidence cannot influence its dominance,
        # relative peak, onset, confidence or completeness denominators.
        observed_metrics, observed_counts = precomputed_metrics
        metric_best = {s: observed_metrics[s] for s in candidates if s in observed_metrics}
        anomalous_cols_per_svc = {s: observed_counts[s] for s in candidates if s in observed_counts}
    else:
        metric_best = {}
        anomalous_cols_per_svc = defaultdict(int)
        cand_set_fast = set(candidates)
        for col, (pre, post) in series_by_column.items():
            if len(pre) < 5 or len(post) < 5:
                continue
            svc = _indicator_service(col, candidates)
            if svc not in cand_set_fast:
                continue
            try:
                sc, onset = sustained_shift_indicator_score(
                    pre,
                    post,
                    persistence=min(5, len(post)),
                    threshold=3.5,
                    relative_floor=0.05,
                    floor=1e-6,
                    early_weight=0.45,
                    early_horizon=60,
                )
            except MetricScoreOverflow:
                # A finite but unrepresentable channel is missing evidence,
                # not a reason to discard independent observed channels.
                continue
            if sc >= 3.5:
                anomalous_cols_per_svc[svc] += 1
            prev = metric_best.get(svc)
            if prev is None or sc > prev[0] or (sc == prev[0] and onset < prev[1]):
                metric_best[svc] = (sc, onset, _indicator_channel(col, svc))

    log_map = (log_summary or {}) if use_logs_and_traces else {}
    tr_sum = (trace_summary or {}) if use_logs_and_traces else {}
    tr_stats = tr_sum.get("service_stats") or {}
    tr_edges = ((trace_summary or {}).get("edges") or []) if use_topology else []
    has_rich_modalities = bool(log_map) or bool(tr_stats)

    # 2. Pure metrics-only path (preserves exact proven baseline when no logs/traces exist)
    if not has_rich_modalities and not (use_topology and tr_edges):
        ranked = sorted(
            candidates,
            key=lambda s: (
                -(metric_best[s][0] if s in metric_best else 0.0),
                metric_best[s][1] if s in metric_best else 10**9,
                s,
            ),
        )
        top1_s = metric_best[ranked[0]][0] if ranked[0] in metric_best else 0.0
        top2_s = metric_best[ranked[1]][0] if len(ranked) > 1 and ranked[1] in metric_best else 0.0
        margin = (top1_s - top2_s) / max(top1_s, 1e-6) if top1_s > 0 else 0.0
        coverage_ratio = len(metric_best) / max(1, len(candidates))
        conf = round(min(0.95, max(0.0, (1.0 - math.exp(-top1_s / 8.0)) * (0.45 + 0.55 * margin))), 4)
        abstain = top1_s < 3.5 or margin < abstain_margin_threshold
        return {
            "ranking": ranked,
            "hypotheses": [
                {
                    "service": s,
                    "score": round(metric_best[s][0], 4) if s in metric_best else 0.0,
                    "metric_score": round(metric_best[s][0], 4) if s in metric_best else 0.0,
                    "log_score": 0.0,
                    "trace_score": 0.0,
                    "onset": metric_best[s][1] if s in metric_best else None,
                    "evidence": [f"metric:{metric_best[s][2]}"] if s in metric_best else [],
                }
                for s in ranked[:5]
            ],
            "confidence": conf,
            "abstain": abstain,
            "abstain_reason": (
                "no_significant_anomaly" if top1_s < 3.5 else ("ambiguous_competing_hypotheses" if abstain else None)
            ),
            "evidence_quality": round(coverage_ratio, 4),
        }

    # 3. Build topology adjacency (verified directed edges caller -> callee)
    callers: dict[str, set[str]] = defaultdict(set)
    callees: dict[str, set[str]] = defaultdict(set)
    cand_set = set(candidates)
    for edge in tr_edges:
        if len(edge) == 2 and edge[0] in cand_set and edge[1] in cand_set and edge[0] != edge[1]:
            callers[edge[1]].add(edge[0])
            callees[edge[0]].add(edge[1])

    # Identify ingress/gateway nodes (have outgoing calls, zero incoming callers) when topology exists.
    # Ingress nodes frequently reflect downstream errors in their own error counters/logs without
    # being the root cause, unless they exhibit an internal resource/latency collapse.
    ingress_nodes = {s for s in candidates if callees[s] and not callers[s]}

    # 4. Compute cross-mesh storm specificity (IDF) before fusing logs/traces:
    # When a large fraction of services emit simultaneous log or trace error storms,
    # those errors reflect downstream cascade propagation rather than localized root causes.
    n_cands = max(1, len(candidates))
    log_raw_by_svc = {svc: _log_anomaly_evidence(log_map[svc]) for svc in candidates if svc in log_map}
    trace_raw_by_svc = {svc: _trace_anomaly_evidence(tr_stats[svc], require_observed_comparability=require_observed_trace_comparability) for svc in candidates if svc in tr_stats}

    k_log_surge = sum(
        1 for svc in candidates
        if svc in log_map and (bool(log_map[svc].get("anomalous_error_surge")) or float(log_map[svc].get("err_surge_ratio") or 0.0) >= 2.5)
    )
    k_trace_err = sum(
        1 for svc in candidates
        if svc in tr_stats and trace_raw_by_svc[svc][0] > 0.0
    )
    # Suppress mesh-wide cascade storms (>=25% of mesh & >=4 services); smoothly decay above 2 services
    if k_log_surge >= max(4, int(0.25 * n_cands)):
        log_surge_specificity = 0.0
    else:
        log_surge_specificity = 1.0 / (1.0 + 0.75 * max(0, k_log_surge - 2))

    if k_trace_err >= max(4, int(0.25 * n_cands)):
        trace_specificity = 0.0
    else:
        trace_specificity = 1.0 / (1.0 + 0.75 * max(0, k_trace_err - 2))

    # If neither logs nor traces carry localized high-specificity evidence AND no traffic collapse exists,
    # OR if one service already exhibits an unambiguous high-SNR metric shift (>=15 and >=1.8x runner-up)
    # with no competing traffic collapse, preserve the strong metric-shift ranking to prevent negative transfer.
    has_localized_collapse = any(
        bool((log_map.get(s) or {}).get("anomalous_traffic_drop"))
        and float((log_map.get(s) or {}).get("log_drop_ratio") or 0.0) >= 0.70
        for s in candidates
    )
    sorted_m_vals = sorted((v[0] for v in metric_best.values() if v[0] > 0.0), reverse=True)
    m_top1 = sorted_m_vals[0] if sorted_m_vals else 0.0
    m_top2 = sorted_m_vals[1] if len(sorted_m_vals) > 1 else 0.0
    clear_metric_dominance = (
        m_top1 >= 15.0
        and (m_top2 <= 1e-6 or m_top1 / m_top2 >= 1.8)
        and not has_localized_collapse
    )
    use_rich_fusion = (
        not clear_metric_dominance
        and (
            (log_surge_specificity > 0.0 and k_log_surge > 0)
            or (trace_specificity > 0.0 and k_trace_err > 0)
            or has_localized_collapse
        )
    )

    if not use_rich_fusion:
        # Fall back cleanly to incumbent metric ranking with calibrated confidence & abstention
        ranked = sorted(
            candidates,
            key=lambda s: (
                -(metric_best[s][0] if s in metric_best else 0.0),
                metric_best[s][1] if s in metric_best else 10**9,
                s,
            ),
        )
        top1_s = metric_best[ranked[0]][0] if ranked[0] in metric_best else 0.0
        top2_s = metric_best[ranked[1]][0] if len(ranked) > 1 and ranked[1] in metric_best else 0.0
        margin = (top1_s - top2_s) / max(top1_s, 1e-6) if top1_s > 0 else 0.0
        coverage_ratio = len(metric_best) / max(1, len(candidates))
        conf = round(min(0.95, max(0.0, (1.0 - math.exp(-top1_s / 8.0)) * (0.45 + 0.55 * margin))), 4)
        abstain = top1_s < 3.5 or margin < abstain_margin_threshold
        return {
            "ranking": ranked,
            "hypotheses": [
                {
                    "service": s,
                    "score": round(metric_best[s][0], 4) if s in metric_best else 0.0,
                    "metric_score": round(metric_best[s][0], 4) if s in metric_best else 0.0,
                    "log_score": 0.0,
                    "trace_score": 0.0,
                    "onset": metric_best[s][1] if s in metric_best else None,
                    "evidence": [f"metric:{metric_best[s][2]}"] if s in metric_best else [],
                }
                for s in ranked[:5]
            ],
            "confidence": conf,
            "abstain": abstain,
            "abstain_reason": (
                "no_significant_anomaly" if top1_s < 3.5 else ("ambiguous_competing_hypotheses" if abstain else None)
            ),
            "evidence_quality": round(coverage_ratio, 4),
            "fusion_mode": "incumbent_metric_fallback_high_entropy_storm",
        }

    # Fuse metric, specificity-weighted log, trace, and change evidence on a bounded commensurate scale
    direct_scores: dict[str, float] = {}
    per_svc_details: dict[str, dict[str, Any]] = {}
    metric_values = [v[0] for v in metric_best.values() if v[0] > 0]
    metric_peak = max(metric_values) if metric_values else 1.0
    earliest_onset = min((v[1] for v in metric_best.values() if v[0] >= 3.5), default=0)

    for svc in candidates:
        m_raw, m_onset, m_chan = metric_best.get(svc, (0.0, 10**9, "none"))
        # Log-compressed metric score preserves ordering while preventing single-column
        # near-zero-variance z-score explosions from drowning localized log/trace evidence.
        m_comp = 5.0 * math.log1p(max(0.0, m_raw)) if m_raw > 0 else 0.0
        # Precomputed evidence can legitimately omit services with no observed
        # anomalous metric columns; lack of that receipt is not an exception.
        anomalous_count = anomalous_cols_per_svc.get(svc, 0)
        if anomalous_count >= 2:
            m_comp += min(2.0, 0.75 * (anomalous_count - 1))

        # Specificity-weighted log and trace evidence (traffic collapse stays full weight)
        l_pts = 0.0
        l_reasons: list[str] = []
        if svc in log_map:
            ls = log_map[svc]
            raw_l, raw_lr = log_raw_by_svc[svc]
            drop_ratio = float(ls.get("log_drop_ratio") or 0.0)
            has_drop = bool(ls.get("anomalous_traffic_drop")) and drop_ratio >= 0.65
            drop_pts = 8.5 * min(1.0, drop_ratio) if has_drop else 0.0
            surge_pts = max(0.0, raw_l - drop_pts) * log_surge_specificity
            l_pts = drop_pts + surge_pts
            if l_pts > 0.0:
                l_reasons = list(raw_lr)

        t_pts = 0.0
        t_reasons: list[str] = []
        if svc in trace_raw_by_svc and trace_specificity > 0.0:
            raw_t, raw_tr = trace_raw_by_svc[svc]
            t_pts = raw_t * trace_specificity
            if t_pts > 0.0:
                t_reasons = list(raw_tr)

        # Discount isolated late-onset background disk-I/O spikes that have zero log/trace corroboration
        # when another service already failed much earlier.
        if (
            m_chan in {"diskio", "disk"}
            and l_pts == 0.0
            and t_pts == 0.0
            and anomalous_count <= 1
            and m_onset > earliest_onset + 90
        ):
            m_comp *= 0.55

        # Ingress/edge services often mirror downstream RPC failures in their own error logs/spans
        # without collapsing themselves. Dampen pure error-mirroring on ingress when own logs did not drop.
        if svc in ingress_nodes and l_pts > 0.0:
            ls = log_map.get(svc) or {}
            if not ls.get("anomalous_traffic_drop") and m_chan in {"error", "none"}:
                l_pts *= 0.45
                t_pts *= 0.55

        # Optional deployment/change event boost (strictly bounded)
        chg_pts = 2.0 if (change_services and svc in change_services and (m_raw >= 3.5 or l_pts > 0 or t_pts > 0)) else 0.0

        # Preserve strong metric-dominance when a clear infrastructure fault (CPU/mem/disk/socket/delay)
        # stands far above all other services, while letting strong log/trace crash evidence lift
        # application faults whose metric shift is small.
        rel_metric_bonus = 4.0 * (m_raw / metric_peak) if m_raw >= 3.5 else 0.0
        total_direct = m_comp + rel_metric_bonus + l_pts + t_pts + chg_pts

        evidence: list[str] = []
        if m_raw >= 3.5:
            evidence.append(f"metric:{m_chan}({m_raw:.1f},t={m_onset})")
        evidence.extend(l_reasons)
        evidence.extend(t_reasons)
        if chg_pts > 0:
            evidence.append("recent_change")

        direct_scores[svc] = total_direct
        per_svc_details[svc] = {
            "service": svc,
            "raw_metric_score": round(m_raw, 4),
            "metric_score": round(m_comp + rel_metric_bonus, 4),
            "log_score": round(l_pts, 4),
            "trace_score": round(t_pts, 4),
            "onset": m_onset if m_raw > 0 else None,
            "evidence": evidence,
        }

    # 5. Conservative topology-aware propagation (only when verified trace edges exist)
    final_scores = dict(direct_scores)
    if use_topology and (callers or callees):
        peak_direct = max(direct_scores.values()) or 1.0
        for svc in candidates:
            base = direct_scores[svc]
            if base <= 0.5:
                continue
            m_onset = metric_best[svc][1] if svc in metric_best else 10**9
            # Corroboration from anomalous callers (bounded, requires direct evidence on callee!)
            sup = 0.0
            if callers[svc]:
                corrobs = [
                    (direct_scores[c] / peak_direct)
                    * (1.0 if m_onset <= (metric_best[c][1] if c in metric_best else 10**9) + 10 else 0.70)
                    for c in callers[svc]
                    if direct_scores[c] >= 0.35 * peak_direct
                ]
                if corrobs:
                    sup = min(1.0, max(corrobs) + 0.10 * (len(corrobs) - 1))

            # Causal explanation discount: if a downstream callee has strong direct evidence
            # (especially with earlier/concurrent onset), this upstream caller is likely a symptom.
            pen = 0.0
            if callees[svc]:
                expl = [
                    (direct_scores[d] / peak_direct)
                    * (1.0 if (metric_best[d][1] if d in metric_best else 10**9) <= m_onset + 10 else 0.55)
                    for d in callees[svc]
                    if direct_scores[d] >= 0.40 * peak_direct
                ]
                if expl:
                    pen = max(expl)

            # Apply bounded adjustments (+14% max caller corroboration, -22% max callee-explained discount)
            final_scores[svc] = max(0.0, base + (0.14 * sup - 0.22 * pen) * peak_direct)

    ranked = sorted(
        candidates,
        key=lambda s: (
            -final_scores[s],
            -(metric_best[s][0] if s in metric_best else 0.0),
            metric_best[s][1] if s in metric_best else 10**9,
            s,
        ),
    )

    s1 = final_scores[ranked[0]]
    s2 = final_scores[ranked[1]] if len(ranked) > 1 else 0.0
    margin = (s1 - s2) / max(s1, 1e-6) if s1 > 0 else 0.0
    modalities_present = int(bool(metric_best)) + int(bool(log_map)) + int(bool(tr_stats))
    coverage_ratio = len(metric_best) / max(1, len(candidates))
    evidence_quality = round(min(1.0, 0.65 * coverage_ratio + 0.35 * (modalities_present / 3.0)), 4)

    # Calibrated top-1 confidence combining signal strength, margin over runner-up, and evidence quality
    strength = 1.0 - math.exp(-s1 / 12.0)
    confidence = round(min(0.98, max(0.0, strength * (0.35 + 0.65 * margin) * (0.5 + 0.5 * evidence_quality))), 4)
    abstain = s1 < 6.0 or margin < abstain_margin_threshold
    abstain_reason = None
    if s1 < 6.0:
        abstain_reason = "insufficient_anomaly_evidence"
    elif margin < abstain_margin_threshold:
        abstain_reason = "ambiguous_competing_hypotheses"

    hypotheses = []
    for svc in ranked[:5]:
        det = dict(per_svc_details[svc])
        det["score"] = round(final_scores[svc], 4)
        hypotheses.append(det)

    return {
        "ranking": ranked,
        "hypotheses": hypotheses,
        "confidence": confidence,
        "abstain": abstain,
        "abstain_reason": abstain_reason,
        "evidence_quality": evidence_quality,
    }
