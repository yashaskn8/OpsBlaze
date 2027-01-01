"""Network-aware span decomposition and evidence-quality-aware multimodal RCA.

Pure, zero-dependency, domain-agnostic statistical localization module.
Issues **ZERO causal certifications** — separates statistical node/edge ranking
from causal identification and explicitly flags clock skew, missing spans,
endpoint ambiguity, and insufficient evidence.

Key mechanisms:
1. Client/server span decomposition (`decompose_spans`):
   - Matches `parent_id -> span_id` within the same `trace_id` (bounded memory).
   - Computes **clock-skew-immune edge RTT** `parent.duration_us - child.duration_us`
     on 1-to-1 cross-service calls (uses each node's own monotonic duration clock).
   - Computes **one-way request/response deltas** (`child.start_ns - parent.start_ns`,
     `parent.end_ns - child.end_ns`) and flags clock skew whenever either is `< -500 us`.
   - Computes **self processing time** `span.duration_us - merged_children_union_us`
     so downstream waits are not falsely blamed on upstream callers.
2. Joint node-vs-edge network tomography (`score_trace_decomposition`):
   - Separates `network_delay` (edge RTT spikes while callee self-time stays flat;
     fanout consistency distinguishes delayed hub node vs single delayed edge) from
     node processing delays (self-time spike with flat edge RTT) and early-return /
     exception short-circuits (operation mix shift / span volume drop).
   - Preserves competing edge hypotheses and marks single-caller leaf edges as
     `endpoint_ambiguous=True` when ingress/egress telemetry cannot distinguish sides.
3. Unsupervised evidence-quality-aware adaptive fusion (`fuse_modalities_adaptive`):
   - Weights each modality dynamically per incident from its own signal strength,
     peak-to-background contrast, and normalized concentration — zero fault labels,
     zero system/service names, zero fixed brittle weights.
   - Prevents flat/noisy modalities from diluting sharply localized signals
     (e.g., noisy metrics diluting exception/return log templates or flat CPU
     diluting edge-RTT spikes).
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

CLOCK_SKEW_TOLERANCE_US = 500.0
MIN_EDGE_PAIRS = 2
MAX_SPAN_MAP_DEFAULT = 80_000


@dataclass(frozen=True)
class SpanSample:
    """Compact normalized span record (microsecond durations, nanosecond epochs)."""

    trace_id: str
    span_id: str
    parent_id: str
    service: str
    operation: str
    start_ns: int
    end_ns: int
    duration_us: float
    is_error: bool = False


def _merged_union_us(intervals: list[tuple[int, int]]) -> float:
    """Total duration (us) of the union of possibly overlapping child spans."""
    if not intervals:
        return 0.0
    intervals.sort()
    cur_s, cur_e = intervals[0]
    total_ns = 0
    for s, e in intervals[1:]:
        if s <= cur_e:
            if e > cur_e:
                cur_e = e
        else:
            total_ns += max(0, cur_e - cur_s)
            cur_s, cur_e = s, e
    total_ns += max(0, cur_e - cur_s)
    return total_ns / 1000.0


def _quantile(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
    return s[idx]


def summarize_spans(
    spans: Iterable[SpanSample],
    *,
    max_spans: int = MAX_SPAN_MAP_DEFAULT,
    max_samples_per_key: int = 256,
) -> dict[str, Any]:
    """Decompose raw spans into compact, bounded node self-time & edge-RTT summaries."""
    by_id: dict[tuple[str, str], SpanSample] = {}
    children_of: defaultdict[tuple[str, str], list[SpanSample]] = defaultdict(list)
    svc_cnt: Counter[str] = Counter()
    svc_err: Counter[str] = Counter()
    op_cnt: Counter[str] = Counter()
    dropped_overflow = 0

    for sp in spans:
        if not sp.service or not sp.span_id:
            continue
        if len(by_id) >= max_spans:
            dropped_overflow += 1
            continue
        key = (sp.trace_id, sp.span_id)
        by_id[key] = sp
        svc_cnt[sp.service] += 1
        if sp.is_error:
            svc_err[sp.service] += 1
        if sp.operation:
            op_cnt[f"{sp.service}|{sp.operation[:80]}"] += 1

    orphan_parents = 0
    for sp in by_id.values():
        if sp.parent_id and sp.parent_id != "root":
            pkey = (sp.trace_id, sp.parent_id)
            if pkey in by_id:
                children_of[pkey].append(sp)
            else:
                orphan_parents += 1

    # Bounded reservoirs per key for robust quantiles (mean + P90 catch intermittent delay!).
    svc_self_samples: defaultdict[str, list[float]] = defaultdict(list)
    svc_tot_samples: defaultdict[str, list[float]] = defaultdict(list)
    edge_rtt_samples: defaultdict[tuple[str, str], list[float]] = defaultdict(list)
    edge_req_samples: defaultdict[tuple[str, str], list[float]] = defaultdict(list)
    edge_resp_samples: defaultdict[tuple[str, str], list[float]] = defaultdict(list)
    edge_cnt: Counter[tuple[str, str]] = Counter()
    edge_skew: Counter[tuple[str, str]] = Counter()
    edge_err: Counter[tuple[str, str]] = Counter()

    def _push_bounded(bucket: list[float], val: float, count_seen: int) -> None:
        if not math.isfinite(val):
            return
        if len(bucket) < max_samples_per_key:
            bucket.append(val)
        else:
            # Deterministic evenly-spaced replacement (no RNG needed, reproducible!).
            idx = count_seen % max_samples_per_key
            bucket[idx] = val

    svc_seen: Counter[str] = Counter()
    for pkey, sp in by_id.items():
        dur = max(0.0, sp.duration_us) if math.isfinite(sp.duration_us) else 0.0
        kids = children_of.get(pkey)
        if not kids:
            self_us = dur
        else:
            # Exclude invalid/zero timestamps from union calculation.
            ivs = [
                (k.start_ns, k.end_ns)
                for k in kids
                if k.end_ns >= k.start_ns and k.start_ns > 0
            ]
            if ivs:
                child_union = _merged_union_us(ivs)
            else:
                child_union = max((max(0.0, k.duration_us) for k in kids), default=0.0)
            self_us = max(0.0, dur - child_union)

            # Exact 1-to-1 cross-service RPC edge RTT decomposition:
            # Only attribute `parent.dur - child.dur` to edge (parent->child) when `parent`
            # has exactly ONE direct child span (avoids blaming fanout orchestration!).
            if len(kids) == 1:
                ch = kids[0]
                if ch.service != sp.service:
                    ek = (sp.service, ch.service)
                    ec = edge_cnt[ek]
                    edge_cnt[ek] = ec + 1
                    if ch.is_error or sp.is_error:
                        edge_err[ek] += 1
                    rtt_us = max(0.0, dur - max(0.0, ch.duration_us))
                    _push_bounded(edge_rtt_samples[ek], rtt_us, ec)
                    if sp.start_ns > 0 and ch.start_ns > 0 and sp.end_ns >= sp.start_ns and ch.end_ns >= ch.start_ns:
                        req_us = (ch.start_ns - sp.start_ns) / 1000.0
                        resp_us = (sp.end_ns - ch.end_ns) / 1000.0
                        if req_us < -CLOCK_SKEW_TOLERANCE_US or resp_us < -CLOCK_SKEW_TOLERANCE_US:
                            edge_skew[ek] += 1
                        else:
                            _push_bounded(edge_req_samples[ek], max(0.0, req_us), ec)
                            _push_bounded(edge_resp_samples[ek], max(0.0, resp_us), ec)
            else:
                # Track multi-child topology edges cleanly without polluting 1-to-1 RTT.
                for ch in kids:
                    if ch.service != sp.service:
                        edge_cnt[(sp.service, ch.service)] += 1
                        if ch.is_error:
                            edge_err[(sp.service, ch.service)] += 1

        sn = svc_seen[sp.service]
        svc_seen[sp.service] = sn + 1
        _push_bounded(svc_self_samples[sp.service], self_us, sn)
        _push_bounded(svc_tot_samples[sp.service], dur, sn)

    svc_stats: dict[str, dict[str, float]] = {}
    for s, c in svc_cnt.items():
        ss = svc_self_samples[s]
        ts = svc_tot_samples[s]
        svc_stats[s] = {
            "count": float(c),
            "err": float(svc_err[s]),
            "self_mean": round(sum(ss) / len(ss), 2) if ss else 0.0,
            "self_p90": round(_quantile(ss, 0.90), 2) if ss else 0.0,
            "tot_mean": round(sum(ts) / len(ts), 2) if ts else 0.0,
            "tot_p90": round(_quantile(ts, 0.90), 2) if ts else 0.0,
        }

    edge_stats: dict[str, dict[str, float]] = {}
    for (u, v), c in edge_cnt.items():
        ek_s = f"{u}->{v}"
        rs = edge_rtt_samples[(u, v)]
        rqs = edge_req_samples[(u, v)]
        rps = edge_resp_samples[(u, v)]
        edge_stats[ek_s] = {
            "count": float(c),
            "rtt_pairs": float(len(rs)),
            "err": float(edge_err[(u, v)]),
            "skew_events": float(edge_skew[(u, v)]),
            "rtt_mean": round(sum(rs) / len(rs), 2) if rs else 0.0,
            "rtt_p90": round(_quantile(rs, 0.90), 2) if rs else 0.0,
            "req_mean": round(sum(rqs) / len(rqs), 2) if rqs else 0.0,
            "resp_mean": round(sum(rps) / len(rps), 2) if rps else 0.0,
        }

    return {
        "svc": svc_stats,
        "edges": edge_stats,
        "op_cnt": dict(op_cnt),
        "meta": {
            "spans_indexed": len(by_id),
            "orphan_parents": orphan_parents,
            "dropped_overflow": dropped_overflow,
            "clock_skew_edges": sum(1 for v in edge_stats.values() if v["skew_events"] > 0),
        },
    }


def merge_span_summaries(items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Combine multiple per-minute bounded span summaries conservatively."""
    svc_w: defaultdict[str, dict[str, float]] = defaultdict(lambda: {"count": 0.0, "err": 0.0, "self_num": 0.0, "self_p90": 0.0, "tot_num": 0.0, "tot_p90": 0.0})
    edge_w: defaultdict[str, dict[str, float]] = defaultdict(lambda: {"count": 0.0, "rtt_pairs": 0.0, "err": 0.0, "skew_events": 0.0, "rtt_num": 0.0, "rtt_p90": 0.0, "req_num": 0.0, "resp_num": 0.0})
    op_cnt: Counter[str] = Counter()
    meta = {"spans_indexed": 0, "orphan_parents": 0, "dropped_overflow": 0, "clock_skew_edges": 0}
    for it in items:
        for s, st in (it.get("svc") or {}).items():
            c = float(st.get("count", 0.0))
            d = svc_w[s]
            d["count"] += c
            d["err"] += float(st.get("err", 0.0))
            d["self_num"] += float(st.get("self_mean", 0.0)) * c
            d["self_p90"] = max(d["self_p90"], float(st.get("self_p90", 0.0)))
            d["tot_num"] += float(st.get("tot_mean", 0.0)) * c
            d["tot_p90"] = max(d["tot_p90"], float(st.get("tot_p90", 0.0)))
        for ek, et in (it.get("edges") or {}).items():
            c = float(et.get("count", 0.0))
            rp = float(et.get("rtt_pairs", 0.0))
            d = edge_w[ek]
            d["count"] += c
            d["rtt_pairs"] += rp
            d["err"] += float(et.get("err", 0.0))
            d["skew_events"] += float(et.get("skew_events", 0.0))
            d["rtt_num"] += float(et.get("rtt_mean", 0.0)) * rp
            d["rtt_p90"] = max(d["rtt_p90"], float(et.get("rtt_p90", 0.0)))
            d["req_num"] += float(et.get("req_mean", 0.0)) * rp
            d["resp_num"] += float(et.get("resp_mean", 0.0)) * rp
        op_cnt.update(it.get("op_cnt") or {})
        m = it.get("meta") or {}
        for k in ("spans_indexed", "orphan_parents", "dropped_overflow"):
            meta[k] += int(m.get(k, 0))

    svc_out = {
        s: {
            "count": d["count"],
            "err": d["err"],
            "self_mean": round(d["self_num"] / max(1.0, d["count"]), 2),
            "self_p90": round(d["self_p90"], 2),
            "tot_mean": round(d["tot_num"] / max(1.0, d["count"]), 2),
            "tot_p90": round(d["tot_p90"], 2),
        }
        for s, d in svc_w.items()
    }
    edge_out = {
        ek: {
            "count": d["count"],
            "rtt_pairs": d["rtt_pairs"],
            "err": d["err"],
            "skew_events": d["skew_events"],
            "rtt_mean": round(d["rtt_num"] / max(1.0, d["rtt_pairs"]), 2),
            "rtt_p90": round(d["rtt_p90"], 2),
            "req_mean": round(d["req_num"] / max(1.0, d["rtt_pairs"]), 2),
            "resp_mean": round(d["resp_num"] / max(1.0, d["rtt_pairs"]), 2),
        }
        for ek, d in edge_w.items()
    }
    meta["clock_skew_edges"] = sum(1 for v in edge_out.values() if v["skew_events"] > 0)
    return {"svc": svc_out, "edges": edge_out, "op_cnt": dict(op_cnt), "meta": meta}


