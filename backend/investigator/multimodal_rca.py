"""Statistical span and modality rankings. No causal certificates.

The historical 'rtt' keys denote parent-minus-child duration residuals.
They include application work, instrumentation and queueing. Even a paired
RPC cannot separate those contributions from transport without more sensors.
"""
from __future__ import annotations

import hashlib
import heapq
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
    kind: str = ""
    clock_id: str = ""
    asynchronous: bool = False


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


def _priority(key: tuple[str, str]) -> int:
    return int.from_bytes(hashlib.blake2b(repr(key).encode(), digest_size=8).digest(), "big")


def _pool(rows, measures, limit):
    """Merge sufficient statistics and deterministic bottom-k samples.

    Windows must be disjoint. Old summaries cannot reconstruct pooled tails,
    nor the denominators behind the historical one-way clock estimates.
    """
    result = {k: sum(r.get(k, 0) for r in rows) for k in ("count", "err", "skew_events", "rpc_pairs")}
    for name in measures:
        legacy = [r for r in rows if name + "_n" not in r]
        values = [entry for r in rows for entry in r.get(name + "_sample", ())]
        sample = heapq.nsmallest(limit, values)
        n = sum(r.get(name + "_n", 0) for r in rows)
        total = math.fsum(r.get(name + "_sum", 0) for r in rows)
        if legacy and name not in ("req", "resp"):
            for r in legacy:
                size = r.get("rtt_pairs" if name == "rtt" else "count", 0)
                total += r.get(name + "_mean", 0) * size
                n += size
        result[name + "_sample"] = sample
        result[name + "_sum"] = total
        result[name + "_n"] = n
        result[name + "_mean"] = total / n if n else None
        complete = not legacy and all(r.get(name + "_tail_supported", True) for r in rows)
        result[name + "_tail_supported"] = complete
        result[name + "_p90"] = _quantile([v for _, v in sample], .9) if sample and complete else None
        if name == "rtt":
            result["rtt_pairs"] = n
    return result


def summarize_spans(
    spans: Iterable[SpanSample], *, max_spans: int = MAX_SPAN_MAP_DEFAULT, max_samples_per_key: int = 256,
) -> dict[str, Any]:
    """Index unique spans by hash priority. Incomplete coverage disables decomposition."""
    if type(max_spans) is not int or type(max_samples_per_key) is not int or min(max_spans, max_samples_per_key) < 1:
        raise ValueError("positive integer limits required")
    indexed = {}
    heap = []
    meta = Counter(spans_indexed=0, orphan_parents=0, dropped_overflow=0, conflicts=0, invalid=0, cycles=0)
    for sp in spans:
        if (not all(type(s) is str and 0 < len(s) <= 512 for s in (sp.trace_id, sp.span_id, sp.service))
                or not isinstance(sp.parent_id, str) or not isinstance(sp.operation, str)
                or "|" in sp.service or "->" in sp.service or type(sp.is_error) is not bool
                or type(sp.duration_us) not in (int, float) or not 0 <= sp.duration_us <= 10**16
                or type(sp.start_ns) is not int or type(sp.end_ns) is not int
                or not 0 < sp.start_ns <= sp.end_ns <= 2**63-1):
            meta["invalid"] += 1
            continue
        key = sp.trace_id, sp.span_id
        if key in indexed:
            if indexed[key] is not None and indexed[key] != sp:
                meta["conflicts"] += 1
                indexed[key] = None
            continue
        entry = (-_priority(key), key)
        if len(heap) >= max_spans:
            meta["dropped_overflow"] += 1
            if entry <= heap[0]:
                continue
            del indexed[heapq.heapreplace(heap, entry)[1]]
        else:
            heapq.heappush(heap, entry)
        indexed[key] = sp

    valid = {k: v for k, v in indexed.items() if v is not None}
    done = set()
    for key in indexed:
        path = {}
        while key in valid and key not in done:
            if key in path:
                for bad in list(path)[path[key]:]:
                    del valid[bad]
                    meta["cycles"] += 1
                break
            path[key] = len(path)
            parent = valid[key].parent_id
            if not parent or parent == "root":
                break
            key = key[0], parent
        done.update(path)

    children = defaultdict(list)
    for sp in valid.values():
        if sp.parent_id and sp.parent_id != "root":
            parent = sp.trace_id, sp.parent_id
            if parent in valid:
                children[parent].append(sp)
            else:
                meta["orphan_parents"] += 1
    meta["spans_indexed"] = len(valid)
    meta["traces_indexed"] = len({tid for tid, _ in valid})
    svc, edges, ops = defaultdict(Counter), defaultdict(Counter), Counter()
    samples = defaultdict(list)

    def observe(row, metric, priority, value):
        row[metric + "_n"] += 1
        samples[id(row), metric].append((priority, value))

    for key, sp in valid.items():
        row = svc[sp.service]
        row["count"] += 1
        row["err"] += int(sp.is_error)
        if sp.operation:
            ops[f"{sp.service}|{sp.operation[:80]}"] += 1
        priority = _priority(key)
        observe(row, "tot", priority, sp.duration_us)
        if meta["dropped_overflow"]:
            continue
        kids = children[key]
        # Only subtract synchronous, nested intervals in a common clock domain.
        if all(sp.clock_id and k.clock_id == sp.clock_id and not k.asynchronous
               and sp.start_ns <= k.start_ns <= k.end_ns <= sp.end_ns for k in kids):
            union = _merged_union_us([(k.start_ns, k.end_ns) for k in kids])
            if union <= sp.duration_us:
                observe(row, "self", priority, sp.duration_us - union)
        for ch in kids:
            if ch.service == sp.service:
                continue
            edge = edges[f"{sp.service}->{ch.service}"]
            edge["count"] += 1
            edge["err"] += int(ch.is_error or sp.is_error)
            if len(kids) != 1 or ch.asynchronous or ch.duration_us > sp.duration_us:
                continue
            paired = (sp.kind, ch.kind) == ("client", "server")
            if (sp.kind or ch.kind) and not paired:
                continue
            edge["rpc_pairs"] += int(paired)
            observe(edge, "rtt", priority, sp.duration_us - ch.duration_us)
            req = (ch.start_ns - sp.start_ns) / 1000
            resp = (sp.end_ns - ch.end_ns) / 1000
            if min(req, resp) < -CLOCK_SKEW_TOLERANCE_US:
                edge["skew_events"] += 1
            if sp.clock_id and sp.clock_id == ch.clock_id and min(req, resp) >= 0:
                observe(edge, "req", priority, req)
                observe(edge, "resp", priority, resp)

    def finish(group, measures):
        output = {}
        for k, row in group.items():
            for name in measures:
                values = samples[id(row), name]
                row[name + "_n"] = len(values)
                row[name + "_sum"] = math.fsum(v for _, v in values)
                row[name + "_sample"] = values
            output[k] = _pool([row], measures, max_samples_per_key)
        return output

    meta["clock_skew_edges"] = sum(bool(edge["skew_events"]) for edge in edges.values())
    meta["self_unavailable"] = len(valid) - sum(r["self_n"] for r in svc.values())
    meta["sample_limit"] = max_samples_per_key
    return {"svc": finish(svc, ("self", "tot")), "edges": finish(edges, ("rtt", "req", "resp")),
            "op_cnt": dict(ops), "meta": dict(meta)}


