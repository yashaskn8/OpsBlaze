"""Research-only observed request-spectrum set diagnosis.

The inference input is actual normal and incident span rows, plus observed
candidate roster. No injection ID, truth, oracle topology or root count is
accepted. Set proposals and propagation receipts remain hypotheses.
"""
from __future__ import annotations

import itertools
import math
import time
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from statistics import median

from backend.evaluation.observed_spans import observe_spans, overlap_us

MIN_REFERENCE = 20
BLOCK_SECONDS = 5
MAX_ROOTS = 3
MAX_SEARCH_CANDIDATES = 12
ROOT_PENALTY = .12
MIN_EXCLUSIVE_GAIN = .05
AMBIGUITY_MARGIN = .02
MIN_SUPPORT_BLOCKS = 2


@dataclass(frozen=True)
class RequestEvidence:
    endpoint: tuple[str, str]
    block: int
    abnormal: bool
    services: frozenset[str]
    local: frozenset[str]
    paths_by_service: dict[str, frozenset[tuple[str, str]]]


def latency_limit(values):
    if len(values) < MIN_REFERENCE:
        return None
    values = sorted(values)
    center = median(values)
    mad = median(abs(x-center) for x in values)
    scale = max(1.4826 * mad, center * .05, 1.0)
    return max(values[math.ceil(.95 * len(values))-1], center + 3.5 * scale)


def graph_context(obs):
    """One explicit root per request; never repair missing or ambiguous parentage."""
    roots = defaultdict(list)
    children = defaultdict(list)
    count = Counter()
    for key, span in obs.spans.items():
        tid, _ = key
        count[tid] += 1
        if span[1] is None:
            roots[tid].append(key)
        else:
            pkey = (tid, span[1])
            if pkey in obs.spans:
                left, right = overlap_us(obs.spans[pkey], span[3], span[4])
                # This spectrum is synchronous. Declared async/skewed links
                # remain observations, but cannot supply request-family support.
                if right > left:
                    children[pkey].append(key)
    valid = {tid: arr[0] for tid, arr in roots.items() if len(arr) == 1}
    return valid, children, count


def reachable(root, children):
    found = {root}
    queue = deque([root])
    while queue:
        for child in children.get(queue.popleft(), ()):
            if child not in found:
                found.add(child)
                queue.append(child)
    return found


def reference_limits(obs, valid, children):
    # Earlier two thirds of normal requests only; later normal requests are
    # reserved for a diagnostic symptom false-referral receipt.
    ordered = sorted(valid.values(), key=lambda key: (obs.spans[key][3], key))
    split = 2 * len(ordered) // 3
    total = defaultdict(list)
    exclusive = defaultdict(list)
    for root in ordered[:split]:
        # One normal request contributes at most one per-operation maximum.
        # Repeated instrumentation within a request cannot manufacture support.
        per_total = defaultdict(float)
        per_own = defaultdict(float)
        for key in reachable(root, children):
            svc, _, op, _, duration, _ = obs.spans[key]
            per_total[svc, op] = max(per_total[svc, op], duration)
            per_own[svc, op] = max(per_own[svc, op], duration-obs.child_wall_us.get(key, 0.0))
        for key, value in per_total.items():
            total[key].append(value)
        for key, value in per_own.items():
            exclusive[key].append(value)
    return ({key: q for key, arr in total.items() if (q := latency_limit(arr)) is not None},
            {key: q for key, arr in exclusive.items() if (q := latency_limit(arr)) is not None},
            ordered[split:])


def observed_status(span, limits):
    duration = span[4]
    limit = limits.get((span[0], span[2]))
    if span[5] is True or (limit is not None and duration > limit):
        return True
    if span[5] is False or limit is not None:
        return False  # no observed tested symptom, not proof of health
    return None


