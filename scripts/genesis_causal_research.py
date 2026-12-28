"""Research-only blind causal comparison; no labels, no runtime effects.

Input is JSONL: case_id, candidates, series (column -> [pre, post]),
optional edges (observed caller -> callee), and aligned (true only if certified).
No labels, fault metadata, or propagation annotations are accepted.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import time
from collections import defaultdict, deque
from pathlib import Path

import numpy as np

from backend.evaluation.causal_evidence_contract import resolve_metric_entity, validate_metric_input
from backend.evaluation.causal_rca_engine import CausalEngineConfig, rank_causal_case
from backend.evaluation.rca_research_baselines import baro_repro, circa_repro, microrca_repro

THRESHOLD = 3.5
MAX_PARENTS = 8
THREE_HOPS = 3
MAX_ROOTS = 2
MIN_PRE = 24


def standardizer(values):
    center = float(np.median(values))
    q25, q75 = np.quantile(values, [0.25, 0.75])
    scale = max(float((q75 - q25) / 1.349),
                float(1.4826 * np.median(np.abs(values - center))),
                abs(center) * 0.05, 1e-3)
    return center, scale


def change_evidence(pre, post):
    """Sustained robust distribution shift, plus persistent signed onset."""
    finite_pre = pre[np.isfinite(pre)]
    finite_post = post[np.isfinite(post)]
    if min(len(finite_pre), len(finite_post)) < 5:
        return 0.0, None
    center, scale = standardizer(finite_pre)
    z = (post - center) / scale
    observed = z[np.isfinite(z)]
    score = float(0.65 * abs(np.median(observed)) + 0.35 * np.quantile(np.abs(observed), .85))
    onset = None
    for i in range(len(z) - 2):
        if np.all(z[i:i + 3] >= THRESHOLD) or np.all(z[i:i + 3] <= -THRESHOLD):
            onset = i
            break
    return score, onset


def conditional_series(pre, post, peers):
    """Fit on early pre-history, demand later-normal gain, never fit to incident targets.

    Missing bins remain absent. Use a model only with >=24 paired normal cells,
    at least eight reserved normal cells, and >=80% incident target coverage.
    """
    if len(pre) < MIN_PRE or len(post) < 5 or not peers:
        return None
    split = 2 * len(pre) // 3
    target_pre = np.isfinite(pre)
    target_post = np.isfinite(post)
    if target_pre[:split].sum() < 16 or target_pre[split:].sum() < 8:
        return None
    y_center, y_scale = standardizer(pre[:split][target_pre[:split]])
    y = (pre - y_center) / y_scale
    cols = []
    for name, left, right in peers:
        if len(left) != len(pre) or len(right) != len(post):
            continue
        complete = target_pre & np.isfinite(left)
        present = target_post & np.isfinite(right)
        if complete[:split].sum() < 16 or complete[split:].sum() < 8:
            continue
        if present.sum() < max(5, .8 * target_post.sum()):
            continue
        xc, xs = standardizer(left[:split][complete[:split]])
        x = (left - xc) / xs
        paired = complete[:split]
        x_fit = x[:split][paired] - x[:split][paired].mean()
        target = y[:split][paired] - y[:split][paired].mean()
        denom = np.linalg.norm(x_fit) * np.linalg.norm(target)
        if denom > 1e-9:
            corr = float(abs(np.dot(x_fit, target) / denom))
            cols.append((corr, name, x, (right - xc) / xs))
    cols.sort(key=lambda c: (-c[0], c[1]))
    chosen = []
    complete = target_pre.copy()
    present = target_post.copy()
    for col in cols:
        next_pre = complete & np.isfinite(col[2])
        next_post = present & np.isfinite(col[3])
        if (next_pre[:split].sum() >= max(16, 4 * (len(chosen) + 1))
                and next_pre[split:].sum() >= 8
                and next_post.sum() >= max(5, .8 * target_post.sum())):
            chosen.append(col)
            complete, present = next_pre, next_post
        if len(chosen) >= MAX_PARENTS:
            break
    if not chosen:
        return None

    fit_mask = complete.copy()
    fit_mask[split:] = False
    cal_mask = complete.copy()
    cal_mask[:split] = False
    x = np.column_stack([c[2] for c in chosen])
    xp = np.column_stack([c[3] for c in chosen])
    xmean = x[fit_mask].mean(axis=0)
    ymean = float(y[fit_mask].mean())
    xf = x[fit_mask] - xmean
    target = y[fit_mask] - ymean
    nfit = len(target)
    lhs = xf.T @ xf / nfit + .1 * np.eye(len(chosen))
    rhs = xf.T @ target / nfit
    try:
        weights = np.linalg.solve(lhs, rhs)
    except np.linalg.LinAlgError:
        return None
    residual_pre = y - (ymean + (x - xmean) @ weights)
    naive = np.mean(np.abs(y[cal_mask] - ymean))
    loss = np.mean(np.abs(residual_pre[cal_mask]))
    if naive <= 1e-9 or loss > 0.8 * naive:
        return None
    residual_post = (post - y_center) / y_scale - (ymean + (xp - xmean) @ weights)
    if not np.isfinite(residual_pre[cal_mask]).all() or not np.isfinite(residual_post[present]).all():
        return None
    residual_post[~present] = np.nan
    return residual_pre[cal_mask], residual_post, [c[1] for c in chosen], float(loss / naive)


def observations(candidates, series):
    """No padding, imputation, or synthetic absent telemetry."""
    entities = set(candidates)
    columns = {}
    family_by_service = defaultdict(dict)
    for name, (pre, post) in sorted(series.items()):
        owner = resolve_metric_entity(name, entities)
        if owner is None or min(sum(v is not None for v in pre), sum(v is not None for v in post)) < 5:
            continue
        family = name[len(owner) + 1:] if owner != name else ""
        pair = (np.asarray(pre, dtype=float), np.asarray(post, dtype=float))
        columns[name] = (owner, family, *pair)
        family_by_service[owner][family] = (name, *pair)
    return columns, family_by_service


def score_series(candidates, columns, families, edges, *, conditional=False):
    scores = {s: 0.0 for s in candidates}
    onsets = {}
    strongest = {}
    fit_records = []
    deps = defaultdict(set)
    for caller, callee in edges:
        deps[caller].add(callee)
    for name, (owner, family, pre, post) in columns.items():
        if conditional:
            peers = [families[s][family] for s in sorted(deps[owner])
                     if family in families[s]]
            fitted = conditional_series(pre, post, peers)
            if fitted is not None:
                pre, post, parents, loss_ratio = fitted
                fit_records.append({"channel": name, "parent_channels": parents,
                                    "held_normal_mae_ratio": loss_ratio})
        score, onset = change_evidence(pre, post)
        if score > scores[owner] or owner not in strongest:
            scores[owner] = score
            strongest[owner] = name
        if onset is not None:
            onsets[owner] = min(onsets.get(owner, onset), onset)
    return scores, onsets, strongest, fit_records


def competing_hypotheses(scores, raw_scores, onsets, edges):
    """Bounded plausible hypotheses; not verified causal/propagation claims."""
    affected = {s for s, score in raw_scores.items() if score >= THRESHOLD and s in onsets}
    reverse = defaultdict(list)
    for caller, callee in sorted(edges):
        # No path through a missing or normal observation. Simultaneous bins are unresolved.
        if caller in affected and callee in affected and onsets[callee] <= onsets[caller] + 1:
            reverse[callee].append(caller)

    support = {}
    plausible_edges = {}
    for origin in scores:
        paths = set()
        visited = {origin} if origin in affected else set()
        q = deque([(origin, 0)]) if visited else deque()
        while q:
            node, depth = q.popleft()
            if depth >= THREE_HOPS:
                continue
            for caller in reverse[node]:
                if caller in visited:
                    continue
                visited.add(caller)
                paths.add((node, caller))
                q.append((caller, depth + 1))
        support[origin] = visited
        plausible_edges[origin] = paths

    def local(s):
        return math.log1p(scores[s])

    def cover(nodes):
        # Sum over DISTINCT affected nodes. Saturating strengths limit hub dominance.
        return sum(math.log1p(min(raw_scores[s], 20.0)) for s in nodes)

    denominator = cover(affected)
    # Rank by independent local evidence plus bounded explanatory support.
    hscore = {s: local(s) + cover(support[s]) / max(denominator, 1e-9) for s in scores}
    ranked = sorted(scores, key=lambda s: (-hscore[s], s))
    roots = []
    used = set()
    for s in ranked:
        if scores[s] < THRESHOLD or s not in affected:
            continue
        new = support[s] - used
        if roots and (s in used or cover(new) < .15 * denominator):
            continue
        roots.append(s)
        used |= support[s]
        if len(roots) >= MAX_ROOTS:
            break
    paths = sorted(set().union(*(plausible_edges[r] for r in roots))) if roots else []
    # This selective gate is heuristic and uncalibrated; emit flags separately from full rank.
    margin = (hscore[ranked[0]] - hscore[ranked[1]]) if len(ranked) > 1 else math.inf
    return {"ranking": ranked, "roots": roots, "plausible_edges": paths,
            "plausible_nodes": sorted(used), "abstain": not roots or margin < .1,
            "affected": sorted(affected), "unexplained": sorted(affected - used)}


def compare_case(case):
    if set(case) - {"case_id", "candidates", "series", "edges", "aligned", "trace_v2"}:
        raise ValueError("unexpected case fields: labels and answer-bearing metadata prohibited")
    case_id = case["case_id"]
    candidates = case["candidates"]
    series = case["series"]
    # The native comparator's current interface consumes observed values and cannot
    # represent missing cells. Its actual ranking is reported as such.
    dense = {name: ([v for v in pre if v is not None], [v for v in post if v is not None])
             for name, (pre, post) in series.items()}
    validate_metric_input(candidates, dense)
    if sum(len(pre)+len(post) for pre, post in series.values()) > 1_000_000:
        raise ValueError("aligned input exceeds research point budget")
    if not candidates:
        raise ValueError("empty candidate roster")
    edges = case.get("edges") or []
    if type(case.get("aligned", False)) is not bool or len(edges) > 4096:
        raise ValueError("invalid observed dependency evidence")
    roster = set(candidates)
    if any(len(edge) != 2 or edge[0] not in roster or edge[1] not in roster
           or edge[0] == edge[1] for edge in edges):
        raise ValueError("invalid observed dependency endpoint")
    edges = sorted(set(map(tuple, edges)))
    aligned = case.get("aligned", False)
    start = time.process_time()
    columns, families = observations(candidates, series)
    prep = time.process_time() - start
    methods = {}

    def time_method(name, fn):
        start = time.process_time()
        result = fn()
        if isinstance(result, list):
            result = {"ranking": result, "abstain": None}
        if len(result["ranking"]) != len(roster) or set(result["ranking"]) != roster:
            raise ValueError(f"{name}: invalid candidate ranking")
        result["cpu_s"] = time.process_time() - start
        methods[name] = result

    time_method("robust_max", lambda: baro_repro(candidates, dense))

    def robust_controls():
        return score_series(candidates, columns, families, [])
    start = time.process_time()
    raw_scores, raw_onset, strongest, _ = robust_controls()
    robust_prep = time.process_time() - start
    time_method("earliest", lambda: sorted(candidates,
                key=lambda s: (raw_onset.get(s, math.inf), -raw_scores[s], s)))
    methods["earliest"]["cpu_s"] += robust_prep

    if edges:
        time_method("dependency_pagerank", lambda: microrca_repro(candidates, dense, edges))
        # Existing CIRCA reproduction cannot preserve missing-cell alignment.
        if aligned and all(None not in a and None not in b for a, b in series.values()):
            time_method("circa_repro", lambda: circa_repro(candidates, dense, edges))
    for name, cfg in (("opsblaze_default", CausalEngineConfig()),
                      ("opsblaze_v4", CausalEngineConfig.omega_xi_v4()),
                      ("opsblaze_v5", CausalEngineConfig.omega_xii_v5())):
        def ops(config=cfg):
            out = rank_causal_case(candidates=candidates, series_by_column=dense, config=config)
            return {k: out[k] for k in ("ranking", "abstain", "confidence")}
        time_method(name, ops)
    if case.get("trace_v2"):
        def native_traces():
            out = rank_causal_case(candidates=candidates, series_by_column=dense, trace_v2=case["trace_v2"])
            return {k: out[k] for k in ("ranking", "abstain", "confidence")}
        time_method("opsblaze_default_metrics_traces", native_traces)

    def robust_change():
        return sorted(candidates, key=lambda s: (-raw_scores[s], s))
    time_method("robust_change", robust_change)
    methods["robust_change"]["cpu_s"] += robust_prep

    start = time.process_time()
    conditional_scores, _, conditional_strongest, fits = score_series(
        candidates, columns, families, edges, conditional=aligned and bool(edges))
    conditional_cpu = time.process_time() - start
    time_method("conditional_residual", lambda: sorted(candidates,
                key=lambda s: (-conditional_scores[s], s)))
    methods["conditional_residual"]["cpu_s"] += conditional_cpu

    time_method("competing_hypotheses", lambda: competing_hypotheses(
        conditional_scores, raw_scores, raw_onset, edges if aligned else []))
    methods["competing_hypotheses"]["cpu_s"] += conditional_cpu + robust_prep
    # A fair fixed-top-k comparison is available for all ranks; variable root sets
    # are only supplied by the explanatory method (others have no set decision).
    return {"case_id": case_id, "candidate_roster": candidates, "prep_cpu_s": prep,
            "observed_channels": len(columns), "observed_edges": len(edges),
            "aligned": aligned, "fit_count": len(fits), "conditional_fits": fits,
            "strongest_robust_channels": strongest,
            "strongest_conditional_channels": conditional_strongest,
            "methods": methods, "effect_authorized": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    input_hash = hashlib.sha256()
    seen = set()
    with args.input.open("rb") as stream, args.output.open("x", encoding="utf-8") as out:
        for line in stream:
            input_hash.update(line)
            case = json.loads(line)
            if case["case_id"] in seen:
                raise ValueError("duplicate case ID")
            seen.add(case["case_id"])
            result = compare_case(case)
            out.write(json.dumps(result, sort_keys=True, allow_nan=False) + "\n")
    print(json.dumps({"cases": len(seen), "input_sha256": input_hash.hexdigest(),
                      "prediction_sha256": hashlib.sha256(args.output.read_bytes()).hexdigest()}))


if __name__ == "__main__":
    main()