def score_trace_decomposition(
    base: Mapping[str, Any],
    inc: Mapping[str, Any],
    *,
    n_base_windows: int = 1,
    n_inc_windows: int = 1,
) -> dict[str, Any]:
    """Separate node self-time anomalies, network edge-RTT anomalies, and op shifts.

    Network tomography rule (pure physics, zero hardcoded service names):
    - When a pod experiences container network delay (`tc netem`), ALL attached edges
      (outgoing `u -> w` AND incoming `p -> u`) jump in clock-skew-immune RTT
      `parent.dur - child.dur`, while `u`'s internal self-time stays comparatively flat.
    - When a single edge `(u -> v)` jumps and `u`'s other outgoing edges are quiet,
      blame concentrates on the callee `v` (or remains explicitly endpoint-ambiguous
      when `u` has only one callee and zero other edges).
    - When `u` is a delayed hub node, MULTIPLE outgoing edges from `u` jump together
      (clearing healthy callees `w` whose OTHER incoming edges stay flat!).
    """
    n_b = max(1, n_base_windows)
    n_i = max(1, n_inc_windows)
    b_svc = base.get("svc") or {}
    i_svc = inc.get("svc") or {}
    b_edges = base.get("edges") or {}
    i_edges = inc.get("edges") or {}
    b_op = base.get("op_cnt") or {}
    i_op = inc.get("op_cnt") or {}

    all_svcs = set(b_svc) | set(i_svc)
    self_scores: dict[str, float] = {}
    tot_scores: dict[str, float] = {}
    op_scores: dict[str, float] = {}
    err_scores: dict[str, float] = {}

    for s in all_svcs:
        bs = b_svc.get(s) or {}
        is_ = i_svc.get(s) or {}
        bc = float(bs.get("count", 0.0))
        ic = float(is_.get("count", 0.0))
        if bc >= 2.0 and ic >= 2.0:
            # Blend mean and P90 relative log-shift to detect both sustained & intermittent stalls.
            bm = float(bs.get("self_mean", 0.0))
            im = float(is_.get("self_mean", 0.0))
            bp = float(bs.get("self_p90", 0.0))
            ip = float(is_.get("self_p90", 0.0))
            mean_j = math.log1p(max(0.0, (im - bm) / max(bm, 500.0)))
            p90_j = math.log1p(max(0.0, (ip - bp) / max(bp, 1000.0)))
            self_scores[s] = round(0.65 * mean_j + 0.35 * p90_j, 4)

            btm = float(bs.get("tot_mean", 0.0))
            itm = float(is_.get("tot_mean", 0.0))
            tot_scores[s] = round(math.log1p(max(0.0, (itm - btm) / max(btm, 500.0))), 4)

            ber = float(bs.get("err", 0.0)) / bc
            ier = float(is_.get("err", 0.0)) / ic
            err_scores[s] = round(max(0.0, ier - ber) * 5.0, 4)
        else:
            self_scores[s] = 0.0
            tot_scores[s] = 0.0
            err_scores[s] = 0.0

        pref = f"{s}|"
        ops_s = {k for k in (set(b_op) | set(i_op)) if k.startswith(pref)}
        op_shift = 0.0
        op_n = 0
        for k in ops_s:
            br = float(b_op.get(k, 0.0)) / n_b
            ir = float(i_op.get(k, 0.0)) / n_i
            if br >= 1.0 or ir >= 1.0:
                op_shift += abs(ir - br) / (br + 2.0)
                op_n += 1
        br_s = bc / n_b
        ir_s = ic / n_i
        vol_drop = max(0.0, (br_s - ir_s) / (br_s + 5.0))
        op_scores[s] = round((op_shift / max(1, op_n)) + 0.6 * vol_drop, 4)

    # Edge RTT jumps (clock-skew immune!) + skew tracking.
    edge_jump: dict[tuple[str, str], float] = {}
    edge_abs_jump_ms: dict[tuple[str, str], float] = {}
    out_edges: defaultdict[str, list[tuple[str, str]]] = defaultdict(list)
    in_edges: defaultdict[str, list[tuple[str, str]]] = defaultdict(list)
    skew_flagged_edges: list[str] = []

    for ek_s in set(b_edges) | set(i_edges):
        if "->" not in ek_s:
            continue
        u, v = ek_s.split("->", 1)
        be = b_edges.get(ek_s) or {}
        ie = i_edges.get(ek_s) or {}
        if float(ie.get("skew_events", 0.0)) > 0.0 or float(be.get("skew_events", 0.0)) > 0.0:
            skew_flagged_edges.append(ek_s)
        brp = float(be.get("rtt_pairs", 0.0))
        irp = float(ie.get("rtt_pairs", 0.0))
        if brp < MIN_EDGE_PAIRS or irp < MIN_EDGE_PAIRS:
            continue
        out_edges[u].append((u, v))
        in_edges[v].append((u, v))
        bm = float(be.get("rtt_mean", 0.0))
        im = float(ie.get("rtt_mean", 0.0))
        bp = float(be.get("rtt_p90", 0.0))
        ip = float(ie.get("rtt_p90", 0.0))
        # Relative + absolute RTT jump (requires real millisecond shift, not sub-ms jitter!).
        delta_ms = max(0.0, (im - bm) / 1000.0)
        mean_j = math.log1p(max(0.0, (im - bm) / max(bm, 1000.0)))
        p90_j = math.log1p(max(0.0, (ip - bp) / max(bp, 2000.0)))
        # Mildly gate tiny sub-millisecond noise while preserving genuine >=2 ms delays.
        gate = min(1.0, delta_ms / 5.0)
        j = gate * (0.65 * mean_j + 0.35 * p90_j)
        if j > 0.0:
            edge_jump[(u, v)] = j
            edge_abs_jump_ms[(u, v)] = round(delta_ms, 2)

    # Joint edge-to-node network tomography attribution.
    net_node_scores: dict[str, float] = {}
    edge_hypotheses: list[dict[str, Any]] = []
    for (u, v), j in sorted(edge_jump.items(), key=lambda x: (-x[1], x[0])):
        u_outs = out_edges.get(u, [])
        v_ins = in_edges.get(v, [])
        ambiguous = len(u_outs) <= 1 and len(v_ins) <= 1
        edge_hypotheses.append({
            "edge": f"{u}->{v}",
            "rtt_jump_score": round(j, 4),
            "rtt_delta_ms": edge_abs_jump_ms[(u, v)],
            "endpoint_ambiguous": ambiguous,
            "clock_skew_detected": f"{u}->{v}" in skew_flagged_edges,
        })

    # Precompute outgoing/incoming jump profiles per service.
    for s in all_svcs:
        outs = [edge_jump.get(e, 0.0) for e in out_edges.get(s, [])]
        ins = [edge_jump.get(e, 0.0) for e in in_edges.get(s, [])]
        if not outs and not ins:
            net_node_scores[s] = 0.0
            continue
        # Outgoing fanout signal: strong ONLY when a substantial fraction/median of s's
        # outgoing edges jump (signature of egress delay on s itself!).
        out_med = _quantile(outs, 0.50) if outs else 0.0
        out_max = max(outs, default=0.0)
        # Incoming signal: discount any edge (p -> s) if caller p's OTHER outgoing edges
        # ALSO jumped (meaning p itself is the delayed node, NOT s!).
        clean_ins: list[float] = []
        for e in in_edges.get(s, []):
            p = e[0]
            j_ps = edge_jump.get(e, 0.0)
            other_p_outs = [edge_jump.get(oe, 0.0) for oe in out_edges.get(p, []) if oe != e]
            if other_p_outs:
                p_other_med = _quantile(other_p_outs, 0.50)
                # Caller p is delaying all its callees -> attribute to p, not s!
                discounted = max(0.0, j_ps - 0.85 * p_other_med)
            else:
                discounted = j_ps
            clean_ins.append(discounted)
        in_med = _quantile(clean_ins, 0.50) if clean_ins else 0.0
        in_max = max(clean_ins, default=0.0)

        # Combine ingress (incoming) + egress (outgoing fanout) tomography evidence.
        # If s has >=2 outgoing edges and median is quiet, do not blame s for one slow callee!
        egress_score = out_med if len(outs) >= 2 else 0.35 * out_max
        ingress_score = 0.65 * in_med + 0.35 * in_max
        # Bonus when BOTH incoming AND outgoing edges of s spike simultaneously (classic container netem!).
        both_bonus = 0.4 * min(in_max, out_med) if (in_max > 0.25 and out_med > 0.25) else 0.0
        net_node_scores[s] = round(max(0.0, ingress_score + egress_score + both_bonus), 4)

    # Callee-discount total duration scores for non-network slow-processing fallback.
    callees: defaultdict[str, set[str]] = defaultdict(set)
    for ek_s, et in i_edges.items():
        if "->" in ek_s and float(et.get("count", 0.0)) >= 2.0:
            u, v = ek_s.split("->", 1)
            callees[u].add(v)
    tot_adj: dict[str, float] = {}
    for s, val in tot_scores.items():
        ch_best = max((tot_scores.get(ch, 0.0) for ch in callees.get(s, ())), default=0.0)
        tot_adj[s] = round(val / (1.0 + 0.55 * ch_best), 4) if ch_best > 0.4 else val

    return {
        "self_time": self_scores,
        "edge_rtt": net_node_scores,
        "tot_adj": tot_adj,
        "op_shift": op_scores,
        "err_jump": err_scores,
        "edge_hypotheses": edge_hypotheses[:12],
        "clock_skew_edges": sorted(set(skew_flagged_edges))[:12],
    }


