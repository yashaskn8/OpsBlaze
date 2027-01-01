"""Read-only low-observability localization hypotheses for offline evaluation.

Peer scoring pools baseline scale floors and suppresses common changes.
Edge scoring contrasts each caller's outgoing latency and error shifts.
Route profiling fits a nonnegative single-source delay on supplied paths.
Fusion normalizes scores by their maxima and preserves near ties. The
weights are heuristic. Scores do not certify a cause or estimate a
calibrated probability, even when the competing set has a single member.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np


@dataclass(frozen=True)
class LowObsRCAResult:
    ranking: tuple[str, ...]
    scores: dict[str, float]
    peer_peak_scores: dict[str, float]
    exclusivity_scores: dict[str, float]
    tomography_scores: dict[str, float]
    ambiguous_top_set: tuple[str, ...]
    evidence_provenance: dict[
        str, str
    ]  # entity -> "DIRECT_KPI" | "INFERRED_FROM_CALLER_EDGE" | "COMBINED"

    def to_summary(self) -> dict[str, Any]:
        return {
            "top_entity": self.ranking[0] if self.ranking else None,
            "ranking": list(self.ranking[:10]),
            "ambiguous_top_set": list(self.ambiguous_top_set),
            "top_provenance": self.evidence_provenance.get(self.ranking[0], "UNKNOWN")
            if self.ranking
            else "NONE",
            "scores": {
                k: round(v, 4)
                for k, v in sorted(self.scores.items(), key=lambda kv: (-kv[1], kv[0]))[
                    :10
                ]
            },
        }


def score_peer_scaled_kpis(
    series_windows: dict[tuple[str, str], tuple[Sequence[float], Sequence[float]]],
    *,
    min_pre: int = 3,
    min_post: int = 2,
    floor_q90_frac: float = 0.05,
    floor_sd_frac: float = 0.05,
    floor_med_frac: float = 0.10,
    abs_floor: float = 1e-3,
    use_peak_quantile: float = 0.90,
) -> tuple[dict[str, float], dict[str, float], dict[str, float]]:
    """Return `(peer_pool_peak, peer_excl_log, peer_excl_sum)` per entity across all KPIs.

    `series_windows` maps `(entity_id, kpi_id) -> (pre_values, post_values)`.
    Every calculation is invariant to entity renaming, KPI renaming, and KPI ordering.
    """
    by_kpi: dict[str, list[tuple[str, np.ndarray, np.ndarray]]] = defaultdict(list)
    for (entity, kpi), (pre, post) in series_windows.items():
        pa = np.asarray(pre, dtype=np.float64)
        qa = np.asarray(post, dtype=np.float64)
        pa = pa[np.isfinite(pa)]
        qa = qa[np.isfinite(qa)]
        if pa.size >= min_pre and qa.size >= min_post:
            by_kpi[kpi].append((entity, pa, qa))

    peak_sc: dict[str, float] = defaultdict(float)
    excl_log: dict[str, float] = defaultdict(float)
    excl_sum: dict[str, float] = defaultdict(float)

    for items in by_kpi.values():
        all_pre = np.concatenate([pr for _, pr, _ in items])
        abs_pre = np.abs(all_pre)
        peer_q90 = float(np.quantile(abs_pre, 0.90))
        peer_sd = float(np.std(all_pre))
        peer_med = float(np.median(abs_pre))
        floor_k = max(
            floor_q90_frac * peer_q90,
            floor_sd_frac * peer_sd,
            floor_med_frac * peer_med,
            abs_floor,
        )

        rows_k: list[tuple[str, float]] = []
        for entity, pr, po in items:
            mu = float(np.median(pr))
            mad = float(np.median(np.abs(pr - mu))) * 1.4826
            sd = float(np.std(pr))
            scale = max(sd, mad, floor_k)
            zp = float(np.quantile(np.abs(po - mu), use_peak_quantile)) / scale
            rows_k.append((entity, zp))
        if not rows_k:
            continue

        zp_arr = np.array([x[1] for x in rows_k], dtype=np.float64)
        zpm = float(np.median(zp_arr)) if len(zp_arr) >= 3 else 0.0
        exc = np.maximum(0.0, zp_arr - zpm)
        order_exc = np.sort(exc)[::-1]
        max_exc = float(order_exc[0])
        second_exc = float(order_exc[1]) if len(order_exc) >= 2 else 0.0

        e_med = float(np.median(exc))
        e_mad = float(np.median(np.abs(exc - e_med))) * 1.4826
        e_q75 = float(np.quantile(exc, 0.75))
        e_sc = max(e_mad, 0.5 * e_q75, 0.5)
        is_uni = len(rows_k) >= 2 and max_exc >= 1.5

        for (entity, _zp), v_pk in zip(rows_k, exc.tolist(), strict=True):
            peak_sc[entity] = max(peak_sc[entity], v_pk)
            if is_uni:
                other = second_exc if v_pk == max_exc else max_exc
                uniq = math.log1p(v_pk / (other + 0.5)) * math.log1p(min(v_pk, 50.0))
                excl_log[entity] = max(excl_log[entity], uniq)
                excl_sum[entity] += math.log1p(max(0.0, (v_pk - e_q75) / e_sc))

    return dict(peak_sc), dict(excl_log), dict(excl_sum)


def score_callee_edge_tomography(
    edge_spans: Iterable[tuple[str, str, float, bool, bool]],
    *,
    min_pre: int = 3,
    min_post: int = 2,
) -> dict[str, float]:
    """Infer low-observability callee faults from caller->callee RPC latency and error surges.

    Each tuple in `edge_spans` is `(caller_id, callee_id, duration_ms, is_error, is_post)`.
    Separates callee-specific edge degradation from generic caller slowdown by subtracting
    each caller's median shift across all qualifying outgoing edges when it has two or more.
    """
    pre_d: dict[tuple[str, str], list[float]] = defaultdict(list)
    post_d: dict[tuple[str, str], list[float]] = defaultdict(list)
    pre_e: dict[tuple[str, str], list[float]] = defaultdict(list)
    post_e: dict[tuple[str, str], list[float]] = defaultdict(list)

    for caller, callee, dur, is_err, is_post in edge_spans:
        if not caller or not callee or caller == callee:
            continue
        if not math.isfinite(dur) or dur < 0.0:
            continue
        key = (caller, callee)
        if is_post:
            post_d[key].append(float(dur))
            post_e[key].append(1.0 if is_err else 0.0)
        else:
            pre_d[key].append(float(dur))
            pre_e[key].append(1.0 if is_err else 0.0)

    by_caller: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for key in sorted(set(pre_d) & set(post_d)):
        p_d, q_d = pre_d[key], post_d[key]
        if len(p_d) < min_pre or len(q_d) < min_post:
            continue
        pa = np.asarray(p_d, dtype=np.float64)
        qa = np.asarray(q_d, dtype=np.float64)
        med = float(np.median(pa))
        mad = float(np.median(np.abs(pa - med))) * 1.4826
        scale = max(mad, 0.20 * med, 1.0)
        lat_z = max(
            0.0, (float(np.quantile(qa, 0.85)) - float(np.quantile(pa, 0.85))) / scale
        )
        pe = float(np.mean(pre_e[key])) if pre_e[key] else 0.0
        qe = float(np.mean(post_e[key])) if post_e[key] else 0.0
        err_jump = max(0.0, qe - pe) * 15.0
        sc = math.log1p(min(lat_z + err_jump, 200.0))
        by_caller[key[0]].append((key[1], sc))

    # Subtract caller's median outgoing shift so caller-side slowdowns don't blame innocent callees!
    callee_evidence: dict[str, list[float]] = defaultdict(list)
    for outgoing in by_caller.values():
        base = float(np.median([s for _, s in outgoing])) if len(outgoing) >= 2 else 0.0
        for callee, s in outgoing:
            adj = max(0.0, s - base)
            if adj > 0.0:
                callee_evidence[callee].append(adj)

    # Bound the impact of repeat calls by aggregating each caller once.
    out: dict[str, float] = {}
    for callee, vals in callee_evidence.items():
        out[callee] = float(
            max(vals) + 0.25 * math.log1p(len(vals) - 1) * float(np.median(vals))
        )
    return out


def invert_path_delays(
    incidence: np.ndarray, excess: Sequence[float]
) -> dict[int, float]:
    """Profile a nonnegative single-source effect on observed routes.

    Each column encodes one candidate's traversal counts. The score is the
    fraction of delay energy explained after fitting the unknown magnitude.
    Identical or proportional columns remain observationally tied. A path
    with missing timings must be omitted, never filled in with zero.
    """
    a = np.asarray(incidence, dtype=float)
    y = np.asarray(excess, dtype=float)
    if (
        a.ndim != 2
        or y.shape != (len(a),)
        or not np.isfinite(a).all()
        or not np.isfinite(y).all()
        or np.any(a < 0)
        or np.any(y < 0)
    ):
        raise ValueError("invalid observed path contrasts")
    if not a.size or not np.any(y):
        return {}
    # Scaling before squaring also bounds large but finite counter values.
    a = a / np.maximum(a.max(axis=0), np.finfo(float).tiny)
    y = y / y.max()
    denom = np.sum(a * a, axis=0) * (y @ y)
    supported = np.flatnonzero(denom > 0)
    return {
        int(i): min(1.0, float((a[:, i] @ y) ** 2 / denom[i]))
        for i in supported
        if a[:, i] @ y > 0
    }


def fuse_low_obs_evidence(
    entities: Sequence[str],
    *,
    peer_peak_scores: dict[str, float] | None = None,
    exclusivity_scores: dict[str, float] | None = None,
    tomography_scores: dict[str, float] | None = None,
    w_peak: float = 0.45,
    w_excl: float = 0.35,
    w_tomo: float = 0.20,
    ambiguity_ratio: float = 1.25,
) -> LowObsRCAResult:
    """Weighted score fusion preserving competing explanations and evidence provenance."""
    pk = peer_peak_scores or {}
    ex = exclusivity_scores or {}
    tm = tomography_scores or {}
    if (
        not all(math.isfinite(v) and v >= 0 for v in (w_peak, w_excl, w_tomo))
        or not math.isfinite(ambiguity_ratio)
        or ambiguity_ratio < 1
        or any(not math.isfinite(v) or v < 0 for d in (pk, ex, tm) for v in d.values())
    ):
        raise ValueError("invalid evidence or fusion weight")
    all_ents = sorted(set(entities) | set(pk) | set(ex) | set(tm))
    if not all_ents:
        return LowObsRCAResult((), {}, {}, {}, {}, (), {})

    def _norm(d: dict[str, float]) -> dict[str, float]:
        mx = max((max(0.0, float(d.get(e, 0.0))) for e in all_ents), default=0.0)
        if mx <= 1e-9:
            return {e: 0.0 for e in all_ents}
        return {e: max(0.0, float(d.get(e, 0.0))) / mx for e in all_ents}

    npk = _norm(pk)
    nex = _norm(ex)
    ntm = _norm(tm)
    # Zero weight for absent/flat modalities so they never dilute decisive modalities!
    wp = w_peak if max(npk.values()) > 0.0 else 0.0
    we = w_excl if max(nex.values()) > 0.0 else 0.0
    wt = w_tomo if max(ntm.values()) > 0.0 else 0.0
    ws = wp + we + wt
    if ws <= 1e-9:
        return LowObsRCAResult(
            tuple(all_ents),
            {e: 0.0 for e in all_ents},
            dict(pk),
            dict(ex),
            dict(tm),
            tuple(all_ents),
            {e: "INSUFFICIENT" for e in all_ents},
        )

    fused = {e: (wp * npk[e] + we * nex[e] + wt * ntm[e]) / ws for e in all_ents}
    ranking = tuple(sorted(all_ents, key=lambda e: (-fused[e], e)))
    top_v = fused[ranking[0]]
    amb = tuple(
        e for e in ranking if top_v > 0.0 and fused[e] * ambiguity_ratio >= top_v
    )
    prov: dict[str, str] = {}
    for e in all_ents:
        has_dir = (wp > 0 and pk.get(e, 0.0) > 0.0) or (we > 0 and ex.get(e, 0.0) > 0.0)
        has_tom = wt > 0 and tm.get(e, 0.0) > 0.0
        if has_dir and has_tom:
            prov[e] = "COMBINED"
        elif has_tom:
            prov[e] = "INFERRED_FROM_CALLER_EDGE"
        elif has_dir:
            prov[e] = "DIRECT_KPI"
        else:
            prov[e] = "INSUFFICIENT"
    return LowObsRCAResult(ranking, fused, dict(pk), dict(ex), dict(tm), amb, prov)