def merge_span_summaries(items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Merge disjoint windows. Trace occurrences across windows are not unique trace IDs."""
    limit = min((it["meta"].get("sample_limit", 256) for it in items if it.get("meta")), default=256)
    out = {}
    for group, measures in (("svc", ("self", "tot")), ("edges", ("rtt", "req", "resp"))):
        grouped = defaultdict(list)
        for it in items:
            for name, row in it.get(group, {}).items():
                grouped[name].append(row)
        out[group] = {k: _pool(rs, measures, limit) for k, rs in grouped.items()}
    ops, meta = Counter(), Counter()
    for it in items:
        ops.update(it.get("op_cnt", {}))
        meta.update(it.get("meta", {}))
    meta["sample_limit"] = limit
    meta["trace_window_occurrences"] += meta.pop("traces_indexed", 0)
    meta["clock_skew_edges"] = sum(bool(e["skew_events"]) for e in out["edges"].values())
    meta["legacy_windows"] += sum("sample_limit" not in it.get("meta", {}) for it in items)
    return {**out, "op_cnt": dict(ops), "meta": dict(meta)}


def score_trace_decomposition(
    base: Mapping[str, Any],
    inc: Mapping[str, Any],
    *,
    n_base_windows: int = 1,
    n_inc_windows: int = 1,
) -> dict[str, Any]:
    """Rank duration residuals, local observations, and operation mix changes."""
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
            bm, im = bs.get("self_mean"), is_.get("self_mean")
            bp, ip = bs.get("self_p90"), is_.get("self_p90")
            if min(bs.get("self_n", bc), is_.get("self_n", ic)) >= 2 and bm is not None and im is not None:
                mean_j = math.log1p(max(0.0, (im - bm) / max(bm, 500.0)))
                p90_j = (math.log1p(max(0.0, (ip - bp) / max(bp, 1000.0)))
                         if bp is not None and ip is not None else mean_j)
                self_scores[s] = round(0.65 * mean_j + 0.35 * p90_j, 4)

            btm = float(bs.get("tot_mean", 0.0))
            itm = float(is_.get("tot_mean", 0.0))
            tot_scores[s] = round(math.log1p(max(0.0, (itm - btm) / max(btm, 500.0))), 4)

            ber = float(bs.get("err", 0.0)) / bc
            ier = float(is_.get("err", 0.0)) / ic
            err_scores[s] = round(max(0.0, ier - ber) * 5.0, 4)
        else:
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

    # Duration residual jumps + skew tracking.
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
        bp, ip = be.get("rtt_p90"), ie.get("rtt_p90")
        # Relative + absolute RTT jump (requires real millisecond shift, not sub-ms jitter!).
        delta_ms = max(0.0, (im - bm) / 1000.0)
        mean_j = math.log1p(max(0.0, (im - bm) / max(bm, 1000.0)))
        p90_j = math.log1p(max(0.0, (ip - bp) / max(bp, 2000.0))) if bp is not None and ip is not None else mean_j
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
            "mechanism_ambiguous": True,
            "measurement": "duration_residual",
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
        "causal_certifications": [],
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
