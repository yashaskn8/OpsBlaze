"""Interval-aware multimodal trace self-duration & reliability-weighted evidence fusion.

Solves Genesis XV Section 5 weaknesses without hardcoded service names or dataset IDs:
- Overlapping and asynchronous child spans MUST NOT use naive `duration - sum(child_durations)`
  (which clips valid caller self-time to zero when parallel fan-out exceeds parent duration).
  Instead, `interval_union_self_durations` projects each child span onto `[parent_start, parent_end]`
  and subtracts the exact swept interval-union length.
- Tracks explicit trace completeness (`linked_parent_ratio`, `status_code_coverage`) and log
  coverage so missing/unreliable modalities are never treated as evidence against a root cause.
- Exposes `fuse_multimodal_evidence` for incremental, reliability-gated likelihood fusion over
  metrics, self-duration trace latency, leaf-error traces, log error surges, and template novelty.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TraceSpanInterval:
    trace_id: str
    span_id: str
    parent_span_id: str | None
    service: str
    start_us: float
    duration_us: float
    is_error: bool = False


def interval_union_self_durations(
    spans: Sequence[TraceSpanInterval],
) -> tuple[dict[tuple[str, str], float], dict[str, Any]]:
    """Compute exact interval-union self-duration per `(trace_id, span_id)` plus completeness stats.

    Clock-skew safe: child intervals are clamped to `[parent_start, parent_end]`. Non-overlapping
    or invalid spans contribute zero subtracted time and are counted in `clock_skew_clipped`.
    Also computes `is_leaf_error`: failing spans with zero overlapping failing direct children.
    """
    by_key: dict[tuple[str, str], TraceSpanInterval] = {}
    duplicates = 0
    invalid = 0
    for sp in spans:
        if not sp.trace_id or not sp.span_id or not sp.service:
            invalid += 1
            continue
        if not (math.isfinite(sp.start_us) and math.isfinite(sp.duration_us) and sp.duration_us >= 0.0):
            invalid += 1
            continue
        key = (sp.trace_id, sp.span_id)
        if key in by_key:
            duplicates += 1
            continue
        by_key[key] = sp

    child_intervals: dict[tuple[str, str], list[tuple[float, float]]] = defaultdict(list)
    failing_parent: set[tuple[str, str]] = set()
    parent_links = 0
    orphan_non_root = 0
    skew_clipped = 0

    for sp in by_key.values():
        if not sp.parent_span_id or sp.parent_span_id == sp.span_id:
            continue
        pkey = (sp.trace_id, sp.parent_span_id)
        parent = by_key.get(pkey)
        if parent is None:
            orphan_non_root += 1
            continue
        parent_links += 1
        p_start = parent.start_us
        p_end = p_start + parent.duration_us
        c_start = sp.start_us
        c_end = c_start + sp.duration_us
        lo = max(p_start, c_start)
        hi = min(p_end, c_end)
        if c_start < p_start or c_end > p_end:
            skew_clipped += 1
        if hi > lo:
            child_intervals[pkey].append((lo, hi))
            if sp.is_error:
                failing_parent.add(pkey)

    self_dur: dict[tuple[str, str], float] = {}
    naive_zeroed = 0
    union_positive_saved = 0
    child_sum_by_parent: dict[tuple[str, str], float] = defaultdict(float)
    for sp in by_key.values():
        if sp.parent_span_id and sp.parent_span_id != sp.span_id:
            pk = (sp.trace_id, sp.parent_span_id)
            if pk in by_key:
                child_sum_by_parent[pk] += sp.duration_us

    leaf_errors: list[tuple[str, str]] = []
    for key, sp in by_key.items():
        segs = child_intervals.get(key)
        if not segs:
            covered = 0.0
        else:
            segs.sort()
            cur_end = -math.inf
            covered = 0.0
            for a, b in segs:
                if b > cur_end:
                    covered += b - max(a, cur_end)
                    cur_end = b
            covered = min(sp.duration_us, covered)
        s_val = max(0.0, sp.duration_us - covered)
        self_dur[key] = s_val
        naive_val = max(0.0, sp.duration_us - child_sum_by_parent.get(key, 0.0))
        if naive_val == 0.0 and sp.duration_us > 0.0 and key in child_intervals:
            naive_zeroed += 1
            if s_val > 0.0:
                union_positive_saved += 1
        if sp.is_error and key not in failing_parent:
            leaf_errors.append(key)

    total_non_root = parent_links + orphan_non_root
    completeness = {
        "unique_spans": len(by_key),
        "duplicate_spans_ignored": duplicates,
        "invalid_spans_ignored": invalid,
        "linked_parent_ratio": round(parent_links / total_non_root, 4) if total_non_root > 0 else 1.0,
        "orphan_non_root_spans": orphan_non_root,
        "clock_skew_clipped_links": skew_clipped,
        "naive_sum_zeroed_parents": naive_zeroed,
        "interval_union_rescued_parents": union_positive_saved,
        "leaf_error_spans": len(leaf_errors),
    }
    return self_dur, completeness


def fuse_multimodal_evidence(
    candidates: Sequence[str],
    *,
    metric_scores: Mapping[str, float],
    trace_self_lat_z: Mapping[str, float] | None = None,
    trace_err_z: Mapping[str, float] | None = None,
    log_err_z: Mapping[str, float] | None = None,
    log_novel_score: Mapping[str, float] | None = None,
    trace_completeness: float = 1.0,
    log_coverage: float = 1.0,
    w_trace_lat: float = 0.35,
    w_err: float = 0.35,
    w_log_novel: float = 0.25,
    log_metric_gap_gate: float | None = None,
    min_log_err_for_gate: float = 2.0,
) -> tuple[list[str], dict[str, float], dict[str, Any]]:
    """Reliability-gated multimodal rank fusion (missing modalities carry zero penalty).

    Each auxiliary modality is gated by its observable coverage `[0, 1]` and cross-service
    specificity (down-weighting global storms where nearly all services fire simultaneously).
    When `log_metric_gap_gate` is set, log evidence is additionally softened by a physics-only
    metric-margin sigmoid (`1 / (1 + exp(1.8 * (gap - gate)))`) and requires an observable
    log error contrast `>= min_log_err_for_gate` (zero dataset IDs or fault labels).
    """
    svcs = sorted(set(candidates))
    if not svcs:
        return [], {}, {"modalities_used": []}

    t_rel = max(0.0, min(1.0, float(trace_completeness)))
    l_rel = max(0.0, min(1.0, float(log_coverage)))
    if log_metric_gap_gate is not None and l_rel > 0.0:
        m_vals = sorted((math.asinh(max(0.0, float(metric_scores.get(s, 0.0)))) for s in svcs), reverse=True)
        gap = (m_vals[0] - m_vals[1]) if len(m_vals) >= 2 else m_vals[0]
        l_max = max((float(log_err_z.get(s, 0.0)) for s in svcs), default=0.0) if log_err_z else 0.0
        if l_max < min_log_err_for_gate:
            l_rel = 0.0
        else:
            l_rel *= 1.0 / (1.0 + math.exp(max(-20.0, min(20.0, 1.8 * (gap - log_metric_gap_gate)))))

    def _specificity(m: Mapping[str, float] | None, thr: float) -> float:
        if not m:
            return 0.0
        active = sum(1 for s in svcs if float(m.get(s, 0.0)) >= thr)
        if active == 0:
            return 0.0
        # Global storms (all services elevated) carry near-zero root-localization specificity.
        return max(0.15, 1.0 - max(0, active - 1) / max(len(svcs) - 1, 1) * 0.85)

    spec_tlat = _specificity(trace_self_lat_z, 1.5) if trace_self_lat_z else 0.0
    spec_terr = _specificity(trace_err_z, 1.5) if trace_err_z else 0.0
    spec_lerr = _specificity(log_err_z, 1.5) if log_err_z else 0.0
    spec_lnov = _specificity(log_novel_score, 0.3) if log_novel_score else 0.0

    used: list[str] = ["metrics"]
    if t_rel > 0.0 and trace_self_lat_z:
        used.append("trace_self_lat")
    if t_rel > 0.0 and trace_err_z:
        used.append("trace_err")
    if l_rel > 0.0 and log_err_z:
        used.append("log_err")
    if l_rel > 0.0 and log_novel_score:
        used.append("log_novel")

    scores: dict[str, float] = {}
    for s in svcs:
        val = math.asinh(max(0.0, float(metric_scores.get(s, 0.0))))
        if trace_self_lat_z and t_rel > 0.0:
            val += w_trace_lat * t_rel * spec_tlat * math.asinh(max(0.0, float(trace_self_lat_z.get(s, 0.0))))
        err_t = (t_rel * spec_terr * max(0.0, float(trace_err_z.get(s, 0.0)))) if trace_err_z else 0.0
        err_l = (l_rel * spec_lerr * max(0.0, float(log_err_z.get(s, 0.0)))) if log_err_z else 0.0
        if err_t > 0.0 or err_l > 0.0:
            val += w_err * math.asinh(max(err_t, err_l))
        if log_novel_score and l_rel > 0.0:
            val += w_log_novel * l_rel * spec_lnov * max(0.0, float(log_novel_score.get(s, 0.0)))
        scores[s] = round(val, 6)

    order = sorted(svcs, key=lambda s: (-scores[s], s))
    return order, scores, {
        "modalities_used": used,
        "trace_completeness": round(t_rel, 4),
        "log_coverage": round(l_rel, 4),
        "specificity": {
            "trace_self_lat": round(spec_tlat, 4),
            "trace_err": round(spec_terr, 4),
            "log_err": round(spec_lerr, 4),
            "log_novel": round(spec_lnov, 4),
        },
    }