def modality_quality(
    scores: Mapping[str, float],
    *,
    scale_floor: float = 0.15,
) -> dict[str, float]:
    """Unsupervised per-incident information-quality metric for a modality ranking.

    Combines:
    - Signal strength (`log1p(peak / scale_floor)`): rejects flat silent modalities.
    - Contrast (`(top1 - median_pos) / (top1 + eps)`): rewards sharp localization.
    - Concentration (`1 - H(p)/log(K)` over positive entries): rejects noisy uniform spreads.
    """
    vals = [float(v) for v in scores.values() if math.isfinite(v) and v > 0.0]
    if not vals:
        return {"weight": 0.0, "peak": 0.0, "contrast": 0.0, "concentration": 0.0}
    vals.sort(reverse=True)
    peak = vals[0]
    if peak < scale_floor:
        return {"weight": 0.0, "peak": round(peak, 4), "contrast": 0.0, "concentration": 0.0}
    if len(vals) == 1:
        conc = 0.85
        contrast = 1.0
    else:
        med = _quantile(vals, 0.50)
        contrast = max(0.0, (peak - med) / peak)
        tot = sum(vals)
        probs = [v / tot for v in vals]
        ent = -sum(p * math.log(p) for p in probs if p > 0.0)
        conc = max(0.0, 1.0 - ent / math.log(len(vals)))
    strength = math.log1p(min(20.0, peak / scale_floor)) / math.log1p(20.0)
    # Scale-invariant sharpness: diffuse noise across many services collapses near zero,
    # while localized single-/few-service anomalies (edge RTT, log template bursts) dominate.
    weight = strength * (contrast ** 1.5) * (0.10 + 0.90 * (conc ** 1.5))
    return {
        "weight": round(weight, 4),
        "peak": round(peak, 4),
        "contrast": round(contrast, 4),
        "concentration": round(conc, 4),
    }