def request_evidence(obs, roots, children, total_limits, self_limits, candidates):
    records = []
    unknown = 0
    partial = 0
    for root in roots:
        root_span = obs.spans[root]
        signal = observed_status(root_span, total_limits)
        if signal is None:
            unknown += 1
            continue
        connected = reachable(root, children)
        services = frozenset(obs.spans[key][0] for key in connected if obs.spans[key][0] in candidates)
        status = {key: observed_status(obs.spans[key], total_limits) for key in connected}
        local = set()
        paths = defaultdict(set)
        for key in connected:
            span = obs.spans[key]
            svc = span[0]
            if svc not in candidates:
                continue
            # Exclusive time is bounded by observed children, not proof of complete instrumentation.
            local_limit = self_limits.get((svc, span[2]))
            exclusive = max(0.0, span[4] - obs.child_wall_us.get(key, 0.0))
            direct = (span[5] is True and key not in obs.overlapping_failed_child)
            if direct or (local_limit is not None and exclusive > local_limit):
                local.add(svc)
                if not signal:
                    continue
                current = key
                visited = {current}
                while obs.spans[current][1]:
                    child = obs.spans[current]
                    pkey = (current[0], child[1])
                    if pkey not in connected or pkey in visited:
                        break
                    parent = obs.spans[pkey]
                    left, right = overlap_us(parent, child[3], child[4])
                    # Path continuity requires independently observed symptom at
                    # each ancestor and temporal overlap. Unknown is not failure.
                    if right <= left or status[pkey] is not True:
                        partial += 1
                        break
                    if parent[0] != child[0]:
                        paths[svc].add((child[0], parent[0]))
                    current = pkey
                    visited.add(current)
        records.append(RequestEvidence((root_span[0], root_span[2]),
                                       int(root_span[3] // BLOCK_SECONDS), bool(signal),
                                       services, frozenset(local),
                                       {svc: frozenset(arr) for svc, arr in paths.items()}))
    return records, unknown, partial


def select_sets(records, candidates):
    """Matched within-endpoint spectrum with equal temporal-block weights.

    Joint OR coverage optimizes discrimination, not causal proof. Complexity
    penalty discourages explaining all affected services as independent roots.
    """
    build_started = time.process_time()
    bits = {s: 0 for s in candidates}
    witness = {s: 0 for s in candidates}
    positive_blocks = defaultdict(set)
    local_blocks = defaultdict(set)
    masks = defaultdict(lambda: defaultdict(int))
    for i, rec in enumerate(records):
        mask = 1 << i
        masks[rec.endpoint][(rec.block, rec.abnormal)] |= mask
        for s in rec.services:
            if s in bits:
                bits[s] |= mask
                if rec.abnormal:
                    positive_blocks[s].add((rec.endpoint, rec.block))
        for s in rec.local:
            if s in witness:
                witness[s] |= mask
                if rec.abnormal:
                    local_blocks[s].add((rec.endpoint, rec.block))
    comparable = []
    comparable_keys = set()
    comparable_mask = 0
    for endpoint, by_block in sorted(masks.items()):
        pos = [mask for (_, label), mask in by_block.items() if label]
        neg = [mask for (_, label), mask in by_block.items() if not label]
        if pos and neg:
            comparable.append((pos, neg))
            comparable_keys.add(endpoint)
            for mask in itertools.chain(pos, neg):
                comparable_mask |= mask
    # Only the endpoint strata actually used by the contrast can supply support.
    for s in candidates:
        positive_blocks[s] = {b for b in positive_blocks[s] if b[0] in comparable_keys}
        local_blocks[s] = {b for b in local_blocks[s] if b[0] in comparable_keys}
    denominators = [( [(m, m.bit_count()) for m in pos], [(m, m.bit_count()) for m in neg] )
                    for pos, neg in comparable]

    def fractions(mask):
        if not denominators:
            return 0.0, 0.0
        positive, negative = 0.0, 0.0
        for pos, neg in denominators:
            positive += sum((m & mask).bit_count() / n for m, n in pos) / len(pos)
            negative += sum((m & mask).bit_count() / n for m, n in neg) / len(neg)
        return positive / len(denominators), negative / len(denominators)

    def support(s):
        local_pos, local_neg = fractions(witness[s])
        return max(0.0, local_pos-local_neg)

    contrasts = {s: fractions(bits[s]) for s in candidates}
    local_strength = {s: support(s) for s in candidates}
    scores = {s: contrasts[s][0] - contrasts[s][1] for s in candidates}
    ranking = sorted(candidates, key=lambda s: (-scores[s], -local_strength[s], s))
    supported = [s for s in ranking if scores[s] >= .15 and len(positive_blocks[s]) >= MIN_SUPPORT_BLOCKS]
    # A tied singleton with observationally equivalent exposure is not a definitive answer.
    top = supported[0] if supported else None
    singleton_ambiguous = top is not None and any(
        (bits[top] & comparable_mask) == (bits[s] & comparable_mask)
        and (witness[top] & comparable_mask) == (witness[s] & comparable_mask)
        for s in supported[1:])
    independent = supported[:MAX_ROOTS]
    independent_overflow = len(supported) > MAX_ROOTS
    local_rank = sorted(candidates, key=lambda s: (-local_strength[s], -len(local_blocks[s]), s))
    local_roots = [s for s in local_rank if local_strength[s] >= .15
                   and len(local_blocks[s]) >= MIN_SUPPORT_BLOCKS]
    if len(local_roots) > MAX_ROOTS:
        local_roots = []

    # Fixed beam size; no oracle root count. Compare cardinalities from one to
    # three. Each selected service must cover unique observed positive evidence.
    all_eligible = [s for s in ranking if scores[s] > 0 and len(positive_blocks[s]) >= MIN_SUPPORT_BLOCKS]
    eligible = all_eligible[:MAX_SEARCH_CANDIDATES]
    build_cpu = time.process_time()-build_started
    joint_started = time.process_time()
    hypotheses = []
    for k in range(1, min(MAX_ROOTS, len(eligible))+1):
        for members in itertools.combinations(eligible, k):
            total_mask = 0
            for s in members:
                total_mask |= bits[s]
            gain_pos, gain_neg = fractions(total_mask)
            if k > 1:
                marginal = []
                for s in members:
                    others = 0
                    for o in members:
                        if o != s:
                            others |= bits[o]
                    marginal.append(fractions(bits[s] & ~others)[0])
                if min(marginal) < MIN_EXCLUSIVE_GAIN:
                    continue
            score = gain_pos-gain_neg - ROOT_PENALTY*k + .08*sum(local_strength[s] for s in members)
            if score > 0:
                hypotheses.append((score, tuple(sorted(members)), gain_pos, gain_neg))
    hypotheses.sort(key=lambda x: (-x[0], len(x[1]), x[1]))
    best = hypotheses[0] if hypotheses else None
    near = [h for h in hypotheses if best and best[0] - h[0] <= AMBIGUITY_MARGIN]
    equivalent_outside_beam = best is not None and any(
        (bits[a] & comparable_mask) == (bits[b] & comparable_mask)
        and (witness[a] & comparable_mask) == (witness[b] & comparable_mask)
        for a in best[1] for b in all_eligible[MAX_SEARCH_CANDIDATES:])
    ambiguous = len(near) > 1 or equivalent_outside_beam
    # Emit competing alternatives, not an invented complete set when ambiguous.
    selected = list(best[1]) if best and not ambiguous else []
    joint_rank = sorted(candidates, key=lambda s: (s not in selected, -scores[s], -local_strength[s], s))

    joint_cpu = time.process_time()-joint_started
    def attach(roots, rank, abstain):
        counts = Counter()
        for rec in records:
            if not rec.abnormal:
                continue
            unique_edges = set()
            for root in roots:
                unique_edges.update(rec.paths_by_service.get(root, ()))
            counts.update(unique_edges)
        # One request is one witness even if repeated spans cite the same edge.
        edges = sorted(e for e, count in counts.items() if count >= 2)
        nodes = sorted(set(roots) | {node for edge in edges for node in edge})
        return {"ranking": rank, "abstain": abstain, "roots": roots,
                "plausible_edges": edges, "plausible_nodes": nodes,
                "path_witness_count": sum(counts[e] for e in edges),
                "weak_path_edges": sum(count == 1 for count in counts.values())}

    return {
        "spectrum_single": attach([top] if top and not singleton_ambiguous else [],ranking,
                                  top is None or singleton_ambiguous),
        "independent_set": attach(independent if not independent_overflow else [], ranking,
                                  not independent or independent_overflow),
        "local_witness_set": attach(local_roots,local_rank,not local_roots),
        "joint_or_set": attach(selected,joint_rank,not selected) | {
            "ambiguous": ambiguous, "close_hypothesis_count": len(near),
            "alternatives": [{"roots": list(h[1]), "objective": round(h[0],6),
                              "positive_coverage": round(h[2],6),"negative_coverage": round(h[3],6)}
                             for h in near[:8]],
        },
        "diagnostic": {"comparable_endpoints": len(comparable), "eligible_singletons": len(supported),
                       "joint_candidates": len(eligible), "joint_candidates_before_cap": len(all_eligible),
                       "equivalent_outside_beam": equivalent_outside_beam,
                       "noncomparable_endpoints": len(masks)-len(comparable),
                       "joint_hypotheses": len(hypotheses),
                       "observationally_tied_singleton": singleton_ambiguous,
                       "independent_root_budget_overflow": independent_overflow,
                       "trace_spectrum_shared_cpu_s": build_cpu,
                       "joint_search_cpu_s": joint_cpu},
    }


def infer(normal_rows, incident_rows, candidates):
    started = time.process_time()
    normal = observe_spans(normal_rows)
    incident = observe_spans(incident_rows)
    ref_roots, ref_children, ref_trace_counts = graph_context(normal)
    inc_roots, inc_children, inc_trace_counts = graph_context(incident)
    total, own, calibration_roots = reference_limits(normal, ref_roots, ref_children)
    normal_control, ctrl_unknown, _ = request_evidence(
        normal, calibration_roots, ref_children, total, own, set(candidates))
    evidence, unknown, stopped = request_evidence(
        incident, sorted(inc_roots.values()), inc_children, total, own, set(candidates))
    extract_cpu = time.process_time()-started
    out = select_sets(evidence, candidates)
    out["diagnostic"].update({
        "normal_spans": normal.counts, "incident_spans": incident.counts,
        "normal_total_traces": len(ref_trace_counts), "incident_total_traces": len(inc_trace_counts),
        "incident_explicit_unique_roots": len(inc_roots),
        "incident_no_unique_explicit_root": len(inc_trace_counts)-len(inc_roots),
        "normal_control_classified": len(normal_control),
        "normal_control_symptomatic": sum(r.abnormal for r in normal_control),
        "normal_control_unknown": ctrl_unknown,
        "incident_classified": len(evidence), "incident_unknown_symptoms": unknown,
        "incident_symptomatic": sum(r.abnormal for r in evidence),
        "stopped_missing_or_contradictory_path_receipts": stopped,
        "reference_total_keys": len(total),"reference_exclusive_keys": len(own),
        "trace_extraction_cpu_s": extract_cpu,
        "cpu_s": time.process_time()-started,
    })
    return out
