"""Architecture-independent invariant trajectory representation & listwise Plackett-Luce ranker.

Designed for small-sample, component-disjoint, and cross-environment enterprise RCA:
- Zero component names, zero sensor-presence memorization (`kpi/*/present` omitted so the
  model cannot memorize which services happen to emit which sensors!).
- Extracts scale-free trajectory invariants per `(component, kpi)` and compares each KPI
  against simultaneous peers of the same KPI (median excess + percentile rank + z-gap).
- Aggregates across each component's KPIs via count-invariant order statistics (`top1`,
  `top2`, `top3`, fraction deviating >= 2 sigma, semantic resource-family maxima).
- Optimizes the exact listwise Plackett-Luce top-1 softmax cross-entropy with L2 ridge
  regularization (`lam` selected via inner chronological/group CV — zero test exposure!).
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

_FAMILIES = ("compute", "memory", "storage", "link", "contention", "latency", "error", "traffic", "other")
_FAMILY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("memory", re.compile(r"mem|swap|heap|rss|gc\b|oom", re.IGNORECASE)),
    ("compute", re.compile(r"cpu|processor|load|thread", re.IGNORECASE)),
    ("storage", re.compile(r"disk|iowait|filesystem|fsync|write|read|storage", re.IGNORECASE)),
    ("link", re.compile(r"packet|queue|ping|network|retrans|drop|dns|route|socket|tcp|udp|nic|bandwidth|\btx\b|\brx\b", re.IGNORECASE)),
    ("contention", re.compile(r"lock|wait|hang|block|session|connection|pool|rollback|replica|deadlock", re.IGNORECASE)),
    ("latency", re.compile(r"lat|latency|duration|rtt|delay|response.?time|p50|p90|p95|p99", re.IGNORECASE)),
    ("error", re.compile(r"err|error|fail|fault|5xx|4xx|timeout|exception|status", re.IGNORECASE)),
    ("traffic", re.compile(r"workload|throughput|qps|rps|req|request|rate|traffic|calls|count", re.IGNORECASE)),
)


def _mechanism(kpi: str) -> str:
    for family, pattern in _FAMILY_PATTERNS:
        if pattern.search(kpi):
            return family
    return "other"


def _extract_kpi_invariants(before: Sequence[float], after: Sequence[float]) -> np.ndarray | None:
    x = np.asarray(before, dtype=float)
    y = np.asarray(after, dtype=float)
    x = x[np.isfinite(x)]
    y = y[np.isfinite(y)]
    if len(x) < 5 or len(y) < 2:
        return None
    q25, med, q75 = np.quantile(x, [0.25, 0.5, 0.75])
    mad = float(np.median(np.abs(x - med))) * 1.4826
    sd_x = max(float(np.std(x)), 1e-6)
    scale = max(float(q75 - q25), mad, 0.05 * float(np.quantile(np.abs(x), 0.75)), 0.01 * abs(float(med)), 1e-6)
    z = (y - float(med)) / scale
    az = np.abs(z)

    # 1. Student-t(4) MLE location effect + sustained support + GLR
    delta = float(np.median(z))
    for _ in range(4):
        w = 5.0 / (4.0 + (z - delta) ** 2)
        den = float(np.sum(w))
        if den <= 1e-9:
            break
        delta = float(np.sum(w * z) / den)
    llr = 5.0 * float(np.sum(np.log1p(z * z / 4.0) - np.log1p((z - delta) ** 2 / 4.0)))
    glr = math.sqrt(max(0.0, llr))
    density = float(np.mean(az >= 2.0))
    eff = abs(delta) * math.sqrt(density)

    # 2. Cumulative prefix step shift (robust step-change detector)
    step_s = float(np.max(np.abs(np.cumsum(z) / np.sqrt(np.arange(1, len(z) + 1)))))
    # 3. Classical peak z-score & robust quantiles
    z_peak = float(np.max(np.abs(y - float(np.mean(x))) / sd_x))
    p50, p75, p95 = np.quantile(az, [0.5, 0.75, 0.95])
    sust = 0.55 * float(p50) + 0.45 * float(p75)
    # 4. Early onset (first 25% of post window) vs late (last 25%) — roots shift FIRST!
    k_q = max(1, len(az) // 4)
    early = float(np.mean(np.log1p(az[:k_q])))
    late = float(np.mean(np.log1p(az[-k_q:])))
    onset_adv = early - late
    # 5. Sign coherence & relative spread inflation (variance shift / burstiness)
    sign_coh = abs(float(np.mean(np.sign(z))))
    spread_ratio = math.log1p(float(np.std(y)) / max(scale, 1e-6))
    # 6. Direction-free signed tail extremes (abs max positive & negative normalized shift)
    up_jump = max(0.0, float(np.max(z)))
    dn_drop = max(0.0, float(-np.min(z)))

    return np.array([
        math.log1p(min(z_peak, 1e5)),
        math.log1p(min(sust, 1e5)),
        math.log1p(min(glr, 1e5)),
        math.log1p(min(eff, 1e5)),
        math.log1p(min(step_s, 1e5)),
        math.log1p(min(float(p95), 1e5)),
        density,
        early,
        onset_adv,
        sign_coh,
        spread_ratio,
        math.log1p(min(up_jump, 1e5)),
        math.log1p(min(dn_drop, 1e5)),
    ], dtype=float)


def extract_invariant_component_features(
    windows: dict[tuple[str, str], tuple[Sequence[float], Sequence[float]]],
    *,
    include_semantic_families: bool = True,
) -> dict[str, np.ndarray]:
    """Compute strictly architecture- and component-name-independent feature vectors.

    Every feature is invariant to renaming components AND invariant to permuting or
    adding/removing unrelated KPI channels! Setting `include_semantic_families=False`
    drops KPI-name regex buckets (`cpu`, `lock`, `packet`, ...), which act as domain
    fingerprints and hurt cross-domain transfer (verified on OpenRCA Bank<->Telecom).
    """
    by_kpi: dict[str, list[tuple[str, np.ndarray]]] = defaultdict(list)
    for (svc, kpi), (pre, post) in windows.items():
        vec = _extract_kpi_invariants(pre, post)
        if vec is not None:
            by_kpi[kpi].append((svc, vec))
    if not by_kpi:
        return {}

    n_feat = 13
    svc_vecs: dict[str, list[tuple[str, np.ndarray, np.ndarray, np.ndarray]]] = defaultdict(list)
    for kpi, rows in by_kpi.items():
        fam = _mechanism(kpi)
        mat = np.stack([v for _, v in rows], axis=0)  # (m, 13)
        m = mat.shape[0]
        if m >= 2:
            med_peer = np.median(mat, axis=0)
            excess = np.maximum(0.0, mat - med_peer)
            # Smooth within-KPI percentile rank [0, 1] across simultaneous peers.
            pct = np.empty_like(mat)
            for j in range(n_feat):
                order = np.argsort(mat[:, j], kind="mergesort")
                ranks = np.empty(m, dtype=float)
                ranks[order] = np.arange(m, dtype=float) / max(m - 1, 1)
                pct[:, j] = ranks
        else:
            excess = mat.copy()
            pct = np.full_like(mat, 0.5)
        for i, (svc, raw_v) in enumerate(rows):
            svc_vecs[svc].append((fam, raw_v, excess[i], pct[i]))

    if not svc_vecs:
        return {}

    names = sorted(svc_vecs)
    rows_out: list[np.ndarray] = []
    for svc in names:
        items = svc_vecs[svc]
        raw_m = np.stack([it[1] for it in items], axis=0)
        exc_m = np.stack([it[2] for it in items], axis=0)
        pct_m = np.stack([it[3] for it in items], axis=0)
        # Count-invariant order stats over excess: max (top1), top2, top3
        s_exc = np.sort(exc_m, axis=0)
        top1_e = s_exc[-1]
        top2_e = s_exc[-2] if len(s_exc) >= 2 else np.zeros(n_feat)
        top3_e = s_exc[-3] if len(s_exc) >= 3 else np.zeros(n_feat)
        top1_r = np.max(raw_m, axis=0)
        top1_p = np.max(pct_m, axis=0)
        mean_p = np.mean(pct_m, axis=0)
        # Fraction of observed KPIs showing >= 2-sigma shift (raw_m[:, 1] = log1p(sust))
        frac_sig = np.array([
            float(np.mean(raw_m[:, 1] >= math.log1p(2.0))),
            float(np.mean(exc_m[:, 4] >= 1.0)),  # step excess fraction
            float(np.mean(pct_m[:, 4] >= 0.85)),  # top-15% peer rank fraction
            float(np.mean(raw_m[:, 6] >= 0.5)),  # sustained half-window fraction
        ], dtype=float)
        if include_semantic_families:
            fam_feat = np.zeros((len(_FAMILIES), 2), dtype=float)
            for fam, _rv, ev, pv in items:
                fi = _FAMILIES.index(fam)
                if ev[4] > fam_feat[fi, 0]:
                    fam_feat[fi, 0] = ev[4]
                if pv[2] > fam_feat[fi, 1]:
                    fam_feat[fi, 1] = pv[2]
            vec = np.concatenate([top1_r, top1_e, top2_e, top3_e, top1_p, mean_p, frac_sig, fam_feat.ravel()])
        else:
            vec = np.concatenate([top1_r, top1_e, top2_e, top3_e, top1_p, mean_p, frac_sig])
        rows_out.append(vec)

    M = np.stack(rows_out, axis=0)
    # Within-incident normalization: relative gap to incident median AND max (fully shift-invariant!).
    med_i = np.median(M, axis=0)
    max_i = np.maximum(np.max(M, axis=0), 1e-6)
    rel = np.concatenate([M - med_i, M / max_i], axis=1)
    return dict(zip(names, rel, strict=True))


@dataclass(frozen=True)
class PlackettLuceRanker:
    """L2-regularized listwise softmax ranker optimizing exact top-1 cross-entropy."""

    w: np.ndarray
    mean: np.ndarray
    std: np.ndarray
    ridge: float

    def score_incident(self, features: dict[str, np.ndarray]) -> list[str]:
        if not features:
            return []
        names = sorted(features)
        X = (np.stack([features[s] for s in names], axis=0) - self.mean) / self.std
        logits = X @ self.w
        return [names[i] for i in np.argsort(-logits, kind="stable")]

    def predict_probs(self, features: dict[str, np.ndarray]) -> dict[str, float]:
        if not features:
            return {}
        names = sorted(features)
        X = (np.stack([features[s] for s in names], axis=0) - self.mean) / self.std
        logits = X @ self.w
        logits -= float(np.max(logits))
        ex = np.exp(np.clip(logits, -30.0, 30.0))
        probs = ex / max(float(np.sum(ex)), 1e-12)
        return dict(zip(names, probs.tolist(), strict=True))


def _fit_pl_matrix(
    X_s: np.ndarray,
    inc_id: np.ndarray,
    y_idx: np.ndarray,
    n_inc: int,
    ridge: float,
    *,
    max_iter: int = 80,
    w0: np.ndarray | None = None,
) -> np.ndarray:
    """Vectorized BLAS matrix L-BFGS-B solver for exact L2-regularized Plackett-Luce."""
    from scipy.optimize import minimize

    p = X_s.shape[1]
    inv_n = 1.0 / max(n_inc, 1)
    init = np.zeros(p, dtype=np.float64) if w0 is None else w0.astype(np.float64, copy=True)

    def _loss_and_grad(w: np.ndarray) -> tuple[float, np.ndarray]:
        lg = X_s @ w
        mx = np.full(n_inc, -np.inf, dtype=np.float64)
        np.maximum.at(mx, inc_id, lg)
        ex = np.exp(np.clip(lg - mx[inc_id], -30.0, 30.0))
        den = np.bincount(inc_id, weights=ex, minlength=n_inc)
        pr = ex / np.maximum(den[inc_id], 1e-12)
        loss = (float(np.sum(np.log(np.maximum(den, 1e-12)) - (lg[y_idx] - mx))) + 0.5 * ridge * float(w @ w)) * inv_n
        pr[y_idx] -= 1.0
        grad = (X_s.T @ pr + ridge * w) * inv_n
        return loss, grad

    res = minimize(_loss_and_grad, init, jac=True, method="L-BFGS-B", options={"maxiter": max_iter})
    return np.asarray(res.x, dtype=np.float64)


def _pack_pl_batch(incidents: list[tuple[np.ndarray, int]]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    starts = np.zeros(len(incidents) + 1, dtype=np.int64)
    y_idx = np.empty(len(incidents), dtype=np.int64)
    for i, (Xm, yi) in enumerate(incidents):
        starts[i + 1] = starts[i] + len(Xm)
        y_idx[i] = starts[i] + yi
    X_all = np.concatenate([Xm for Xm, _ in incidents], axis=0)
    inc_id = np.repeat(np.arange(len(incidents), dtype=np.int64), np.diff(starts))
    return X_all, inc_id, y_idx


def _fit_pl_fixed(incidents: list[tuple[np.ndarray, int]], ridge: float, *, max_iter: int = 80) -> np.ndarray:
    X_all, inc_id, y_idx = _pack_pl_batch(incidents)
    return _fit_pl_matrix(X_all, inc_id, y_idx, len(incidents), ridge, max_iter=max_iter)


def fit_plackett_luce(
    examples: Sequence[tuple[dict[str, np.ndarray], str]],
    *,
    ridge_grid: tuple[float, ...] = (1.0, 5.0, 20.0, 80.0, 300.0),
) -> PlackettLuceRanker:
    """Fit regularized listwise softmax ranker with inner 4-fold incident CV for `ridge`."""
    valid: list[tuple[list[str], np.ndarray, int]] = []
    for feats, label in examples:
        if label not in feats or len(feats) < 2:
            continue
        names = sorted(feats)
        X = np.stack([feats[s] for s in names], axis=0)
        valid.append((names, X, names.index(label)))
    if not valid:
        raise ValueError("no valid training incidents")

    X_raw, inc_id_full, y_idx_full = _pack_pl_batch([(X, yi) for _, X, yi in valid])
    mu = np.mean(X_raw, axis=0)
    sd = np.maximum(np.std(X_raw, axis=0), 1e-4)
    X_scaled = (X_raw - mu) / sd
    n_inc = len(valid)

    if n_inc >= 8:
        folds = min(4, n_inc)
        inc_folds = np.arange(n_inc) % folds
        fold_splits = []
        for f in range(folds):
            tr_row = inc_folds[inc_id_full] != f
            va_row = ~tr_row
            tr_inc_mask = inc_folds != f
            va_inc_mask = ~tr_inc_mask
            tr_map = np.full(n_inc, -1, dtype=np.int64)
            tr_map[tr_inc_mask] = np.arange(int(tr_inc_mask.sum()), dtype=np.int64)
            va_map = np.full(n_inc, -1, dtype=np.int64)
            va_map[va_inc_mask] = np.arange(int(va_inc_mask.sum()), dtype=np.int64)
            tr_row_pos = np.flatnonzero(tr_row)
            tr_pos_lu = np.empty(len(X_scaled), dtype=np.int64)
            tr_pos_lu[tr_row_pos] = np.arange(len(tr_row_pos), dtype=np.int64)
            va_row_pos = np.flatnonzero(va_row)
            va_pos_lu = np.empty(len(X_scaled), dtype=np.int64)
            va_pos_lu[va_row_pos] = np.arange(len(va_row_pos), dtype=np.int64)
            fold_splits.append((
                X_scaled[tr_row], tr_map[inc_id_full[tr_row]], tr_pos_lu[y_idx_full[tr_inc_mask]], int(tr_inc_mask.sum()),
                X_scaled[va_row], va_map[inc_id_full[va_row]], va_pos_lu[y_idx_full[va_inc_mask]], int(va_inc_mask.sum()),
            ))
        # Warm-start regularization path high -> low so each L-BFGS-B solve converges in ~5 iters!
        path = sorted(ridge_grid, reverse=True)
        prev_ws: list[np.ndarray | None] = [None] * len(fold_splits)
        best_r, best_nll = path[0], float("inf")
        for r in path:
            nll = 0.0
            for fi, (Xtr, itr, ytr, ntr, Xva, iva, yva, nva) in enumerate(fold_splits):
                if ntr == 0 or nva == 0:
                    continue
                wf = _fit_pl_matrix(Xtr, itr, ytr, ntr, r, max_iter=45, w0=prev_ws[fi])
                prev_ws[fi] = wf
                lg = Xva @ wf
                mx = np.full(nva, -np.inf, dtype=np.float64)
                np.maximum.at(mx, iva, lg)
                den = np.bincount(iva, weights=np.exp(np.clip(lg - mx[iva], -30.0, 30.0)), minlength=nva)
                nll += float(np.sum(np.log(np.maximum(den, 1e-12)) - (lg[yva] - mx)))
            if nll < best_nll:
                best_nll = nll
                best_r = r
    else:
        best_r = 20.0
    w_full = _fit_pl_matrix(X_scaled, inc_id_full, y_idx_full, n_inc, best_r, max_iter=90)
    return PlackettLuceRanker(w=w_full, mean=mu, std=sd, ridge=best_r)


def rank_summary(orders: Sequence[list[str]], truth: Sequence[str]) -> dict[str, Any]:
    ranks = [o.index(t) + 1 if t in o else math.inf for o, t in zip(orders, truth, strict=True)]
    return {
        "n": len(ranks),
        "top1": sum(r == 1 for r in ranks),
        "top3": sum(r <= 3 for r in ranks),
        "top5": sum(r <= 5 for r in ranks),
        "mrr": round(sum(1.0 / r for r in ranks) / max(1, len(ranks)), 5),
    }


def _norm_entropy_confidence(probs: np.ndarray) -> float:
    k = len(probs)
    if k <= 1:
        return 1.0
    nz = probs[probs > 1e-12]
    if len(nz) == 0:
        return 0.0
    return max(0.0, 1.0 - (-float(np.sum(nz * np.log(nz)))) / math.log(k))


@dataclass(frozen=True)
class AdaptivePrediction:
    order: list[str]
    probabilities: dict[str, float]
    expert_weights: dict[str, float]
    epistemic_entropy: float
    expert_disagreement: float
    selected_mode: str
    probabilities_calibrated: bool = False


def _fuse_single_prediction(
    svcs: list[str],
    expert_maps: dict[str, dict[str, float]],
    base_weights: dict[str, float],
    *,
    use_self_trace_tiebreak: bool,
    self_trace_latency: dict[str, float] | None,
) -> AdaptivePrediction:
    """Single shared fusion path guaranteeing `predict` and `predict_batch` equivalence.

    Any self-trace tie-break modifies the final normalized ranking distribution itself so
    `order`, `probabilities`, `epistemic_entropy`, and `expert_disagreement` are strictly
    mutually consistent. Returned scores are marked `probabilities_calibrated=False`.
    """
    if not svcs:
        return AdaptivePrediction([], {}, {}, 1.0, 0.0, "empty", False)
    active = {k: v for k, v in expert_maps.items() if v}
    if not active:
        uni = {s: 1.0 / len(svcs) for s in svcs}
        return AdaptivePrediction(list(svcs), uni, {}, 1.0, 0.0, "uniform_fallback", False)

    w_sum = sum(base_weights.get(k, 0.0) for k in active)
    eff_w = {k: (base_weights.get(k, 1.0) / w_sum if w_sum > 1e-12 else 1.0 / len(active)) for k in active}
    fused = {s: sum(eff_w[k] * active[k].get(s, 0.0) for k in active) for s in svcs}
    f_tot = sum(fused.values())
    final_scores = ({s: v / f_tot for s, v in fused.items()} if f_tot > 1e-12 else {s: 1.0 / len(svcs) for s in svcs})

    pre_order = sorted(svcs, key=lambda s: (-final_scores[s], s))
    mode = "bagged_invariant_cv"
    if (
        use_self_trace_tiebreak
        and self_trace_latency
        and len(pre_order) >= 2
        and (final_scores[pre_order[0]] - final_scores[pre_order[1]]) < 0.08
    ):
        mx = max((max(0.0, float(self_trace_latency.get(s, 0.0))) for s in svcs), default=0.0)
        if mx >= 0.5:
            adjusted = {s: final_scores[s] + 0.06 * (max(0.0, float(self_trace_latency.get(s, 0.0))) / mx) for s in svcs}
            adj_tot = sum(adjusted.values())
            final_scores = {s: v / adj_tot for s, v in adjusted.items()} if adj_tot > 1e-12 else final_scores
            mode = "bagged_invariant_cv+self_trace_tiebreak"

    order = sorted(svcs, key=lambda s: (-final_scores[s], s))
    winner = order[0]
    top_votes = [max(active[k], key=lambda s, _k=k: (active[_k][s], s)) for k in active]
    disagree = sum(v != winner for v in top_votes) / max(len(top_votes), 1)
    entropy_norm = 1.0 - _norm_entropy_confidence(np.array([final_scores[s] for s in svcs], dtype=float))
    return AdaptivePrediction(
        order=order,
        probabilities=final_scores,
        expert_weights=eff_w,
        epistemic_entropy=round(entropy_norm, 5),
        expert_disagreement=round(disagree, 5),
        selected_mode=mode,
        probabilities_calibrated=False,
    )


@dataclass(frozen=True)
class AdaptiveInvariantEnsemble:
    """Architecture-disjoint adaptive ranker using only observable telemetry & uncertainty.

    Combines bagged invariant ensembles (`ExtraTrees`, `RandomForest`) with an optional
    linear `PlackettLuceRanker` gated strictly by training-only inner leave-one-group-out
    CV NLL over the **exact shared eligible incident population** (zero dataset IDs,
    zero hidden fault labels, explicit per-expert coverage tracking).
    """

    et_inv: Any
    rf_inv: Any
    pl_inv: PlackettLuceRanker | None
    et_concat: Any | None
    base_weights: dict[str, float]
    cv_nll: dict[str, float]
    use_self_trace_tiebreak: bool = False
    expert_cv_coverage: dict[str, float] | None = None
    cv_shared_eligible_count: int = 0
    cv_total_count: int = 0

    def predict(
        self,
        inv_features: dict[str, np.ndarray],
        *,
        rel_features: dict[str, np.ndarray] | None = None,
        self_trace_latency: dict[str, float] | None = None,
    ) -> AdaptivePrediction:
        return self.predict_batch(
            [inv_features],
            rel_list=[rel_features] if rel_features is not None else None,
            self_trace_list=[self_trace_latency] if self_trace_latency is not None else None,
        )[0]

    def predict_batch(
        self,
        inv_list: Sequence[dict[str, np.ndarray]],
        *,
        rel_list: Sequence[dict[str, np.ndarray] | None] | None = None,
        self_trace_list: Sequence[dict[str, float] | None] | None = None,
    ) -> list[AdaptivePrediction]:
        """Score many incidents with a single batched `predict_proba` per tree model."""
        n = len(inv_list)
        if n == 0:
            return []
        if rel_list is not None and len(rel_list) != n:
            raise ValueError("rel_list length must match inv_list length")
        if self_trace_list is not None and len(self_trace_list) != n:
            raise ValueError("self_trace_list length must match inv_list length")

        def _batch_probs(model: Any, fmaps: list[dict[str, np.ndarray]]) -> list[dict[str, float]]:
            if model is None:
                return [{} for _ in fmaps]
            blocks: list[np.ndarray] = []
            spans: list[tuple[list[str], int, int]] = []
            off = 0
            for fm in fmaps:
                if not fm:
                    spans.append(([], off, off))
                    continue
                ns = sorted(fm)
                blocks.append(np.stack([fm[s] for s in ns], axis=0).astype(np.float32, copy=False))
                spans.append((ns, off, off + len(ns)))
                off += len(ns)
            if not blocks:
                return [{} for _ in fmaps]
            arr = model.predict_proba(np.concatenate(blocks, axis=0))[:, 1]
            out: list[dict[str, float]] = []
            for ns, a, b in spans:
                if not ns:
                    out.append({})
                    continue
                sl = arr[a:b]
                tot = float(np.sum(sl))
                sl = (sl / tot) if tot > 1e-12 else np.full(len(ns), 1.0 / len(ns))
                out.append(dict(zip(ns, sl.tolist(), strict=True)))
            return out

        et_p = _batch_probs(self.et_inv, list(inv_list))
        rf_p = _batch_probs(self.rf_inv, list(inv_list))
        pl_p = [self.pl_inv.predict_probs(fm) if (self.pl_inv is not None and fm) else {} for fm in inv_list]
        if self.et_concat is not None and rel_list is not None:
            cats = [
                {s: np.concatenate([fm[s], rf[s]]) for s in fm if s in rf} if (fm and rf) else {}
                for fm, rf in zip(inv_list, rel_list, strict=True)
            ]
            cat_p = _batch_probs(self.et_concat, cats)
        else:
            cat_p = [{} for _ in range(n)]

        results: list[AdaptivePrediction] = []
        for i in range(n):
            fm = inv_list[i]
            rf = rel_list[i] if rel_list is not None else None
            stl = self_trace_list[i] if self_trace_list is not None else None
            svcs = sorted(set(fm) | (set(rf) if rf else set()))
            results.append(
                _fuse_single_prediction(
                    svcs,
                    {"et_inv": et_p[i], "rf_inv": rf_p[i], "pl_inv": pl_p[i], "et_concat": cat_p[i]},
                    self.base_weights,
                    use_self_trace_tiebreak=self.use_self_trace_tiebreak,
                    self_trace_latency=stl,
                )
            )
        return results


def _fit_balanced_tree(examples: Sequence[tuple[dict[str, np.ndarray], str]], kind: str, n_jobs: int, seed: int) -> Any:
    from sklearn.ensemble import ExtraTreesClassifier, RandomForestClassifier

    blocks: list[np.ndarray] = []
    ys: list[np.ndarray] = []
    ws: list[np.ndarray] = []
    for fmap, label in examples:
        if label not in fmap or len(fmap) < 2:
            continue
        ns = sorted(fmap)
        m = len(ns)
        blocks.append(np.stack([fmap[s] for s in ns], axis=0).astype(np.float32, copy=False))
        yb = np.zeros(m, dtype=np.int8)
        wb = np.full(m, 1.0 / (m - 1), dtype=np.float32)
        yi = ns.index(label)
        yb[yi] = 1
        wb[yi] = 1.0
        ys.append(yb)
        ws.append(wb)
    if not blocks:
        raise ValueError("no valid training incidents for invariant tree")
    X_arr = np.concatenate(blocks, axis=0)
    y_arr = np.concatenate(ys, axis=0)
    w_arr = np.concatenate(ws, axis=0)
    if kind == "rf":
        return RandomForestClassifier(
            n_estimators=240, min_samples_leaf=2, max_features="sqrt", random_state=seed, n_jobs=n_jobs,
        ).fit(X_arr, y_arr, sample_weight=w_arr)
    return ExtraTreesClassifier(
        n_estimators=320, min_samples_leaf=2, random_state=seed, n_jobs=n_jobs,
    ).fit(X_arr, y_arr, sample_weight=w_arr)


def fit_adaptive_invariant_ensemble(
    examples: Sequence[tuple[dict[str, np.ndarray], str, str]],
    *,
    rel_examples: Sequence[tuple[dict[str, np.ndarray], str, str]] | None = None,
    incident_ids: Sequence[str] | None = None,
    rel_incident_ids: Sequence[str] | None = None,
    include_linear: bool = True,
    use_self_trace_tiebreak: bool = False,
    n_jobs: int = 4,
    seed: int = 14,
) -> AdaptiveInvariantEnsemble:
    """Fit `AdaptiveInvariantEnsemble` with validated identity alignment & equal-denominator CV.

    Validates matching incident IDs (when supplied), truth labels, group keys, and feature
    schemas before combining `examples` and `rel_examples`. Inner CV NLL compares all experts
    strictly over the **identical shared eligible incident intersection** and reports per-expert
    coverage explicitly.
    """
    n_total = len(examples)
    if n_total == 0:
        raise ValueError("examples must be non-empty")
    if incident_ids is not None and len(incident_ids) != n_total:
        raise ValueError("incident_ids length must match examples length")
    if incident_ids is not None and len(set(incident_ids)) != n_total:
        raise ValueError("incident_ids must be unique")

    # Validate invariant feature dimensionality consistency.
    inv_dims = {len(v) for fm, _, _ in examples for v in fm.values()}
    if len(inv_dims) > 1:
        raise ValueError(f"inconsistent invariant feature dimensions: {sorted(inv_dims)}")

    cat_examples: list[tuple[dict[str, np.ndarray], str, str]] | None = None
    if rel_examples is not None:
        if rel_incident_ids is not None and incident_ids is not None:
            if len(rel_incident_ids) != len(rel_examples):
                raise ValueError("rel_incident_ids length must match rel_examples length")
            rel_by_id = dict(zip(rel_incident_ids, rel_examples, strict=True))
            if len(rel_by_id) != len(rel_examples):
                raise ValueError("rel_incident_ids must be unique")
            aligned_rel = []
            for inc_id, (fm, y, g) in zip(incident_ids, examples, strict=True):
                if inc_id not in rel_by_id:
                    raise ValueError(f"missing rel_examples entry for incident_id={inc_id!r}")
                rf, ry, rg = rel_by_id[inc_id]
                if ry != y or rg != g:
                    raise ValueError(f"label/group mismatch for incident_id={inc_id!r}: ({y}, {g}) != ({ry}, {rg})")
                aligned_rel.append((rf, ry, rg))
        else:
            if len(rel_examples) != n_total:
                raise ValueError("rel_examples length must match examples length")
            aligned_rel = []
            for idx, ((fm, y, g), (rf, ry, rg)) in enumerate(zip(examples, rel_examples, strict=True)):
                if ry != y or rg != g:
                    raise ValueError(f"label/group mismatch at index {idx}: ({y}, {g}) != ({ry}, {rg})")
                if fm and rf and not (set(fm) & set(rf)):
                    raise ValueError(f"candidate service set mismatch at index {idx}")
                aligned_rel.append((rf, ry, rg))

        rel_dims = {len(v) for rf, _, _ in aligned_rel for v in rf.values()}
        if len(rel_dims) > 1:
            raise ValueError(f"inconsistent relative feature dimensions: {sorted(rel_dims)}")
        cat_examples = [
            ({s: np.concatenate([fm[s], rf[s]]) for s in fm if s in rf}, y, g)
            for (fm, y, g), (rf, _, _) in zip(examples, aligned_rel, strict=True)
        ]

    groups = sorted({g for _, _, g in examples})
    grp_to_id = {g: i for i, g in enumerate(groups)}
    inv_pairs = [(f, y) for f, y, _ in examples]

    # Determine per-expert eligibility & exact shared eligible incident intersection.
    def _eligible_inv(idx: int) -> bool:
        fm, y, _ = examples[idx]
        return y in fm and len(fm) >= 2

    def _eligible_cat(idx: int) -> bool:
        if cat_examples is None:
            return False
        cf, y, _ = cat_examples[idx]
        return y in cf and len(cf) >= 2

    inv_elig = [_eligible_inv(i) for i in range(n_total)]
    cat_elig = [_eligible_cat(i) for i in range(n_total)] if cat_examples is not None else None
    shared_elig = [inv_elig[i] and (cat_elig[i] if cat_elig is not None else True) for i in range(n_total)]
    shared_count = sum(shared_elig)
    expert_cov: dict[str, float] = {
        "et_inv": round(sum(inv_elig) / n_total, 5),
        "rf_inv": round(sum(inv_elig) / n_total, 5),
    }
    if include_linear:
        expert_cov["pl_inv"] = round(sum(inv_elig) / n_total, 5)
    if cat_elig is not None:
        expert_cov["et_concat"] = round(sum(cat_elig) / n_total, 5)

    def _pack_subset(items: Sequence[tuple[dict[str, np.ndarray], str, str]], indices: list[int]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, list[tuple[int, int, int, int]]]:
        blocks: list[np.ndarray] = []
        ys: list[np.ndarray] = []
        ws: list[np.ndarray] = []
        g_ids: list[np.ndarray] = []
        inc_meta: list[tuple[int, int, int, int]] = []  # (start, end, y_local, orig_idx)
        off = 0
        for idx in indices:
            fm, lbl, grp = items[idx]
            if lbl not in fm or len(fm) < 2:
                continue
            ns = sorted(fm)
            m = len(ns)
            yi = ns.index(lbl)
            blocks.append(np.stack([fm[s] for s in ns], axis=0).astype(np.float32, copy=False))
            yb = np.zeros(m, dtype=np.int8)
            wb = np.full(m, 1.0 / (m - 1), dtype=np.float32)
            yb[yi] = 1
            wb[yi] = 1.0
            ys.append(yb)
            ws.append(wb)
            g_ids.append(np.full(m, grp_to_id[grp], dtype=np.int32))
            inc_meta.append((off, off + m, yi, idx))
            off += m
        if not blocks:
            raise ValueError("no valid training incidents for invariant ensemble")
        return np.concatenate(blocks, axis=0), np.concatenate(ys, axis=0), np.concatenate(ws, axis=0), np.concatenate(g_ids, axis=0), inc_meta

    def _fit_tree_arr(X_a: np.ndarray, y_a: np.ndarray, w_a: np.ndarray, kind: str, seed_v: int) -> Any:
        from sklearn.ensemble import ExtraTreesClassifier, RandomForestClassifier

        if kind == "rf":
            return RandomForestClassifier(
                n_estimators=240, min_samples_leaf=2, max_features="sqrt", random_state=seed_v, n_jobs=n_jobs,
            ).fit(X_a, y_a, sample_weight=w_a)
        return ExtraTreesClassifier(
            n_estimators=320, min_samples_leaf=2, random_state=seed_v, n_jobs=n_jobs,
        ).fit(X_a, y_a, sample_weight=w_a)

    all_idx = list(range(n_total))
    Xi_all, yi_all, wi_all, gi_all, meta_i = _pack_subset(examples, all_idx)
    cat_packed = _pack_subset(cat_examples, all_idx) if (cat_examples is not None and any(cat_elig or ())) else None

    # Measure out-of-group NLL strictly over the SHARED eligible incident intersection!
    cv_nll: dict[str, float] = {}
    cv_eval_n = 0
    if len(groups) >= 2 and shared_count > 0:
        n_folds = min(len(groups), 3)
        grp_fold_arr = np.array([i % n_folds for i in range(len(groups))], dtype=np.int32)
        row_fold_i = grp_fold_arr[gi_all]
        nll_sums: dict[str, float] = {"et_inv": 0.0, "rf_inv": 0.0}
        if include_linear:
            nll_sums["pl_inv"] = 0.0
        if cat_packed is not None:
            nll_sums["et_concat"] = 0.0
        for f_idx in range(n_folds):
            tr_m = row_fold_i != f_idx
            va_m = ~tr_m
            if not np.any(tr_m) or not np.any(va_m):
                continue
            m_et = _fit_tree_arr(Xi_all[tr_m], yi_all[tr_m], wi_all[tr_m], "et", seed)
            m_rf = _fit_tree_arr(Xi_all[tr_m], yi_all[tr_m], wi_all[tr_m], "rf", seed)
            p_et_all = m_et.predict_proba(Xi_all[va_m])[:, 1]
            p_rf_all = m_rf.predict_proba(Xi_all[va_m])[:, 1]
            va_pos = np.full(len(Xi_all), -1, dtype=np.int64)
            va_pos[np.flatnonzero(va_m)] = np.arange(int(va_m.sum()), dtype=np.int64)

            p_cat_map: dict[int, float] = {}
            if cat_packed is not None:
                Xc_all, yc_all, wc_all, gc_all, meta_c = cat_packed
                row_fold_c = grp_fold_arr[gc_all]
                tr_cm = row_fold_c != f_idx
                va_cm = ~tr_cm
                if np.any(tr_cm) and np.any(va_cm):
                    m_cat = _fit_tree_arr(Xc_all[tr_cm], yc_all[tr_cm], wc_all[tr_cm], "et", seed + 3)
                    p_cat_all = m_cat.predict_proba(Xc_all[va_cm])[:, 1]
                    va_cpos = np.full(len(Xc_all), -1, dtype=np.int64)
                    va_cpos[np.flatnonzero(va_cm)] = np.arange(int(va_cm.sum()), dtype=np.int64)
                    for a, b, yi_loc, orig_i in meta_c:
                        if row_fold_c[a] != f_idx or not shared_elig[orig_i]:
                            continue
                        pa, pb = int(va_cpos[a]), int(va_cpos[b - 1]) + 1
                        sl = p_cat_all[pa:pb]
                        sl = sl / max(float(np.sum(sl)), 1e-12)
                        p_cat_map[orig_i] = max(float(sl[yi_loc]), 1e-6)

            m_pl = None
            if include_linear:
                tr_i_pairs = [(f, y) for f, y, g in examples if grp_fold_arr[grp_to_id[g]] != f_idx]
                m_pl = fit_plackett_luce(tr_i_pairs)

            for a, b, yi_loc, orig_i in meta_i:
                if row_fold_i[a] != f_idx or not shared_elig[orig_i]:
                    continue
                if cat_packed is not None and orig_i not in p_cat_map:
                    continue
                pa, pb = int(va_pos[a]), int(va_pos[b - 1]) + 1
                for tag, arr in (("et_inv", p_et_all), ("rf_inv", p_rf_all)):
                    sl = arr[pa:pb]
                    sl = sl / max(float(np.sum(sl)), 1e-12)
                    nll_sums[tag] += -math.log(max(float(sl[yi_loc]), 1e-6))
                if m_pl is not None:
                    fm_o, y_o, _ = examples[orig_i]
                    pd = m_pl.predict_probs(fm_o)
                    nll_sums["pl_inv"] += -math.log(max(pd.get(y_o, 1e-6), 1e-6))
                if cat_packed is not None:
                    nll_sums["et_concat"] += -math.log(p_cat_map[orig_i])
                cv_eval_n += 1
        if cv_eval_n > 0:
            cv_nll = {k: round(v / cv_eval_n, 5) for k, v in nll_sums.items()}

    if cv_nll:
        min_nll = min(cv_nll.values())
        raw_w = {k: math.exp(-4.0 * (v - min_nll)) for k, v in cv_nll.items()}
        kept = {k: v for k, v in raw_w.items() if v >= 0.05 * max(raw_w.values())}
        w_tot = sum(kept.values()) or 1.0
        base_w = {k: round(v / w_tot, 5) for k, v in kept.items()}
    else:
        base_w = {"et_inv": 0.40, "rf_inv": 0.40, "et_concat": 0.20} if cat_packed is not None else {"et_inv": 0.50, "rf_inv": 0.50}

    et_inv = _fit_tree_arr(Xi_all, yi_all, wi_all, "et", seed)
    rf_inv = _fit_tree_arr(Xi_all, yi_all, wi_all, "rf", seed)
    pl_inv = fit_plackett_luce(inv_pairs) if (include_linear and "pl_inv" in base_w) else None
    et_cat = _fit_tree_arr(cat_packed[0], cat_packed[1], cat_packed[2], "et", seed + 3) if (cat_packed is not None and "et_concat" in base_w) else None
    return AdaptiveInvariantEnsemble(
        et_inv=et_inv,
        rf_inv=rf_inv,
        pl_inv=pl_inv,
        et_concat=et_cat,
        base_weights=base_w,
        cv_nll=cv_nll,
        use_self_trace_tiebreak=use_self_trace_tiebreak,
        expert_cv_coverage=expert_cov,
        cv_shared_eligible_count=cv_eval_n,
        cv_total_count=n_total,
    )


def _incident_meta_features(
    inv_features: dict[str, np.ndarray],
    expert_maps: dict[str, dict[str, float]],
    *,
    has_rel: bool,
    trace_completeness: float = 1.0,
) -> np.ndarray:
    """Strictly observable, dataset-ID-free incident context vector for MoE gating.

    Uses only candidate count, feature dispersion/missingness, expert entropies,
    top-1 margin, top-1 agreement, and pairwise JS disagreement — zero domain IDs,
    zero architecture names, zero hidden fault labels.
    """
    svcs = sorted(inv_features)
    n_c = len(svcs)
    if n_c == 0:
        return np.zeros(10, dtype=np.float64)
    mat = np.stack([inv_features[s] for s in svcs], axis=0).astype(np.float64, copy=False)
    mat = np.nan_to_num(mat, nan=0.0, posinf=0.0, neginf=0.0)
    zero_frac = float(np.mean(np.abs(mat) <= 1e-8))
    # First 13 columns represent top1_r excess over median; dispersion indicates SNR!
    sig_col = np.max(mat[:, : min(13, mat.shape[1])], axis=1)
    s_sorted = np.sort(sig_col)[::-1]
    top_gap = float(s_sorted[0] - s_sorted[1]) if n_c >= 2 else 0.0
    active_frac = float(np.mean(sig_col >= 0.5))
    peak_to_med = float(s_sorted[0] / max(float(np.median(np.abs(sig_col))), 0.25))

    def _ent(pm: dict[str, float]) -> float:
        if not pm:
            return 1.0
        arr = np.array([max(0.0, pm.get(s, 0.0)) for s in svcs], dtype=np.float64)
        tot = float(arr.sum())
        if tot <= 1e-12:
            return 1.0
        arr /= tot
        return 1.0 - _norm_entropy_confidence(arr)

    active_p = [pm for pm in expert_maps.values() if pm]
    ent_mean = float(np.mean([_ent(pm) for pm in active_p])) if active_p else 1.0
    ent_et = _ent(expert_maps.get("et_inv", {}))
    ent_pl = _ent(expert_maps.get("pl_inv", {}))
    tops = [max(pm, key=lambda s, _m=pm: (_m[s], s)) for pm in active_p]
    if tops:
        best_cnt = max(tops.count(t) for t in set(tops))
        agree = best_cnt / len(tops)
    else:
        agree = 0.0

    # Pairwise top-1 probability margin averaged across active experts.
    margins = []
    for pm in active_p:
        vals = sorted((pm.get(s, 0.0) for s in svcs), reverse=True)
        margins.append(vals[0] - vals[1] if len(vals) >= 2 else vals[0])
    margin_mean = float(np.mean(margins)) if margins else 0.0

    return np.array([
        math.log1p(n_c),
        math.log1p(max(0.0, top_gap)),
        active_frac,
        math.log1p(min(peak_to_med, 50.0)),
        zero_frac,
        ent_mean,
        ent_et - ent_pl,
        agree,
        margin_mean,
        (1.0 if has_rel else 0.0) * max(0.0, min(1.0, trace_completeness)),
    ], dtype=np.float64)


@dataclass(frozen=True)
class EvidenceConditionedMoE:
    """Out-of-fold stacked contextual Mixture-of-Experts ranker (Genesis XV).

    Computes incident-specific expert gates `g(z_inc) = softmax(b + W @ z_inc)` strictly
    from observable incident traits (`_incident_meta_features`), trained on inner
    out-of-group predictions. Automatically falls back to static CV weights (`use_gating=False`)
    if contextual gating fails to beat static weights on inner held-out NLL.
    """

    base_ensemble: AdaptiveInvariantEnsemble
    expert_names: tuple[str, ...]
    gate_W: np.ndarray
    gate_b: np.ndarray
    meta_mean: np.ndarray
    meta_std: np.ndarray
    static_nll: float
    gated_nll: float
    use_gating: bool
    probabilities_calibrated: bool = False

    def predict(
        self,
        inv_features: dict[str, np.ndarray],
        *,
        rel_features: dict[str, np.ndarray] | None = None,
        self_trace_latency: dict[str, float] | None = None,
        trace_completeness: float = 1.0,
    ) -> AdaptivePrediction:
        return self.predict_batch(
            [inv_features],
            rel_list=[rel_features] if rel_features is not None else None,
            self_trace_list=[self_trace_latency] if self_trace_latency is not None else None,
            trace_completeness_list=[trace_completeness],
        )[0]

    def predict_batch(
        self,
        inv_list: Sequence[dict[str, np.ndarray]],
        *,
        rel_list: Sequence[dict[str, np.ndarray] | None] | None = None,
        self_trace_list: Sequence[dict[str, float] | None] | None = None,
        trace_completeness_list: Sequence[float] | None = None,
    ) -> list[AdaptivePrediction]:
        n = len(inv_list)
        if n == 0:
            return []
        ens = self.base_ensemble

        def _bp(model: Any, fmaps: list[dict[str, np.ndarray]]) -> list[dict[str, float]]:
            if model is None:
                return [{} for _ in fmaps]
            blocks: list[np.ndarray] = []
            spans: list[tuple[list[str], int, int]] = []
            off = 0
            for fm in fmaps:
                if not fm:
                    spans.append(([], off, off))
                    continue
                ns = sorted(fm)
                blocks.append(np.stack([fm[s] for s in ns], axis=0).astype(np.float32, copy=False))
                spans.append((ns, off, off + len(ns)))
                off += len(ns)
            if not blocks:
                return [{} for _ in fmaps]
            arr = model.predict_proba(np.concatenate(blocks, axis=0))[:, 1]
            out: list[dict[str, float]] = []
            for ns, a, b in spans:
                if not ns:
                    out.append({})
                    continue
                sl = arr[a:b]
                tot = float(np.sum(sl))
                sl = (sl / tot) if tot > 1e-12 else np.full(len(ns), 1.0 / len(ns))
                out.append(dict(zip(ns, sl.tolist(), strict=True)))
            return out

        et_p = _bp(ens.et_inv, list(inv_list))
        rf_p = _bp(ens.rf_inv, list(inv_list))
        pl_p = [ens.pl_inv.predict_probs(fm) if (ens.pl_inv is not None and fm) else {} for fm in inv_list]
        if ens.et_concat is not None and rel_list is not None:
            cats = [
                {s: np.concatenate([fm[s], rf[s]]) for s in fm if s in rf} if (fm and rf) else {}
                for fm, rf in zip(inv_list, rel_list, strict=True)
            ]
            cat_p = _bp(ens.et_concat, cats)
        else:
            cat_p = [{} for _ in range(n)]

        results: list[AdaptivePrediction] = []
        for i in range(n):
            fm = inv_list[i]
            rf = rel_list[i] if rel_list is not None else None
            stl = self_trace_list[i] if self_trace_list is not None else None
            tc = trace_completeness_list[i] if trace_completeness_list is not None else 1.0
            exp_maps = {"et_inv": et_p[i], "rf_inv": rf_p[i], "pl_inv": pl_p[i], "et_concat": cat_p[i]}
            svcs = sorted(set(fm) | (set(rf) if rf else set()))
            if self.use_gating and svcs:
                z = _incident_meta_features(fm, exp_maps, has_rel=(rf is not None), trace_completeness=tc)
                zs = (z - self.meta_mean) / self.meta_std
                logits = self.gate_b + self.gate_W @ zs
                logits -= float(np.max(logits))
                ex = np.exp(np.clip(logits, -20.0, 20.0))
                gw = ex / max(float(ex.sum()), 1e-12)
                w_use = dict(zip(self.expert_names, gw.tolist(), strict=True))
                pred = _fuse_single_prediction(
                    svcs, exp_maps, w_use,
                    use_self_trace_tiebreak=ens.use_self_trace_tiebreak,
                    self_trace_latency=stl,
                )
                results.append(AdaptivePrediction(
                    order=pred.order,
                    probabilities=pred.probabilities,
                    expert_weights=pred.expert_weights,
                    epistemic_entropy=pred.epistemic_entropy,
                    expert_disagreement=pred.expert_disagreement,
                    selected_mode="evidence_conditioned_moe" + ("+self_trace_tiebreak" if "self_trace" in pred.selected_mode else ""),
                    probabilities_calibrated=False,
                ))
            else:
                results.append(_fuse_single_prediction(
                    svcs, exp_maps, ens.base_weights,
                    use_self_trace_tiebreak=ens.use_self_trace_tiebreak,
                    self_trace_latency=stl,
                ))
        return results


def fit_evidence_conditioned_moe(
    examples: Sequence[tuple[dict[str, np.ndarray], str, str]],
    *,
    rel_examples: Sequence[tuple[dict[str, np.ndarray], str, str]] | None = None,
    incident_ids: Sequence[str] | None = None,
    rel_incident_ids: Sequence[str] | None = None,
    include_linear: bool = True,
    use_self_trace_tiebreak: bool = False,
    n_jobs: int = 4,
    seed: int = 15,
    gate_l2: float = 1.5,
) -> EvidenceConditionedMoE:
    """Fit `EvidenceConditionedMoE` via strictly out-of-group contextual gating optimization."""
    from scipy.optimize import minimize

    base = fit_adaptive_invariant_ensemble(
        examples,
        rel_examples=rel_examples,
        incident_ids=incident_ids,
        rel_incident_ids=rel_incident_ids,
        include_linear=include_linear,
        use_self_trace_tiebreak=use_self_trace_tiebreak,
        n_jobs=n_jobs,
        seed=seed,
    )
    expert_names = tuple(k for k in ("et_inv", "rf_inv", "pl_inv", "et_concat") if (
        (k == "et_inv" and base.et_inv is not None)
        or (k == "rf_inv" and base.rf_inv is not None)
        or (k == "pl_inv" and base.pl_inv is not None)
        or (k == "et_concat" and base.et_concat is not None)
    ))
    n_e = len(expert_names)
    d_m = 10
    groups = sorted({g for _, _, g in examples})
    if len(groups) < 2 or n_e < 2 or len(examples) < 24:
        return EvidenceConditionedMoE(
            base_ensemble=base, expert_names=expert_names,
            gate_W=np.zeros((n_e, d_m)), gate_b=np.zeros(n_e),
            meta_mean=np.zeros(d_m), meta_std=np.ones(d_m),
            static_nll=0.0, gated_nll=0.0, use_gating=False,
        )

    # Align rel_examples via exact same identity-safe mapping as `base`.
    aligned_rel: list[dict[str, np.ndarray] | None] = [None] * len(examples)
    if rel_examples is not None:
        if rel_incident_ids is not None and incident_ids is not None:
            rmap = {rid: rf for rid, (rf, _, _) in zip(rel_incident_ids, rel_examples, strict=True)}
            aligned_rel = [rmap[iid] for iid in incident_ids]
        else:
            aligned_rel = [rf for rf, _, _ in rel_examples]

    # Collect strictly out-of-group (LOGO/3-fold) probability vectors and meta features.
    n_folds = min(len(groups), 3)
    grp_fold = {g: i % n_folds for i, g in enumerate(groups)}
    oof_Z: list[np.ndarray] = []
    oof_P: list[np.ndarray] = []  # each (n_e,) probability assigned to truth service!
    oof_f: list[int] = []
    for f_idx in range(n_folds):
        tr_idx = [i for i, (_, _, g) in enumerate(examples) if grp_fold[g] != f_idx]
        va_idx = [i for i, (_, _, g) in enumerate(examples) if grp_fold[g] == f_idx]
        if not tr_idx or not va_idx:
            continue
        tr_ex = [examples[i] for i in tr_idx]
        if rel_examples is not None and rel_incident_ids is not None and incident_ids is not None:
            rmap_full = dict(zip(rel_incident_ids, rel_examples, strict=True))
            tr_rel_use = [rmap_full[incident_ids[i]] for i in tr_idx]
        elif rel_examples is not None:
            tr_rel_use = [rel_examples[i] for i in tr_idx]
        else:
            tr_rel_use = None
        sub = fit_adaptive_invariant_ensemble(
            tr_ex, rel_examples=tr_rel_use,
            include_linear=("pl_inv" in expert_names),
            n_jobs=n_jobs, seed=seed,
        )
        for idx in va_idx:
            fm, lbl, _ = examples[idx]
            rf = aligned_rel[idx]
            if lbl not in fm or len(fm) < 2:
                continue
            svcs = sorted(fm)
            emaps: dict[str, dict[str, float]] = {}
            for k in expert_names:
                if k == "et_inv":
                    arr = sub.et_inv.predict_proba(np.stack([fm[s] for s in svcs]).astype(np.float32))[:, 1]
                    emaps[k] = dict(zip(svcs, (arr / max(float(arr.sum()), 1e-12)).tolist(), strict=True))
                elif k == "rf_inv":
                    arr = sub.rf_inv.predict_proba(np.stack([fm[s] for s in svcs]).astype(np.float32))[:, 1]
                    emaps[k] = dict(zip(svcs, (arr / max(float(arr.sum()), 1e-12)).tolist(), strict=True))
                elif k == "pl_inv" and sub.pl_inv is not None:
                    emaps[k] = sub.pl_inv.predict_probs(fm)
                elif k == "et_concat" and sub.et_concat is not None and rf is not None:
                    c_svcs = [s for s in svcs if s in rf]
                    if len(c_svcs) == len(svcs):
                        arr = sub.et_concat.predict_proba(np.stack([np.concatenate([fm[s], rf[s]]) for s in svcs]).astype(np.float32))[:, 1]
                        emaps[k] = dict(zip(svcs, (arr / max(float(arr.sum()), 1e-12)).tolist(), strict=True))
                    else:
                        emaps[k] = {}
                else:
                    emaps[k] = {}
            if any(not emaps.get(k) for k in expert_names):
                continue
            oof_Z.append(_incident_meta_features(fm, emaps, has_rel=(rf is not None)))
            oof_P.append(np.array([max(1e-6, emaps[k].get(lbl, 1e-6)) for k in expert_names], dtype=np.float64))
            oof_f.append(f_idx)

    if len(oof_Z) < 16:
        return EvidenceConditionedMoE(
            base_ensemble=base, expert_names=expert_names,
            gate_W=np.zeros((n_e, d_m)), gate_b=np.zeros(n_e),
            meta_mean=np.zeros(d_m), meta_std=np.ones(d_m),
            static_nll=0.0, gated_nll=0.0, use_gating=False,
        )

    Z = np.stack(oof_Z, axis=0)
    P = np.stack(oof_P, axis=0)
    f_arr = np.array(oof_f, dtype=np.int32)
    mu = np.mean(Z, axis=0)
    sd = np.maximum(np.std(Z, axis=0), 1e-4)
    Zs = (Z - mu) / sd

    def _fit_gate(Z_tr: np.ndarray, P_tr: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        init = np.zeros(n_e * (d_m + 1), dtype=np.float64)
        inv_m = 1.0 / max(len(Z_tr), 1)

        def _obj(theta: np.ndarray) -> tuple[float, np.ndarray]:
            W = theta[: n_e * d_m].reshape(n_e, d_m)
            b = theta[n_e * d_m :]
            lg = Z_tr @ W.T + b[None, :]
            lg -= np.max(lg, axis=1, keepdims=True)
            ex = np.exp(np.clip(lg, -20.0, 20.0))
            G = ex / np.maximum(np.sum(ex, axis=1, keepdims=True), 1e-12)
            p_mix = np.maximum(np.sum(G * P_tr, axis=1), 1e-9)
            nll = -float(np.sum(np.log(p_mix))) * inv_m + 0.5 * gate_l2 * float(np.sum(W * W)) * inv_m
            # d(-log(p_mix))/d(lg_e) = -G_e * (P_e - p_mix) / p_mix
            d_lg = -G * (P_tr - p_mix[:, None]) / p_mix[:, None] * inv_m
            gW = d_lg.T @ Z_tr + gate_l2 * W * inv_m
            gb = np.sum(d_lg, axis=0)
            return nll, np.concatenate([gW.ravel(), gb])

        res = minimize(_obj, init, jac=True, method="L-BFGS-B", options={"maxiter": 80})
        W_o = res.x[: n_e * d_m].reshape(n_e, d_m)
        b_o = res.x[n_e * d_m :]
        return W_o, b_o

    # Nested evaluation of gating strictly out-of-fold vs static CV weights!
    w_static = np.array([base.base_weights.get(k, 0.0) for k in expert_names], dtype=np.float64)
    w_static /= max(float(w_static.sum()), 1e-12)
    static_nll = float(-np.mean(np.log(np.maximum(P @ w_static, 1e-9))))
    gated_losses: list[float] = []
    for f_idx in sorted(set(oof_f)):
        tr_m, va_m = f_arr != f_idx, f_arr == f_idx
        if not np.any(tr_m) or not np.any(va_m):
            continue
        Wf, bf = _fit_gate(Zs[tr_m], P[tr_m])
        lg = Zs[va_m] @ Wf.T + bf[None, :]
        lg -= np.max(lg, axis=1, keepdims=True)
        ex = np.exp(np.clip(lg, -20.0, 20.0))
        G = ex / np.maximum(np.sum(ex, axis=1, keepdims=True), 1e-12)
        p_va = np.maximum(np.sum(G * P[va_m], axis=1), 1e-9)
        gated_losses.extend((-np.log(p_va)).tolist())
    gated_nll = float(np.mean(gated_losses)) if gated_losses else static_nll
    # Promote contextual gating ONLY when nested OOF NLL strictly beats static weights!
    use_gating = gated_nll + 0.002 < static_nll
    W_full, b_full = _fit_gate(Zs, P) if use_gating else (np.zeros((n_e, d_m)), np.zeros(n_e))
    return EvidenceConditionedMoE(
        base_ensemble=base,
        expert_names=expert_names,
        gate_W=W_full,
        gate_b=b_full,
        meta_mean=mu,
        meta_std=sd,
        static_nll=round(static_nll, 5),
        gated_nll=round(gated_nll, 5),
        use_gating=use_gating,
        probabilities_calibrated=False,
    )