def fuse_modalities_adaptive(
    modalities: Mapping[str, Mapping[str, float]],
    *,
    scale_floors: Mapping[str, float] | None = None,
    reliability_priors: Mapping[str, float] | None = None,
    min_total_quality: float = 0.25,
    top_k: int = 10,
) -> dict[str, Any]:
    """Evidence-quality-aware adaptive multimodal fusion (unsupervised, conflict-aware).

    Each modality contributes proportionally to its **own incident-specific**
    signal quality (`strength * contrast * concentration`) times an optional
    out-of-fold prior reliability (default 1.0). Uses softmax-like normalized
    rank/score evidence so one noisy flat modality cannot drown out a sharp
    fault signature (e.g., TrainTicket `logs` or `edge_rtt`).
    """
    floors = scale_floors or {}
    priors = reliability_priors or {}
    mod_meta: dict[str, dict[str, float]] = {}
    all_svcs: set[str] = set()
    norm_mods: dict[str, dict[str, float]] = {}

    for mname, raw in modalities.items():
        if not raw:
            mod_meta[mname] = {"weight": 0.0, "effective_weight": 0.0, "peak": 0.0, "contrast": 0.0, "concentration": 0.0}
            continue
        q = modality_quality(raw, scale_floor=float(floors.get(mname, 0.15)))
        w = q["weight"] * max(0.0, float(priors.get(mname, 1.0)))
        q["effective_weight"] = round(w, 4)
        mod_meta[mname] = q
        mx = max((v for v in raw.values() if math.isfinite(v) and v > 0.0), default=0.0)
        if mx > 0.0 and w > 0.0:
            # Square-root/sharpened ratio reduces noisy tail inflation while preserving ties.
            norm_mods[mname] = {
                s: max(0.0, float(v)) / mx
                for s, v in raw.items()
                if math.isfinite(v) and v > 0.0
            }
            all_svcs.update(norm_mods[mname].keys())

    total_w = sum(m["effective_weight"] for m in mod_meta.values())
    if total_w < min_total_quality or not all_svcs:
        return {
            "ranked": [],
            "abstained": True,
            "abstention_reason": "insufficient_multimodal_signal_quality",
            "total_quality": round(total_w, 4),
            "modality_weights": mod_meta,
            "causal_certifications": [],
        }

    # Conflict-aware combination: weighted normalized score + agreement bonus
    # when two strong modalities concur on the same candidate.
    combined: dict[str, float] = {}
    for s in all_svcs:
        w_sum = 0.0
        strong_hits = 0
        for mname, nm in norm_mods.items():
            mw = mod_meta[mname]["effective_weight"]
            val = nm.get(s, 0.0)
            w_sum += mw * val
            if val >= 0.70 and mw >= 0.35:
                strong_hits += 1
        score = w_sum / total_w
        if strong_hits >= 2:
            score *= 1.0 + 0.10 * (strong_hits - 1)
        combined[s] = round(score, 4)

    ranked = sorted(combined.items(), key=lambda x: (-x[1], x[0]))[:top_k]
    return {
        "ranked": ranked,
        "abstained": False,
        "abstention_reason": None,
        "total_quality": round(total_w, 4),
        "modality_weights": mod_meta,
        "causal_certifications": [],
    }


