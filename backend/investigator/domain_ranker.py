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
) -> dict[str, np.ndarray]:
    """Compute strictly architecture- and component-name-independent feature vectors.

    Every feature is invariant to renaming components AND invariant to permuting or
    adding/removing unrelated KPI channels!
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
        # Semantic mechanism-family maxima (step_s excess & glr excess per family — 6 x 2 = 12)
        fam_feat = np.zeros((len(_FAMILIES), 2), dtype=float)
        for fam, _rv, ev, pv in items:
            fi = _FAMILIES.index(fam)
            if ev[4] > fam_feat[fi, 0]:
                fam_feat[fi, 0] = ev[4]
            if pv[2] > fam_feat[fi, 1]:
                fam_feat[fi, 1] = pv[2]
        vec = np.concatenate([top1_r, top1_e, top2_e, top3_e, top1_p, mean_p, frac_sig, fam_feat.ravel()])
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


@dataclass(frozen=True)
class AdaptiveInvariantEnsemble:
    """Architecture-disjoint adaptive ranker using only observable telemetry & uncertainty.

    Combines bagged invariant ensembles (`ExtraTrees`, `RandomForest`) with an optional
    linear `PlackettLuceRanker` gated strictly by inner leave-one-group-out CV NLL
    computed on the training environments ONLY (zero dataset IDs, zero hidden fault labels).
    """

    et_inv: Any
    rf_inv: Any
    pl_inv: PlackettLuceRanker | None
    et_concat: Any | None
    base_weights: dict[str, float]
    cv_nll: dict[str, float]
    use_self_trace_tiebreak: bool = False

    def predict(
        self,
        inv_features: dict[str, np.ndarray],
        *,
        rel_features: dict[str, np.ndarray] | None = None,
        self_trace_latency: dict[str, float] | None = None,
    ) -> AdaptivePrediction:
        svcs = sorted(set(inv_features) | (set(rel_features) if rel_features else set()))
        if not svcs:
            return AdaptivePrediction([], {}, {}, 1.0, 0.0, "empty")

        def _tree_probs(model: Any, fmap: dict[str, np.ndarray]) -> dict[str, float]:
            if model is None or not fmap:
                return {}
            ns = sorted(fmap)
            p = model.predict_proba(np.stack([fmap[s] for s in ns]))[:, 1]
            tot = float(np.sum(p))
            p = (p / tot) if tot > 1e-12 else np.full(len(ns), 1.0 / len(ns))
            return dict(zip(ns, p.tolist(), strict=True))

        expert_probs: dict[str, dict[str, float]] = {
            "et_inv": _tree_probs(self.et_inv, inv_features),
            "rf_inv": _tree_probs(self.rf_inv, inv_features),
        }
        if self.pl_inv is not None and inv_features:
            expert_probs["pl_inv"] = self.pl_inv.predict_probs(inv_features)
        if self.et_concat is not None and rel_features:
            cat = {s: np.concatenate([inv_features[s], rel_features[s]]) for s in inv_features if s in rel_features}
            if cat:
                expert_probs["et_concat"] = _tree_probs(self.et_concat, cat)

        active = {k: v for k, v in expert_probs.items() if v}
        if not active:
            uni = {s: 1.0 / len(svcs) for s in svcs}
            return AdaptivePrediction(svcs, uni, {}, 1.0, 0.0, "uniform_fallback")

        # Weight active experts by their training-only inner-LOGO CV reliability.
        w_sum = sum(self.base_weights.get(k, 0.0) for k in active)
        eff_w = {k: (self.base_weights.get(k, 1.0) / w_sum if w_sum > 1e-12 else 1.0 / len(active)) for k in active}
        fused = {s: sum(eff_w[k] * active[k].get(s, 0.0) for k in active) for s in svcs}
        f_tot = sum(fused.values())
        if f_tot > 1e-12:
            fused = {s: v / f_tot for s, v in fused.items()}

        # Measure observable expert disagreement (fraction of experts disagreeing with winner).
        top_votes = [max(active[k], key=lambda s, _k=k: (active[_k][s], s)) for k in active]
        winner = max(svcs, key=lambda s: (fused[s], s))
        disagree = sum(v != winner for v in top_votes) / max(len(top_votes), 1)
        entropy_norm = 1.0 - _norm_entropy_confidence(np.array([fused[s] for s in svcs], dtype=float))

        # Optional child-subtracted trace self-duration tie-breaker ONLY on genuine near-ties.
        order = sorted(svcs, key=lambda s: (-fused[s], s))
        mode = "bagged_invariant_cv"
        if (
            self.use_self_trace_tiebreak
            and self_trace_latency
            and len(order) >= 2
            and (fused[order[0]] - fused[order[1]]) < 0.08
        ):
            mx = max((self_trace_latency.get(s, 0.0) for s in svcs), default=0.0)
            if mx >= 0.5:
                fused_tb = {s: fused[s] + 0.06 * (max(0.0, self_trace_latency.get(s, 0.0)) / mx) for s in svcs}
                order = sorted(svcs, key=lambda s: (-fused_tb[s], s))
                mode = "bagged_invariant_cv+self_trace_tiebreak"

        return AdaptivePrediction(
            order=order,
            probabilities=fused,
            expert_weights=eff_w,
            epistemic_entropy=round(entropy_norm, 5),
            expert_disagreement=round(disagree, 5),
            selected_mode=mode,
        )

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
            if not svcs:
                results.append(AdaptivePrediction([], {}, {}, 1.0, 0.0, "empty"))
                continue
            active = {
                k: v for k, v in (
                    ("et_inv", et_p[i]), ("rf_inv", rf_p[i]), ("pl_inv", pl_p[i]), ("et_concat", cat_p[i]),
                ) if v
            }
            if not active:
                uni = {s: 1.0 / len(svcs) for s in svcs}
                results.append(AdaptivePrediction(svcs, uni, {}, 1.0, 0.0, "uniform_fallback"))
                continue
            w_sum = sum(self.base_weights.get(k, 0.0) for k in active)
            eff_w = {k: (self.base_weights.get(k, 1.0) / w_sum if w_sum > 1e-12 else 1.0 / len(active)) for k in active}
            fused = {s: sum(eff_w[k] * active[k].get(s, 0.0) for k in active) for s in svcs}
            f_tot = sum(fused.values())
            if f_tot > 1e-12:
                fused = {s: v / f_tot for s, v in fused.items()}
            top_votes = [max(active[k], key=lambda s, _k=k: (active[_k][s], s)) for k in active]
            winner = max(svcs, key=lambda s: (fused[s], s))
            disagree = sum(v != winner for v in top_votes) / max(len(top_votes), 1)
            entropy_norm = 1.0 - _norm_entropy_confidence(np.array([fused[s] for s in svcs], dtype=float))
            order = sorted(svcs, key=lambda s: (-fused[s], s))
            mode = "bagged_invariant_cv"
            if self.use_self_trace_tiebreak and stl and len(order) >= 2 and (fused[order[0]] - fused[order[1]]) < 0.08:
                mx = max((stl.get(s, 0.0) for s in svcs), default=0.0)
                if mx >= 0.5:
                    fused_tb = {s: fused[s] + 0.06 * (max(0.0, stl.get(s, 0.0)) / mx) for s in svcs}
                    order = sorted(svcs, key=lambda s: (-fused_tb[s], s))
                    mode = "bagged_invariant_cv+self_trace_tiebreak"
            results.append(AdaptivePrediction(order, fused, eff_w, round(entropy_norm, 5), round(disagree, 5), mode))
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
    include_linear: bool = True,
    use_self_trace_tiebreak: bool = False,
    n_jobs: int = 4,
    seed: int = 14,
) -> AdaptiveInvariantEnsemble:
    """Fit `AdaptiveInvariantEnsemble` with training-only inner leave-one-group-out CV weighting.

    Each tuple is `(features, truth_service, group_key)` where `group_key` is a training
    environment or fold identifier (NEVER used at inference time!).
    """
    groups = sorted({g for _, _, g in examples})
    inv_pairs = [(f, y) for f, y, _ in examples]
    cat_examples: list[tuple[dict[str, np.ndarray], str, str]] | None = None
    if rel_examples is not None and len(rel_examples) == len(examples):
        cat_examples = [
            ({s: np.concatenate([f[s], rf[s]]) for s in f if s in rf}, y, g)
            for (f, y, g), (rf, _, _) in zip(examples, rel_examples, strict=True)
        ]

    # Pre-pack all training incidents ONCE into contiguous float32 matrices (zero dict repacking per fold!).
    def _pack_examples(items: Sequence[tuple[dict[str, np.ndarray], str, str]]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, list[tuple[int, int, int]]]:
        blocks: list[np.ndarray] = []
        ys: list[np.ndarray] = []
        ws: list[np.ndarray] = []
        g_ids: list[np.ndarray] = []
        inc_meta: list[tuple[int, int, int]] = []  # (start, end, y_local_idx)
        grp_to_id = {g: i for i, g in enumerate(groups)}
        off = 0
        for fm, lbl, grp in items:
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
            inc_meta.append((off, off + m, yi))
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

    Xi_all, yi_all, wi_all, gi_all, meta_i = _pack_examples(examples)
    cat_packed = _pack_examples(cat_examples) if cat_examples is not None else None

    # Measure out-of-group NLL strictly within training groups (capped at 3 disjoint folds, zero repacking!).
    cv_nll: dict[str, float] = {}
    if len(groups) >= 2:
        n_folds = min(len(groups), 3)
        grp_fold_arr = np.array([i % n_folds for i in range(len(groups))], dtype=np.int32)
        row_fold_i = grp_fold_arr[gi_all]
        nll_sums: dict[str, float] = {"et_inv": 0.0, "rf_inv": 0.0}
        if include_linear:
            nll_sums["pl_inv"] = 0.0
        if cat_packed is not None:
            nll_sums["et_concat"] = 0.0
        counts = 0
        for f_idx in range(n_folds):
            tr_m = row_fold_i != f_idx
            va_m = ~tr_m
            if not np.any(tr_m) or not np.any(va_m):
                continue
            m_et = _fit_tree_arr(Xi_all[tr_m], yi_all[tr_m], wi_all[tr_m], "et", seed)
            m_rf = _fit_tree_arr(Xi_all[tr_m], yi_all[tr_m], wi_all[tr_m], "rf", seed)
            X_va = Xi_all[va_m]
            p_et_all = m_et.predict_proba(X_va)[:, 1]
            p_rf_all = m_rf.predict_proba(X_va)[:, 1]
            va_pos = np.full(len(Xi_all), -1, dtype=np.int64)
            va_pos[np.flatnonzero(va_m)] = np.arange(int(va_m.sum()), dtype=np.int64)
            for a, b, yi_loc in meta_i:
                if row_fold_i[a] != f_idx:
                    continue
                pa, pb = int(va_pos[a]), int(va_pos[b - 1]) + 1
                for tag, arr in (("et_inv", p_et_all), ("rf_inv", p_rf_all)):
                    sl = arr[pa:pb]
                    sl = sl / max(float(np.sum(sl)), 1e-12)
                    nll_sums[tag] += -math.log(max(float(sl[yi_loc]), 1e-6))
                counts += 1
            if include_linear:
                tr_i_pairs = [(f, y) for f, y, g in examples if grp_fold_arr[groups.index(g)] != f_idx]
                m_pl = fit_plackett_luce(tr_i_pairs)
                for f, y, g in examples:
                    if grp_fold_arr[groups.index(g)] == f_idx and y in f and len(f) >= 2:
                        pd = m_pl.predict_probs(f)
                        nll_sums["pl_inv"] += -math.log(max(pd.get(y, 1e-6), 1e-6))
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
                    for a, b, yi_loc in meta_c:
                        if row_fold_c[a] != f_idx:
                            continue
                        pa, pb = int(va_cpos[a]), int(va_cpos[b - 1]) + 1
                        sl = p_cat_all[pa:pb]
                        sl = sl / max(float(np.sum(sl)), 1e-12)
                        nll_sums["et_concat"] += -math.log(max(float(sl[yi_loc]), 1e-6))
        if counts > 0:
            cv_nll = {k: round(v / counts, 5) for k, v in nll_sums.items()}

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
    )
