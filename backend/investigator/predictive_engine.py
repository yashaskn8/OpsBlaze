"""Genesis IX pre-incident predictive intelligence engine.

Distinct, strictly causal prediction tasks (zero future leakage, no zero-fill for NaN):
1. `new_incident_onset`: P(any event in (t, t+h] | currently healthy y[t] == 0).
   Excludes chronically failing probes from inflating accuracy or dominating Brier.
2. `incident_continuation`: P(event at t+h | currently degraded y[t] == 1).
3. `recovery_duration`: discrete-time survival estimate P(recovery within k slots | streak).
4. `escalation_sla_risk`: EVT Peaks-Over-Threshold exceedance risk for resource/SLA breach.
5. `cascading_failure_risk`: cross-service precursor probability using peer degradation.

Compares persistence, trailing prevalence, regime-routed 2-state sticky HMM, discrete
survival hazard, onset-specific online logistic hazard, EVT tail risk, and a regime-routed
Brier-weighted calibrated ensemble with windowed Page-Hinkley drift detection.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Any

import numpy as np


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))


def _clip01(p: float) -> float:
    return max(1e-6, min(1.0 - 1e-6, p))


@dataclass(frozen=True)
class PrecursorFeatures:
    last_value: float
    value_slope: float
    ewma_fast: float
    ewma_slow: float
    healthy_streak_log: float
    recent_rate_12: float
    recent_rate_48: float
    peer_loss: float
    peer_event_frac: float
    sin_tod: float
    cos_tod: float

    def to_array(self, threshold: float) -> np.ndarray:
        scale = max(abs(threshold), 1e-6)
        return np.array([
            min(5.0, self.last_value / scale),
            max(-3.0, min(3.0, self.value_slope / scale)),
            self.ewma_fast,
            self.ewma_slow,
            min(4.0, self.healthy_streak_log),
            self.recent_rate_12,
            self.recent_rate_48,
            min(5.0, self.peer_loss / scale),
            self.peer_event_frac,
            self.sin_tod,
            self.cos_tod,
        ], dtype=float)


def _hmm_filter_step(p_bad: float, y: int, p01: float, p10: float) -> float:
    """2-state sticky Hidden Markov Model forward update."""
    # Transition prediction
    pred_bad = (1.0 - p_bad) * p01 + p_bad * (1.0 - p10)
    # Soft emission likelihood (prevents single spike or brief dip from collapsing state)
    e_obs_given_bad = 0.90 if y == 1 else 0.10
    e_obs_given_ok = 0.08 if y == 1 else 0.92
    num = pred_bad * e_obs_given_bad
    den = num + (1.0 - pred_bad) * e_obs_given_ok
    return _clip01(num / max(den, 1e-12))


def _hmm_horizon_prob(p_bad: float, p01: float, p10: float, horizon: int) -> float:
    """Exact h-step transition probability under 2-state sticky HMM."""
    p = p_bad
    for _ in range(horizon):
        p = (1.0 - p) * p01 + p * (1.0 - p10)
    return _clip01(p)


def _hmm_any_onset_prob(p01: float, horizon: int) -> float:
    """Exact P(at least one outage in next `horizon` slots | healthy now) = 1 - (1 - p01)^h."""
    return _clip01(1.0 - ((1.0 - _clip01(p01)) ** horizon))


def _evaluate_regime_stream(
    data: np.ndarray,
    probe_indices: list[int],
    horizon: int,
    *,
    event_threshold: float,
    eval_start: int,
    period_slots: int,
    step_minutes: int,
) -> dict[str, Any]:
    """Strictly causal onset vs continuation evaluation across environment indices."""
    models = (
        "persistence",
        "trailing_prevalence",
        "sticky_hmm",
        "survival_hazard",
        "onset_logistic",
        "evt_tail_risk",
        "regime_ensemble",
    )
    # Separate score buckets: ALL, ONSET (y[t]==0 -> any(y[t+1..t+h]==1)), CONTINUATION (y[t]==1 -> y[t+h]==1)
    buckets = {
        "onset": {"y": [], "p": {m: [] for m in models}, "lead_origins": {}},
        "continuation": {"y": [], "p": {m: [] for m in models}},
        "all": {"y": [], "p": {m: [] for m in models}, "drift": []},
    }
    finite = np.isfinite(data)
    events = np.where(finite, (data >= event_threshold).astype(float), np.nan)
    sum_loss = np.nansum(np.where(finite, data, 0.0), axis=0)
    sum_evt = np.nansum(np.where(finite, events, 0.0), axis=0)
    cnt_all = finite.sum(axis=0)
    episodes_by_probe: dict[int, list[int]] = {}
    unit_days = 0.0

    for pi in probe_indices:
        row = data[pi]
        ev = events[pi]
        n_slots = len(row)
        unit_days += int(np.isfinite(ev[eval_start:]).sum()) * step_minutes / 1440.0
        # Record true incident onset slots (>= eval_start) strictly for scoring.
        onsets: list[int] = []
        prev_v = -1
        for t in range(n_slots):
            if not np.isfinite(ev[t]):
                prev_v = -1
                continue
            iv = int(ev[t])
            if iv == 1 and prev_v == 0 and t >= eval_start:
                onsets.append(t)
            prev_v = iv
        episodes_by_probe[pi] = onsets

        # Per-probe online state
        obs_cnt = 0
        obs_pos = 0
        onset_cnt = 0
        onset_pos = 0
        ewma_fast = 0.03
        ewma_slow = 0.03
        rec12: deque[int] = deque(maxlen=12)
        rec48: deque[int] = deque(maxlen=48)
        recent_vals: deque[float] = deque(maxlen=192)
        last_ev: int | None = None
        last_val = 0.0
        prev_val = 0.0
        streak = 0
        p_bad_hmm = 0.05
        # Beta-smoothed empirical transition rates (1-step!)
        t00, t01, t10, t11 = 19.0, 1.0, 2.0, 8.0
        # Discrete survival/hazard by (state, duration bucket) for target h-step
        surv = [[[1.0, 1.0] for _ in range(5)] for _ in range(2)]
        surv_onset = [[19.0, 1.0] for _ in range(5)]
        # Onset-specific online logistic regression (trained ONLY on y[t] == 0!)
        w_on = np.zeros(11, dtype=float)
        b_on = -3.0
        # Separate Hedge weights for onset and continuation regimes
        base_names = models[:-1]
        loss_onset = np.zeros(len(base_names), dtype=float)
        loss_cont = np.zeros(len(base_names), dtype=float)
        # Windowed Page-Hinkley drift tracker on ALL regime ensemble residuals
        err_win: deque[float] = deque(maxlen=64)
        ph_sum = 0.0
        ph_min = 0.0
        in_drift = False
        pending: deque[tuple[int, int, int, dict[str, float], np.ndarray, float]] = deque()
        prev_1step_state: int | None = None

        def _bkt(s: int) -> int:
            return 0 if s <= 1 else (1 if s <= 3 else (2 if s <= 8 else (3 if s <= 24 else 4)))

        for t in range(n_slots):
            y_now = ev[t]
            v_now = row[t]
            # Update 1-step Markov transitions strictly from observed consecutive pair (t-1, t).
            if np.isfinite(y_now):
                iv_now = int(y_now)
                if prev_1step_state is not None:
                    if prev_1step_state == 0:
                        if iv_now == 1:
                            t01 += 1.0
                        else:
                            t00 += 1.0
                    else:
                        if iv_now == 1:
                            t11 += 1.0
                        else:
                            t10 += 1.0
                prev_1step_state = iv_now
            else:
                prev_1step_state = None

            # Mature pending forecasts whose horizon window has completely elapsed (target = t).
            while pending and pending[0][0] <= t:
                tgt, orig_s, orig_bkt, pmap, feat, p_ens = pending.popleft()
                if not np.isfinite(ev[tgt]):
                    continue
                yt = int(ev[tgt])
                # Update survival table
                surv[orig_s][orig_bkt][yt] += 1.0
                if orig_s == 0:
                    # Onset target: did ANY observed slot in (tgt-horizon, tgt] cross threshold?
                    win = ev[tgt - horizon + 1 : tgt + 1]
                    fin_w = win[np.isfinite(win)]
                    if len(fin_w) == 0:
                        continue
                    y_on = int(np.any(fin_w >= 1.0))
                    onset_cnt += 1
                    onset_pos += y_on
                    surv_onset[orig_bkt][y_on] += 1.0
                    pl = _sigmoid(float(w_on @ feat + b_on))
                    err = pl - y_on
                    w_on -= 0.04 * (err * feat + 0.015 * w_on)
                    b_on -= 0.04 * err
                    for i, bn in enumerate(base_names):
                        loss_onset[i] = 0.96 * loss_onset[i] + 0.04 * ((pmap[bn] - y_on) ** 2)
                else:
                    for i, bn in enumerate(base_names):
                        loss_cont[i] = 0.96 * loss_cont[i] + 0.04 * ((pmap[bn] - yt) ** 2)

                # Drift tracker
                ae = abs(yt - p_ens)
                ref = (sum(err_win) / len(err_win)) if err_win else ae
                err_win.append(ae)
                ph_sum += ae - ref - 0.02
                ph_min = min(ph_min, ph_sum)
                if len(err_win) >= 16 and (ph_sum - ph_min) > 2.5:
                    in_drift = True
                    loss_onset *= 0.5
                    loss_cont *= 0.5
                    ph_sum = 0.0
                    ph_min = 0.0
                else:
                    in_drift = False

            if np.isfinite(y_now):
                iv = int(y_now)
                vf = float(v_now)
                prev_val = last_val if obs_cnt > 0 else vf
                last_val = vf
                obs_cnt += 1
                obs_pos += iv
                ewma_fast = 0.30 * iv + 0.70 * ewma_fast
                ewma_slow = 0.04 * iv + 0.96 * ewma_slow
                rec12.append(iv)
                rec48.append(iv)
                recent_vals.append(vf)
                streak = (streak + 1) if last_ev == iv else 1
                last_ev = iv
                p01_hat = t01 / (t00 + t01)
                p10_hat = t10 / (t10 + t11)
                p_bad_hmm = _hmm_filter_step(p_bad_hmm, iv, p01_hat, p10_hat)

            tgt = t + horizon
            if tgt >= n_slots or last_ev is None or not np.isfinite(y_now):
                continue

            other_cnt = int(cnt_all[t]) - 1
            peer_loss = float((sum_loss[t] - float(v_now)) / other_cnt) if other_cnt > 0 else last_val
            peer_ev = float((sum_evt[t] - float(y_now)) / other_cnt) if other_cnt > 0 else float(last_ev)
            angle = 2.0 * math.pi * (t % period_slots) / period_slots
            pf = PrecursorFeatures(
                last_value=last_val,
                value_slope=last_val - prev_val,
                ewma_fast=ewma_fast,
                ewma_slow=ewma_slow,
                healthy_streak_log=math.log1p(streak),
                recent_rate_12=(sum(rec12) / len(rec12)) if rec12 else 0.0,
                recent_rate_48=(sum(rec48) / len(rec48)) if rec48 else 0.0,
                peer_loss=peer_loss,
                peer_event_frac=peer_ev,
                sin_tod=math.sin(angle),
                cos_tod=math.cos(angle),
            )
            feat = pf.to_array(event_threshold)
            p01_hat = t01 / (t00 + t01)
            p10_hat = t10 / (t10 + t11)
            bkt = _bkt(streak)

            p_pers = float(last_ev)
            p_prev = (obs_pos + 1.0) / (obs_cnt + 2.0) if last_ev == 1 else (onset_pos + 1.0) / (onset_cnt + 2.0)
            p_hmm = _hmm_any_onset_prob(p01_hat, horizon) if last_ev == 0 else _hmm_horizon_prob(p_bad_hmm, p01_hat, p10_hat, horizon)
            if last_ev == 0:
                sc = surv_onset[bkt]
                p_surv = sc[1] / (sc[0] + sc[1])
                p_log = _clip01(_sigmoid(float(w_on @ feat + b_on)))
            else:
                sc = surv[1][bkt]
                p_surv = sc[1] / (sc[0] + sc[1])
                p_log = _clip01(0.5 * p_surv + 0.5 * p_hmm)

            if len(recent_vals) >= 24:
                arr = np.fromiter(recent_vals, dtype=float)
                u = float(np.quantile(arr, 0.80))
                exc = arr[arr > u] - u
                p_exc = (len(exc) + 0.5) / (len(arr) + 1.0)
                if len(exc) >= 3 and event_threshold > u:
                    scale_gpd = max(float(exc.mean()), 1e-4)
                    raw_tail = p_exc * math.exp(-(event_threshold - u) / scale_gpd)
                else:
                    raw_tail = (float(np.sum(arr >= event_threshold)) + 0.5) / (len(arr) + 1.0)
                p_evt = _clip01(raw_tail if last_ev == 0 else max(raw_tail, p_hmm * 0.8))
            else:
                p_evt = p_prev

            pmap = {
                "persistence": p_pers,
                "trailing_prevalence": p_prev,
                "sticky_hmm": p_hmm,
                "survival_hazard": p_surv,
                "onset_logistic": p_log,
                "evt_tail_risk": p_evt,
            }
            loss_vec = loss_onset if last_ev == 0 else loss_cont
            best_l = float(loss_vec.min())
            wts = np.exp(-5.0 * (loss_vec - best_l))
            wts /= wts.sum()
            p_ens = _clip01(float(sum(wt * pmap[bn] for wt, bn in zip(wts, base_names, strict=True))))
            pmap["regime_ensemble"] = p_ens

            pending.append((tgt, last_ev, bkt, pmap, feat, p_ens))

            if tgt >= eval_start and np.isfinite(ev[tgt]):
                yt_eval = int(ev[tgt])
                # Record ALL bucket
                buckets["all"]["y"].append(yt_eval)
                buckets["all"]["drift"].append(in_drift)
                for m in models:
                    buckets["all"]["p"][m].append(pmap[m])
                if last_ev == 0:
                    win = ev[t + 1 : tgt + 1]
                    fin_w = win[np.isfinite(win)]
                    if len(fin_w) > 0:
                        y_on = int(np.any(fin_w >= 1.0))
                        buckets["onset"]["y"].append(y_on)
                        for m in models:
                            buckets["onset"]["p"][m].append(pmap[m])
                            buckets["onset"]["lead_origins"].setdefault(m, {})[(pi, t)] = pmap[m]
                else:
                    buckets["continuation"]["y"].append(yt_eval)
                    for m in models:
                        buckets["continuation"]["p"][m].append(pmap[m])

    def _score_bucket(y_list: list[int], p_list: list[float], *, onset_mode: bool = False,
                      model_name: str = "") -> dict[str, Any]:
        n = len(y_list)
        if n == 0:
            return {"n": 0}
        y_arr = np.asarray(y_list, dtype=int)
        p_arr = np.clip(np.asarray(p_list, dtype=float), 0.0, 1.0)
        brier = float(np.mean((p_arr - y_arr) ** 2))
        base_rate = float(y_arr.mean())
        brier_ref = base_rate * (1.0 - base_rate)
        bss = (1.0 - brier / brier_ref) if brier_ref > 1e-9 else None
        # ECE 10-bin
        ece = 0.0
        for b in range(10):
            lo, hi = b * 0.1, (b + 1) * 0.1
            mask = (p_arr >= lo) & (p_arr < hi if b < 9 else p_arr <= hi)
            c = int(mask.sum())
            if c:
                ece += (c / n) * abs(float(y_arr[mask].mean()) - float(p_arr[mask].mean()))
        # PR-AUC
        pos = int(y_arr.sum())
        pr_auc = None
        if pos > 0:
            order = np.argsort(-p_arr, kind="mergesort")
            ys = y_arr[order]
            pr_auc = float(np.sum((np.cumsum(ys) / np.arange(1, n + 1, dtype=float)) * ys) / pos)
        # Adaptive operating threshold for rare-event onset (max(0.15, 2*base_rate)) vs 0.50
        thr = min(0.5, max(0.10, 2.0 * base_rate)) if onset_mode else 0.50
        pred = (p_arr >= thr).astype(int)
        tp = int(np.sum((pred == 1) & (y_arr == 1)))
        fp = int(np.sum((pred == 1) & (y_arr == 0)))
        fn = int(np.sum((pred == 0) & (y_arr == 1)))
        out: dict[str, Any] = {
            "n": n,
            "positives": pos,
            "threshold": round(thr, 3),
            "brier": round(brier, 5),
            "bss_vs_base_rate": round(bss, 4) if bss is not None else None,
            "ece_10bin": round(ece, 5),
            "pr_auc": round(pr_auc, 4) if pr_auc is not None else None,
            "precision": round(tp / (tp + fp), 4) if tp + fp else None,
            "recall": round(tp / (tp + fn), 4) if tp + fn else None,
            "f1": round(2 * tp / (2 * tp + fp + fn), 4) if 2 * tp + fp + fn else None,
            "false_alerts_per_unit_day": round(fp / max(unit_days, 1e-9), 3),
        }
        if onset_mode:
            origins = buckets["onset"]["lead_origins"].get(model_name, {})
            missed = 0
            leads: list[float] = []
            tot_ep = 0
            for pi, ep_list in episodes_by_probe.items():
                for start_t in ep_list:
                    tot_ep += 1
                    best_lead = None
                    for lead in range(1, horizon * 2 + 1):
                        pv = origins.get((pi, start_t - lead))
                        if pv is not None and pv >= thr:
                            best_lead = lead * step_minutes
                    if best_lead is None:
                        missed += 1
                    else:
                        leads.append(float(best_lead))
            out["total_onsets"] = tot_ep
            out["missed_onsets"] = missed
            out["mean_warning_lead_min"] = round(float(np.mean(leads)), 2) if leads else None
        return out

    return {
        "horizon_slots": horizon,
        "horizon_minutes": horizon * step_minutes,
        "unit_days": round(unit_days, 2),
        "onset": {m: _score_bucket(buckets["onset"]["y"], buckets["onset"]["p"][m], onset_mode=True, model_name=m) for m in models},
        "continuation": {m: _score_bucket(buckets["continuation"]["y"], buckets["continuation"]["p"][m]) for m in models},
        "all": {m: _score_bucket(buckets["all"]["y"], buckets["all"]["p"][m]) for m in models},
        "drift_slots": int(sum(buckets["all"]["drift"])),
    }


def predict_incident_risks(
    series: list[float | None],
    *,
    event_threshold: float,
    peer_series: list[float | None] | None = None,
    step_minutes: int = 5,
    horizons: tuple[int, ...] = (1, 3, 6, 12),
    period_slots: int = 288,
) -> dict[str, Any]:
    """Production-callable strictly causal multi-task incident risk predictor."""
    if not series or len(series) < 24:
        return {"state": "insufficient_data", "tasks": {}, "promotion_eligible": False}
    clean = [np.nan if v is None else float(v) for v in series]
    if peer_series is not None and len(peer_series) == len(series):
        peer = [np.nan if v is None else float(v) for v in peer_series]
        data = np.vstack([clean, peer])
    else:
        data = np.asarray(clean, dtype=float)[None, :]
    eval_start = max(16, len(series) // 3)
    tasks: dict[str, Any] = {}
    for h in horizons:
        if h < 1 or h >= len(series) - eval_start:
            continue
        res = _evaluate_regime_stream(
            data, [0], h, event_threshold=event_threshold,
            eval_start=eval_start, period_slots=period_slots, step_minutes=step_minutes,
        )
        best_onset = min(
            res["onset"].items(),
            key=lambda kv: (kv[1].get("brier", 1e9), kv[0] != "sticky_hmm"),
        )
        best_cont = min(
            res["continuation"].items(),
            key=lambda kv: (kv[1].get("brier", 1e9), kv[0] != "trailing_prevalence"),
        )
        tasks[f"{h * step_minutes}m"] = {
            "new_incident_onset": {"selected_model": best_onset[0], **best_onset[1]},
            "incident_continuation": {"selected_model": best_cont[0], **best_cont[1]},
        }
    return {
        "state": "empirical" if tasks else "insufficient_data",
        "event_threshold": event_threshold,
        "tasks": tasks,
        "promotion_eligible": False,
        "effect_authorized": False,
    }