def plan_discriminating_evidence(
    ranked_services: Sequence[tuple[str, float]],
    *,
    available_modalities: Iterable[str],
    clock_skew_edges: Sequence[str] = (),
    edge_hypotheses: Sequence[Mapping[str, Any]] = (),
    has_topology: bool = False,
    has_replicate_history: bool = False,
) -> dict[str, Any]:
    """Recommend the lowest-cost missing observation with highest expected discrimination.

    Never fabricates evidence or grants operational authority.
    """
    avail = set(available_modalities)
    ambiguous_margin = True
    if len(ranked_services) >= 2 and ranked_services[0][1] > 0.0:
        margin = (ranked_services[0][1] - ranked_services[1][1]) / ranked_services[0][1]
        ambiguous_margin = margin < 0.20
    elif len(ranked_services) == 1:
        ambiguous_margin = False

    catalog = (
        ("trace_edge_rtt", 2, 0.90, "Client/server span RTT separates network delay from CPU/processing."),
        ("application_logs", 1, 0.80, "Error/template deltas catch return and exception faults silent in metrics."),
        ("service_dependencies", 1, 0.70, "Verified call topology discounts downstream propagated symptoms."),
        ("k8s_ownership", 1, 0.65, "Pod-to-service-to-deployment ownership resolves infrastructure vs service roots."),
        ("replicate_history", 4, 0.85, "Continuous healthy baseline enables calibrated Tier 2/3 causal tests."),
    )
    recs: list[dict[str, Any]] = []
    for name, cost, base_gain, rationale in catalog:
        present = (
            has_topology if name == "service_dependencies"
            else has_replicate_history if name == "replicate_history"
            else name in avail
        )
        if present:
            continue
        gain = base_gain * (1.0 if ambiguous_margin else 0.35)
        recs.append({
            "modality": name,
            "cost_units": cost,
            "expected_info_gain": round(gain, 3),
            "value_per_cost": round(gain / cost, 3),
            "rationale": rationale,
        })
    recs.sort(key=lambda x: (-x["value_per_cost"], x["cost_units"], x["modality"]))
    return {
        "ambiguous_top_hypothesis": ambiguous_margin,
        "clock_skew_detected": bool(clock_skew_edges),
        "endpoint_ambiguous_edges": [e["edge"] for e in edge_hypotheses if e.get("endpoint_ambiguous")],
        "recommended_acquisitions": recs,
        "authoritative": False,
        "auto_execute": False,
    }
