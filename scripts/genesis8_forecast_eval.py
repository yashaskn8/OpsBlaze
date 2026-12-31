"""Genesis VIII complete predictive intelligence evaluation (real public historical datasets).

Evaluates strictly causal, chronological, rolling-origin probabilistic event forecasting,
continuous forecasting, adaptive conformal intervals, drift handling, and cross-dataset transfer.

Primary dataset:
- RIPE Atlas public measurement 1001 (.venv/g7/atlas7-0..7.npy, 32 probes x 2304 5-min slots).
  Environment-disjoint split: probes 0..7 dev only; probes 8..31 chronological test after 2-day
  (576-slot) warm-up. No zero-fill for NaN slots.

Secondary public datasets (strictly chronological transfer, zero leakage):
- Metro Interstate Traffic Volume (.venv/xvi/traffic.zip)
- Appliances Energy Prediction (.venv/xvi/appliances.zip)
- Electricity Demand (.venv/g4/demand.zip)
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import math
import time
import zipfile
from collections import deque
from pathlib import Path
from typing import Any

import numpy as np

ATLAS_DIR = Path(".venv/g7")
HORIZONS = (1, 3, 6, 12)  # 5, 15, 30, 60 min on 5-min RIPE Atlas slots
LOSS_EVENT_THRESHOLD = 0.10
WARMUP_SLOTS = 576  # 2 UTC days at 5-min spacing


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))


def _clip01(p: float) -> float:
    return max(1e-6, min(1.0 - 1e-6, p))


def _wilson_95(k: int, n: int) -> list[float | None]:
    if n <= 0:
        return [None, None]
    z = 1.959963984540054
    p = k / n
    denom = 1.0 + (z * z) / n
    center = (p + (z * z) / (2.0 * n)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * n)) / n)) / denom
    return [round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)]


def load_ripe_atlas() -> tuple[np.ndarray, dict[str, Any]]:
    roster_raw = (ATLAS_DIR / "roster.local").read_text(encoding="utf-8")
    probes, roster_sha = json.loads(roster_raw)
    parts = []
    part_shas = []
    for i in range(8):
        npy = ATLAS_DIR / f"atlas7-{i}.npy"
        sha = (ATLAS_DIR / f"atlas7-{i}.sha256").read_text(encoding="utf-8").strip()
        arr = np.load(npy, allow_pickle=False)
        parts.append(arr)
        part_shas.append(sha)
    data = np.concatenate(parts, axis=0)
    if data.shape != (32, 2304):
        raise ValueError(f"unexpected RIPE Atlas shape: {data.shape}")
    meta = {
        "source": "RIPE Atlas measurement 1001 (public historical archive, 2025-11-10 + 8 UTC days)",
        "probes_count": len(probes),
        "slots": int(data.shape[1]),
        "step_minutes": 5,
        "roster_sha256": roster_sha,
        "partition_source_sha256": part_shas,
        "finite_cells": int(np.isfinite(data).sum()),
        "total_cells": int(data.size),
        "missing_fraction": round(float(1.0 - np.isfinite(data).mean()), 4),
        "event_cells_dev": int(np.nansum(data[:8] >= LOSS_EVENT_THRESHOLD)),
        "event_cells_test_post_warmup": int(np.nansum(data[8:, WARMUP_SLOTS:] >= LOSS_EVENT_THRESHOLD)),
    }
    return data, meta


def _binary_metrics(
    probs: np.ndarray,
    y: np.ndarray,
    *,
    threshold: float = 0.5,
    probe_days: float = 1.0,
    drift_mask: np.ndarray | None = None,
    onset_episodes: list[tuple[int, int, int]] | None = None,  # (probe_idx, start_slot, end_slot)
    preds_by_probe_slot: dict[tuple[int, int], float] | None = None,
    horizon_slots: int = 1,
    step_minutes: int = 5,
) -> dict[str, Any]:
    n = int(len(y))
    if n == 0:
        return {"n": 0}
    p = np.clip(probs, 0.0, 1.0)
    brier = float(np.mean((p - y) ** 2))
    pred = (p >= threshold).astype(int)
    tp = int(np.sum((pred == 1) & (y == 1)))
    fp = int(np.sum((pred == 1) & (y == 0)))
    fn = int(np.sum((pred == 0) & (y == 1)))
    prec = tp / (tp + fp) if tp + fp else None
    rec = tp / (tp + fn) if tp + fn else None
    f1 = 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None

    # Expected calibration error (10 equal-width bins)
    ece = 0.0
    for b in range(10):
        lo, hi = b * 0.1, (b + 1) * 0.1
        mask = (p >= lo) & (p < hi if b < 9 else p <= hi)
        cnt = int(mask.sum())
        if cnt:
            ece += (cnt / n) * abs(float(y[mask].mean()) - float(p[mask].mean()))

    # Average precision (PR-AUC) via exact descending sort
    total_pos = int(y.sum())
    pr_auc = None
    if total_pos > 0:
        order = np.argsort(-p, kind="mergesort")
        ys = y[order]
        cum_tp = np.cumsum(ys)
        ranks = np.arange(1, n + 1, dtype=float)
        precs = cum_tp / ranks
        pr_auc = float(np.sum(precs * ys) / total_pos)

    drift_brier = None
    if drift_mask is not None and int(drift_mask.sum()) > 0:
        drift_brier = round(float(np.mean((p[drift_mask] - y[drift_mask]) ** 2)), 5)

    # Episode-level warning lead time & missed outages (pred at origin t predicts target t+h)
    missed = 0
    total_ep = 0
    leads_min: list[float] = []
    if onset_episodes is not None and preds_by_probe_slot is not None:
        lookback = max(6, horizon_slots * 2)
        for pi, start_t, _end_t in onset_episodes:
            total_ep += 1
            best_lead = None
            for lead in range(horizon_slots, horizon_slots + lookback):
                origin = start_t - lead
                val = preds_by_probe_slot.get((pi, origin))
                if val is not None and val >= threshold:
                    best_lead = lead * step_minutes
            if best_lead is None:
                missed += 1
            else:
                leads_min.append(float(best_lead))

    return {
        "n": n,
        "positives": total_pos,
        "tp": tp, "fp": fp, "fn": fn,
        "precision": round(prec, 4) if prec is not None else None,
        "recall": round(rec, 4) if rec is not None else None,
        "f1": round(f1, 4) if f1 is not None else None,
        "pr_auc": round(pr_auc, 4) if pr_auc is not None else None,
        "brier": round(brier, 5),
        "ece_10bin": round(ece, 5),
        "false_alerts_per_unit_day": round(fp / max(probe_days, 1e-9), 3),
        "drift_brier": drift_brier,
        "total_episodes": total_ep,
        "missed_episodes": missed,
        "mean_lead_min": round(float(np.mean(leads_min)), 2) if leads_min else None,
    }


def _find_episodes(binary_row: np.ndarray, start_slot: int) -> list[tuple[int, int]]:
    """Find contiguous 0->1 outage episodes whose onset lies at >= start_slot."""
    episodes: list[tuple[int, int]] = []
    prev = 0
    in_ep = False
    ep_start = -1
    for t in range(len(binary_row)):
        v = binary_row[t]
        if not np.isfinite(v):
            if in_ep:
                if ep_start >= start_slot:
                    episodes.append((ep_start, t - 1))
                in_ep = False
            prev = -1
            continue
        iv = int(v)
        if not in_ep and iv == 1 and prev == 0:
            in_ep = True
            ep_start = t
        elif in_ep and iv == 0:
            if ep_start >= start_slot:
                episodes.append((ep_start, t - 1))
            in_ep = False
        prev = iv
    if in_ep and ep_start >= start_slot:
        episodes.append((ep_start, len(binary_row) - 1))
    return episodes


def _evaluate_event_models(
    data: np.ndarray,
    probe_indices: list[int],
    horizon: int,
    *,
    threshold_event: float,
    eval_start: int,
    period_slots: int,
    step_minutes: int,
    params: dict[str, float],
    store_episodes: bool = True,
) -> dict[str, Any]:
    """Strictly causal online evaluation across all selected environments."""
    models = (
        "persistence",
        "trailing_prevalence",
        "ewma_hazard",
        "markov_transition",
        "logistic_hazard",
        "evt_tail_risk",
        "survival_hazard",
        "ensemble_calibrated",
    )
    preds_all: dict[str, list[float]] = {m: [] for m in models}
    y_all: list[int] = []
    drift_all: list[bool] = []
    probe_slot_preds: dict[str, dict[tuple[int, int], float]] = {m: {} for m in models}
    episodes: list[tuple[int, int, int]] = []
    t_cpu = {m: 0.0 for m in models}

    # Precompute cross-probe contemporaneous mean loss & event frac per slot (strictly causal: uses <=t ONLY).
    # For probe p, peer average excludes probe p itself!
    finite_mask = np.isfinite(data)
    events = np.where(finite_mask, (data >= threshold_event).astype(float), np.nan)
    n_probes, n_slots = data.shape
    sum_loss_all = np.nansum(np.where(finite_mask, data, 0.0), axis=0)
    cnt_all = finite_mask.sum(axis=0)
    sum_evt_all = np.nansum(np.where(finite_mask, events, 0.0), axis=0)

    ewma_alpha = params["ewma_alpha"]
    lr = params["lr"]
    l2 = params["l2"]
    hedge_eta = params["hedge_eta"]
    drift_delta = params["drift_delta"]
    drift_lam = params["drift_lam"]

    total_unit_days = 0.0
    for pi in probe_indices:
        row = data[pi]
        ev_row = events[pi]
        if store_episodes:
            for s, e in _find_episodes(ev_row, eval_start):
                episodes.append((pi, s, e))
        valid_eval_slots = int(np.isfinite(ev_row[eval_start:]).sum())
        total_unit_days += valid_eval_slots * step_minutes / 1440.0

        # Online per-probe state (zero future access!)
        obs_cnt = 0
        obs_pos = 0
        ewma_fast = 0.05
        ewma_slow = 0.05
        recent_ev: deque[int] = deque(maxlen=12)
        recent_ev_long: deque[int] = deque(maxlen=48)
        recent_loss: deque[float] = deque(maxlen=192)
        streak_len = 0
        last_ev: int | None = None
        last_loss = 0.0

        # Markov transition counts: state in {0, 1} -> [cnt0, cnt1]
        mk_counts = [[1.0, 1.0], [1.0, 1.0]]
        # Discrete survival / hazard by (state, duration bucket 0..4) -> [cnt0, cnt1]
        surv_counts = [[[1.0, 1.0] for _ in range(5)] for _ in range(2)]
        # Online logistic weights (11 features + bias)
        n_feat = 11
        w = np.zeros(n_feat, dtype=float)
        b = -2.0
        # Ensemble Hedge weights over 7 base models (excluding ensemble itself)
        base_names = models[:-1]
        loss_ema = np.zeros(len(base_names), dtype=float)
        # Online 10-bin reliability calibration counts for ensemble
        cal_cnt = np.full(10, 2.0)
        cal_pos = np.array([0.1 * (k + 0.5) * 2.0 for k in range(10)])
        # Page-Hinkley drift detector on ensemble residual |y - p|
        ph_mean = 0.0
        ph_n = 0
        ph_sum = 0.0
        ph_min = 0.0
        in_drift = False

        # Pending predictions waiting for target t+horizon to mature
        pending: deque[tuple[int, dict[str, float], np.ndarray, int, int, float]] = deque()

        def _bucket(streak: int) -> int:
            if streak <= 1:
                return 0
            if streak <= 3:
                return 1
            if streak <= 8:
                return 2
            if streak <= 24:
                return 3
            return 4

        for t in range(n_slots):
            # 1. Mature any predictions whose target slot is NOW observed (<= t)
            y_now = ev_row[t]
            loss_now = row[t]
            while pending and pending[0][0] <= t:
                target_t, pmap, feat_vec, origin_state, origin_bkt, raw_ens = pending.popleft()
                if not np.isfinite(ev_row[target_t]):
                    continue
                yt = int(ev_row[target_t])
                # Update Markov & survival counts
                mk_counts[origin_state][yt] += 1.0
                surv_counts[origin_state][origin_bkt][yt] += 1.0
                # Update logistic regression (SGD + L2)
                pred_log = _sigmoid(float(w @ feat_vec + b))
                err = pred_log - yt
                w -= lr * (err * feat_vec + l2 * w)
                b -= lr * err
                # Update Hedge losses (Brier)
                for idx, bn in enumerate(base_names):
                    bl = (pmap[bn] - yt) ** 2
                    loss_ema[idx] = 0.98 * loss_ema[idx] + 0.02 * bl
                # Update calibration bins
                bi = min(9, max(0, int(raw_ens * 10.0)))
                cal_cnt[bi] = 0.995 * cal_cnt[bi] + 1.0
                cal_pos[bi] = 0.995 * cal_pos[bi] + yt
                # Update Page-Hinkley drift detector
                abs_e = abs(yt - raw_ens)
                ph_n += 1
                ph_mean += (abs_e - ph_mean) / ph_n
                ph_sum += abs_e - ph_mean - drift_delta
                ph_min = min(ph_min, ph_sum)
                if ph_sum - ph_min > drift_lam:
                    in_drift = True
                    # Softly forget stale counts on detected regime shift
                    loss_ema *= 0.5
                    ph_sum = 0.0
                    ph_min = 0.0
                else:
                    in_drift = False

            # 2. Update running observable state at slot t
            if np.isfinite(y_now):
                iv = int(y_now)
                obs_cnt += 1
                obs_pos += iv
                ewma_fast = ewma_alpha * iv + (1.0 - ewma_alpha) * ewma_fast
                ewma_slow = 0.03 * iv + 0.97 * ewma_slow
                recent_ev.append(iv)
                recent_ev_long.append(iv)
                recent_loss.append(float(loss_now))
                if last_ev == iv:
                    streak_len += 1
                else:
                    streak_len = 1
                last_ev = iv
                last_loss = float(loss_now)
            else:
                # Gap advances clock without fabricating an observation
                if last_ev is not None:
                    streak_len = min(streak_len, 1000)

            # 3. Issue forecast at origin t for target t + horizon (only if target in range & current observed)
            target = t + horizon
            if target >= n_slots or last_ev is None or not np.isfinite(y_now):
                continue

            # Peer features excluding current probe pi
            other_cnt = int(cnt_all[t]) - 1
            if other_cnt > 0:
                peer_loss = float((sum_loss_all[t] - loss_now) / other_cnt)
                peer_ev = float((sum_evt_all[t] - y_now) / other_cnt)
            else:
                peer_loss = last_loss
                peer_ev = float(last_ev)

            r12 = sum(recent_ev) / len(recent_ev) if recent_ev else 0.0
            r48 = sum(recent_ev_long) / len(recent_ev_long) if recent_ev_long else 0.0
            angle = 2.0 * math.pi * (t % period_slots) / period_slots
            feat = np.array([
                float(last_ev),
                min(5.0, last_loss / max(threshold_event, 1e-6)),
                ewma_fast,
                ewma_slow,
                min(4.0, math.log1p(streak_len)),
                r12,
                r48,
                min(5.0, peer_loss / max(threshold_event, 1e-6)),
                peer_ev,
                math.sin(angle),
                math.cos(angle),
            ], dtype=float)

            # Base model predictions (timed lightly per model)
            t0 = time.process_time()
            p_pers = float(last_ev)
            t1 = time.process_time()
            t_cpu["persistence"] += t1 - t0

            p_prev = (obs_pos + 1.0) / (obs_cnt + 2.0)
            t2 = time.process_time()
            t_cpu["trailing_prevalence"] += t2 - t1

            p_ewma = _clip01(0.75 * ewma_fast + 0.25 * ewma_slow)
            t3 = time.process_time()
            t_cpu["ewma_hazard"] += t3 - t2

            mc = mk_counts[last_ev]
            p_mk = mc[1] / (mc[0] + mc[1])
            t4 = time.process_time()
            t_cpu["markov_transition"] += t4 - t3

            p_log = _clip01(_sigmoid(float(w @ feat + b)))
            t5 = time.process_time()
            t_cpu["logistic_hazard"] += t5 - t4

            # EVT Peaks-Over-Threshold tail probability (exponential exceedance over q85)
            if len(recent_loss) >= 24:
                arr = np.fromiter(recent_loss, dtype=float)
                u = float(np.quantile(arr, 0.80))
                exc = arr[arr > u] - u
                p_exc = (len(exc) + 0.5) / (len(arr) + 1.0)
                if len(exc) >= 3 and threshold_event > u:
                    scale_gpd = max(float(exc.mean()), 1e-4)
                    # Blend current level proximity with tail exceedance probability
                    tail_p = p_exc * math.exp(-(threshold_event - u) / scale_gpd)
                else:
                    tail_p = (float(np.sum(arr >= threshold_event)) + 0.5) / (len(arr) + 1.0)
                # Combine stationary tail with immediate momentum
                p_evt = _clip01(0.65 * tail_p + 0.35 * p_pers)
            else:
                p_evt = p_prev
            t6 = time.process_time()
            t_cpu["evt_tail_risk"] += t6 - t5

            bkt = _bucket(streak_len)
            sc = surv_counts[last_ev][bkt]
            p_surv = sc[1] / (sc[0] + sc[1])
            t7 = time.process_time()
            t_cpu["survival_hazard"] += t7 - t6

            pmap = {
                "persistence": p_pers,
                "trailing_prevalence": p_prev,
                "ewma_hazard": p_ewma,
                "markov_transition": p_mk,
                "logistic_hazard": p_log,
                "evt_tail_risk": p_evt,
                "survival_hazard": p_surv,
            }
            best_l = float(loss_ema.min())
            wts = np.exp(-hedge_eta * (loss_ema - best_l))
            wts /= wts.sum()
            raw_ens = float(sum(wt * pmap[bn] for wt, bn in zip(wts, base_names, strict=True)))
            bi = min(9, max(0, int(raw_ens * 10.0)))
            p_cal = cal_pos[bi] / cal_cnt[bi]
            p_ens = _clip01(0.70 * raw_ens + 0.30 * p_cal)
            t8 = time.process_time()
            t_cpu["ensemble_calibrated"] += t8 - t7
            pmap["ensemble_calibrated"] = p_ens

            pending.append((target, pmap, feat, last_ev, bkt, raw_ens))

            if target >= eval_start and np.isfinite(ev_row[target]):
                yt_eval = int(ev_row[target])
                y_all.append(yt_eval)
                drift_all.append(in_drift)
                for m in models:
                    pv = pmap[m]
                    preds_all[m].append(pv)
                    if store_episodes:
                        probe_slot_preds[m][(pi, t)] = pv

    y_arr = np.asarray(y_all, dtype=int)
    drift_arr = np.asarray(drift_all, dtype=bool)
    results: dict[str, Any] = {}
    for m in models:
        p_arr = np.asarray(preds_all[m], dtype=float)
        res = _binary_metrics(
            p_arr, y_arr, threshold=0.5, probe_days=total_unit_days,
            drift_mask=drift_arr,
            onset_episodes=episodes if store_episodes else None,
            preds_by_probe_slot=probe_slot_preds[m] if store_episodes else None,
            horizon_slots=horizon, step_minutes=step_minutes,
        )
        res["cpu_seconds"] = round(t_cpu[m], 4)
        results[m] = res
    return {
        "horizon_slots": horizon,
        "horizon_minutes": horizon * step_minutes,
        "unit_days": round(total_unit_days, 2),
        "n_eval": int(len(y_arr)),
        "positives": int(y_arr.sum()),
        "drift_slots": int(drift_arr.sum()),
        "models": results,
    }


def _evaluate_continuous_models(
    data: np.ndarray,
    probe_indices: list[int],
    horizon: int,
    *,
    eval_start: int,
    period_slots: int,
    lower: float = 0.0,
    upper: float | None = 1.0,
) -> dict[str, Any]:
    """Strictly causal continuous forecasting with adaptive conformal 90% intervals."""
    models = ("persistence", "holt_damped", "state_space_kalman", "seasonal_trend", "multivariate_peer_ridge")
    errs: dict[str, list[float]] = {m: [] for m in models}
    covs: dict[str, list[int]] = {m: [] for m in models}
    widths: dict[str, list[float]] = {m: [] for m in models}
    winklers: dict[str, list[float]] = {m: [] for m in models}

    finite_mask = np.isfinite(data)
    sum_all = np.nansum(np.where(finite_mask, data, 0.0), axis=0)
    cnt_all = finite_mask.sum(axis=0)

    def _proj(v: float) -> float:
        v = max(lower, v)
        if upper is not None:
            v = min(upper, v)
        return v

    for pi in probe_indices:
        row = data[pi]
        last: float | None = None
        # Holt damped state
        h_level = 0.0
        h_trend = 0.0
        h_init = False
        # Scalar Kalman local-level filter
        k_mean = 0.0
        k_var = 0.05
        k_q = 0.002
        k_r = 0.01
        k_init = False
        # Seasonal ring buffer
        season_buf: dict[int, deque[float]] = {p: deque(maxlen=6) for p in range(period_slots)}
        # Online RLS / ridge (3 features: 1, own_last, peer_mean)
        rls_w = np.array([0.0, 0.8, 0.2], dtype=float)
        rls_P = np.eye(3, dtype=float) * 5.0
        # Adaptive conformal residuals per model
        res_buf: dict[str, deque[float]] = {m: deque(maxlen=96) for m in models}
        alpha_aci: dict[str, float] = {m: 0.10 for m in models}
        pending: deque[tuple[int, dict[str, tuple[float, float, float]], np.ndarray]] = deque()

        for t in range(data.shape[1]):
            y = row[t]
            while pending and pending[0][0] <= t:
                tgt, pred_map, xvec = pending.popleft()
                if not np.isfinite(row[tgt]):
                    continue
                yt = float(row[tgt])
                for m, (est, lo, hi) in pred_map.items():
                    err = abs(yt - est)
                    hit = lo <= yt <= hi
                    res_buf[m].append(err)
                    alpha_aci[m] = max(0.01, min(0.30, alpha_aci[m] + 0.04 * (0.10 - float(not hit))))
                # Update RLS on matured target
                px = rls_P @ xvec
                denom = 0.995 + float(xvec @ px)
                gain = px / denom
                rls_w += gain * (yt - float(rls_w @ xvec))
                rls_P = (rls_P - np.outer(gain, px)) / 0.995
                # Cap covariance growth on long missing periods
                if float(np.trace(rls_P)) > 100.0:
                    rls_P *= 100.0 / float(np.trace(rls_P))

            if np.isfinite(y):
                yv = float(y)
                last = yv
                if not h_init:
                    h_level = yv
                    h_trend = 0.0
                    h_init = True
                else:
                    prev_l = h_level
                    h_level = 0.55 * yv + 0.45 * (h_level + 0.90 * h_trend)
                    h_trend = 0.25 * (h_level - prev_l) + 0.75 * 0.90 * h_trend
                if not k_init:
                    k_mean = yv
                    k_init = True
                else:
                    k_pred_var = k_var + k_q
                    kg = k_pred_var / (k_pred_var + k_r)
                    k_mean = k_mean + kg * (yv - k_mean)
                    k_var = (1.0 - kg) * k_pred_var
                season_buf[t % period_slots].append(yv)

            tgt = t + horizon
            if tgt >= data.shape[1] or last is None or not np.isfinite(y):
                continue

            other_cnt = int(cnt_all[t]) - 1
            peer_mean = float((sum_all[t] - last) / other_cnt) if other_cnt > 0 else last
            dsum = sum(0.90 ** j for j in range(1, horizon + 1))
            est_holt = _proj(h_level + dsum * h_trend)
            est_kal = _proj(k_mean)
            s_vals = season_buf[tgt % period_slots]
            est_seas = _proj(float(np.median(s_vals))) if len(s_vals) >= 2 else last
            xvec = np.array([1.0, last, peer_mean], dtype=float)
            est_rls = _proj(float(rls_w @ xvec))

            ests = {
                "persistence": last,
                "holt_damped": est_holt,
                "state_space_kalman": est_kal,
                "seasonal_trend": est_seas,
                "multivariate_peer_ridge": est_rls,
            }
            pred_map: dict[str, tuple[float, float, float]] = {}
            for m, est in ests.items():
                if len(res_buf[m]) >= 16:
                    arr = sorted(res_buf[m])
                    q_level = max(0.50, min(0.99, 1.0 - alpha_aci[m]))
                    idx = min(len(arr) - 1, max(0, math.ceil(q_level * (len(arr) + 1)) - 1))
                    rad = arr[idx]
                else:
                    rad = max(0.05, abs(est) * 0.1)
                lo, hi = _proj(est - rad), _proj(est + rad)
                pred_map[m] = (est, lo, hi)
            pending.append((tgt, pred_map, xvec))

            if tgt >= eval_start and np.isfinite(row[tgt]):
                yt = float(row[tgt])
                for m, (est, lo, hi) in pred_map.items():
                    errs[m].append(abs(yt - est))
                    covs[m].append(int(lo <= yt <= hi))
                    widths[m].append(hi - lo)
                    winklers[m].append((hi - lo) + 20.0 * max(0.0, lo - yt, yt - hi))

    out: dict[str, Any] = {}
    for m in models:
        n = len(errs[m])
        if n == 0:
            continue
        out[m] = {
            "n": n,
            "mae": round(float(np.mean(errs[m])), 5),
            "rmse": round(float(math.sqrt(np.mean(np.square(errs[m])))), 5),
            "coverage_90": round(float(np.mean(covs[m])), 4),
            "mean_width_90": round(float(np.mean(widths[m])), 5),
            "winkler_90": round(float(np.mean(winklers[m])), 5),
        }
    return out


def _load_secondary_series() -> list[tuple[str, np.ndarray, float, int, int, float | None]]:
    """Load real cached public operational time series for chronological transfer checks."""
    out: list[tuple[str, np.ndarray, float, int, int, float | None]] = []
    # 1. Metro Interstate Traffic Volume (hourly)
    tz = Path(".venv/xvi/traffic.zip")
    if tz.exists():
        with zipfile.ZipFile(tz) as z:
            raw_gz = z.read("Metro_Interstate_Traffic_Volume.csv.gz")
        text = gzip.decompress(raw_gz).decode("utf-8", errors="replace")
        vals = []
        for row in csv.DictReader(io.StringIO(text)):
            try:
                vals.append(float(row["traffic_volume"]))
            except (KeyError, ValueError):
                continue
            if len(vals) >= 4000:
                break
        if len(vals) >= 1000:
            arr = np.asarray(vals, dtype=float)[None, :]
            thr = float(np.quantile(arr[0, :1000], 0.90))
            out.append(("metro_traffic_hourly", arr, thr, 24, 60, None))
    # 2. Appliances Energy Prediction (10-min)
    az = Path(".venv/xvi/appliances.zip")
    if az.exists():
        with zipfile.ZipFile(az) as z:
            text = z.read("energydata_complete.csv").decode("utf-8", errors="replace")
        vals = []
        for row in csv.DictReader(io.StringIO(text)):
            try:
                vals.append(float(row["Appliances"]))
            except (KeyError, ValueError):
                continue
            if len(vals) >= 4000:
                break
        if len(vals) >= 1000:
            arr = np.asarray(vals, dtype=float)[None, :]
            thr = float(np.quantile(arr[0, :1000], 0.90))
            out.append(("appliances_energy_10min", arr, thr, 144, 10, None))
    # 3. Electricity Demand (.tsf half-hourly)
    dz = Path(".venv/g4/demand.zip")
    if dz.exists():
        with zipfile.ZipFile(dz) as z:
            text = z.read("elecdemand_dataset.tsf").decode("utf-8", errors="replace")
        data_lines = text.split("@data", 1)[-1].strip().splitlines()
        vals = []
        for line in data_lines:
            if ":" in line:
                nums = line.rsplit(":", 1)[-1].split(",")
                for s in nums[:4000]:
                    s = s.strip()
                    vals.append(np.nan if s in ("", "?") else float(s))
                break
        if len(vals) >= 1000:
            arr = np.asarray(vals, dtype=float)[None, :]
            thr = float(np.nanquantile(arr[0, :1000], 0.90))
            out.append(("elec_demand_30min", arr, thr, 48, 30, None))
    return out


def run_forecast_qualification(output_path: Path) -> dict[str, Any]:
    data, meta = load_ripe_atlas()
    dev_idx = list(range(8))
    test_idx = list(range(8, 32))

    # Minimal dev-only tuning over ewma_alpha on h=1 (probes 0..7 only!)
    best_alpha = 0.45
    best_brier = 1e9
    for cand_alpha in (0.25, 0.45, 0.65, 0.80):
        res_dev = _evaluate_event_models(
            data, dev_idx, 1,
            threshold_event=LOSS_EVENT_THRESHOLD, eval_start=WARMUP_SLOTS,
            period_slots=288, step_minutes=5,
            params={"ewma_alpha": cand_alpha, "lr": 0.05, "l2": 0.01, "hedge_eta": 4.0, "drift_delta": 0.02, "drift_lam": 8.0},
            store_episodes=False,
        )
        b = res_dev["models"]["ewma_hazard"]["brier"]
        if b < best_brier:
            best_brier = b
            best_alpha = cand_alpha

    params = {"ewma_alpha": best_alpha, "lr": 0.05, "l2": 0.01, "hedge_eta": 4.0, "drift_delta": 0.02, "drift_lam": 8.0}
    atlas_event: dict[str, Any] = {}
    atlas_cont: dict[str, Any] = {}
    for h in HORIZONS:
        ev = _evaluate_event_models(
            data, test_idx, h,
            threshold_event=LOSS_EVENT_THRESHOLD, eval_start=WARMUP_SLOTS,
            period_slots=288, step_minutes=5, params=params, store_episodes=True,
        )
        atlas_event[f"{h * 5}m"] = ev
        ct = _evaluate_continuous_models(
            data, test_idx, h,
            eval_start=WARMUP_SLOTS, period_slots=288, lower=0.0, upper=1.0,
        )
        atlas_cont[f"{h * 5}m"] = ct

    # Secondary real public datasets (chronological holdout: first 1000 warm-up/threshold, last 3000 eval)
    secondary: dict[str, Any] = {}
    for name, arr, thr, period, step_m, upper in _load_secondary_series():
        sec_ev = {}
        sec_ct = {}
        for h in (1, 3, 6):
            sec_ev[f"{h * step_m}m"] = _evaluate_event_models(
                arr, [0], h, threshold_event=thr, eval_start=1000,
                period_slots=period, step_minutes=step_m, params=params, store_episodes=True,
            )
            sec_ct[f"{h * step_m}m"] = _evaluate_continuous_models(
                arr, [0], h, eval_start=1000, period_slots=period, lower=0.0, upper=upper,
            )
        secondary[name] = {"threshold_dev_q90": round(thr, 4), "event": sec_ev, "continuous": sec_ct}

    report = {
        "protocol": "opsblaze-genesis-viii-forecast-v1",
        "dataset_meta": meta,
        "dev_tuned_params": params,
        "ripe_atlas_event_test": atlas_event,
        "ripe_atlas_continuous_test": atlas_cont,
        "secondary_public_transfer": secondary,
        "data_provenance": "Real public historical measurements ONLY; zero synthetic fabrication.",
        "promotion_eligible": False,
        "script_sha256": hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    rep = run_forecast_qualification(Path(".venv/g8/forecast_results.json"))
    print("RIPE Atlas dev-tuned params:", rep["dev_tuned_params"])
    for h_key, blk in rep["ripe_atlas_event_test"].items():
        print(f"=== RIPE Atlas Event h={h_key} (n={blk['n_eval']}, pos={blk['positives']}, drift={blk['drift_slots']}) ===")
        for m, r in blk["models"].items():
            print(
                f"  {m:22s} Brier={r['brier']:.5f} ECE={r['ece_10bin']:.5f} PR-AUC={r['pr_auc']} "
                f"P={r['precision']} R={r['recall']} F1={r['f1']} FA/d={r['false_alerts_per_unit_day']:.2f} "
                f"miss={r['missed_episodes']}/{r['total_episodes']} lead={r['mean_lead_min']}m"
            )
    for h_key, blk in rep["ripe_atlas_continuous_test"].items():
        print(f"=== RIPE Atlas Continuous h={h_key} ===")
        for m, r in blk.items():
            print(f"  {m:24s} MAE={r['mae']:.5f} RMSE={r['rmse']:.5f} Cov90={r['coverage_90']:.4f} W={r['mean_width_90']:.5f} Wink={r['winkler_90']:.5f}")
    for dname, dblk in rep["secondary_public_transfer"].items():
        first_h = next(iter(dblk["event"]))
        blk = dblk["event"][first_h]
        print(f"=== Secondary {dname} h={first_h} (n={blk['n_eval']}, pos={blk['positives']}) ===")
        for m in ("persistence", "trailing_prevalence", "markov_transition", "logistic_hazard", "ensemble_calibrated"):
            r = blk["models"][m]
            print(f"  {m:22s} Brier={r['brier']:.5f} ECE={r['ece_10bin']:.5f} F1={r['f1']} PR-AUC={r['pr_auc']}")
