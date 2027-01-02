"""Genesis X pre-incident predictive intelligence engine.

Distinct, strictly causal prediction tasks (zero future leakage, no zero-fill for NaN):
1. `new_incident_onset`: P(any event in (t, t+h] | currently healthy y[t] == 0).
   Excludes chronically failing probes from inflating accuracy or dominating Brier.
2. `incident_continuation`: P(event at t+h | currently degraded y[t] == 1).
3. `recovery_duration`: discrete-time survival estimate P(recovery within k slots | streak).
4. `escalation_sla_risk`: EVT Peaks-Over-Threshold exceedance risk for resource/SLA breach.
5. `cascading_failure_risk`: cross-service precursor probability using peer degradation.

Genesis X additions:
- `hawkes_process`: dual-kernel discrete self-exciting intensity lambda(t) = mu + a1*E1 + a2*E2.
- `bocpd`: Adams-MacKay (2007) Beta-Bernoulli Bayesian Online Change-Point Detection (bounded R_max=96).
- `hsmm_hazard`: Hidden Semi-Markov renewal dwell-time hazard conditioned on gap since last event.
- `cusum_glr`: Sequential Page/CUSUM likelihood-ratio detector mapped online to calibrated probability.
- `cross_probe_precursor`: contemporaneous + lagged peer outage intensity precursor model.
- `regime_ensemble_x`: regime-routed Brier Hedge ensemble over all 11 base predictors.
- Strict in-horizon warning lead-time audit: credits ONLY warnings fired at `1 <= lead <= horizon`.
  Extended `2 * horizon` warnings are reported separately as `extended_2h_episode_recall`.
- Separates predictable precursor-present onsets (local/peer event in prior 12 slots) from
  cold-start isolated onsets with zero observable precursor history.
- Conformalized time-to-event lower-bound summary.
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
    pred_bad = (1.0 - p_bad) * p01 + p_bad * (1.0 - p10)
    e_obs_given_bad = 0.90 if y == 1 else 0.10
    e_obs_given_ok = 0.08 if y == 1 else 0.92
    num = pred_bad * e_obs_given_bad
    den = num + (1.0 - pred_bad) * e_obs_given_ok
    return _clip01(num / max(den, 1e-12))


def _hmm_horizon_prob(p_bad: float, p01: float, p10: float, horizon: int) -> float:
    p = p_bad
    for _ in range(horizon):
        p = (1.0 - p) * p01 + p * (1.0 - p10)
    return _clip01(p)


def _hmm_any_onset_prob(p01: float, horizon: int) -> float:
    return _clip01(1.0 - ((1.0 - _clip01(p01)) ** horizon))


class _BetaBernoulliBOCPD:
    """Bounded Adams-MacKay (2007) Bayesian Online Change-Point Detection."""

    def __init__(self, *, hazard_rate: float = 1.0 / 96.0, alpha0: float = 0.5, beta0: float = 19.5, max_run: int = 96) -> None:
        self.h = hazard_rate
        self.alpha0 = alpha0
        self.beta0 = beta0
        self.max_run = max_run
        self.run_probs = np.array([1.0], dtype=float)
        self.alphas = np.array([alpha0], dtype=float)
        self.betas = np.array([beta0], dtype=float)

    def predict_one_step(self) -> float:
        pred_r = self.alphas / (self.alphas + self.betas)
        return _clip01(float(np.dot(self.run_probs, pred_r)))

    def update(self, y: int) -> float:
        pred_r = self.alphas / (self.alphas + self.betas)
        lik = pred_r if y == 1 else (1.0 - pred_r)
        growth = self.run_probs * lik * (1.0 - self.h)
        cp = float(np.sum(self.run_probs * lik * self.h))
        new_probs = np.empty(min(len(growth) + 1, self.max_run), dtype=float)
        new_probs[0] = cp
        keep = len(new_probs) - 1
        new_probs[1:] = growth[:keep]
        if len(growth) > keep:
            new_probs[-1] += float(growth[keep:].sum())
        total = float(new_probs.sum())
        self.run_probs = new_probs / total if total > 1e-18 else np.array([1.0], dtype=float)

        new_a = np.empty(len(new_probs), dtype=float)
        new_b = np.empty(len(new_probs), dtype=float)
        new_a[0] = self.alpha0
        new_b[0] = self.beta0
        new_a[1:] = self.alphas[:keep] + (1.0 if y == 1 else 0.0)
        new_b[1:] = self.betas[:keep] + (0.0 if y == 1 else 1.0)
        self.alphas = new_a
        self.betas = new_b
        return self.predict_one_step()


def _gap_bucket(gap: int) -> int:
    """Renewal dwell-time bucket for Hidden Semi-Markov hazard."""
    if gap <= 1:
        return 0
    if gap <= 3:
        return 1
    if gap <= 6:
        return 2
    if gap <= 12:
        return 3
    if gap <= 24:
        return 4
    if gap <= 48:
        return 5
    return 6


def _observed_onset_window(window: np.ndarray) -> int | None:
    """Return an observed event, a fully observed non-event, or unknown.

    Missing observations cannot establish absence. An observed event suffices
    for the existential horizon outcome even when its endpoint is missing.
    """
    finite = np.isfinite(window)
    if np.any(finite & (window >= 1.0)):
        return 1
    if window.size and finite.all():
        return 0
    return None


def _evaluate_regime_stream(
    data: np.ndarray,
    probe_indices: list[int],
    horizon: int,
    *,
    event_threshold: float,
    eval_start: int,
    period_slots: int,
    step_minutes: int,
    fixed_threshold: float = 0.10,
) -> dict[str, Any]:
    """Strictly causal onset vs continuation evaluation across environment indices."""
    g9_bases = (
        "persistence",
        "trailing_prevalence",
        "sticky_hmm",
        "survival_hazard",
        "onset_logistic",
        "evt_tail_risk",
    )
    g10_new = (
        "hawkes_process",
        "bocpd",
        "hsmm_hazard",
        "cusum_glr",
        "cross_probe_precursor",
    )
    base_names = g9_bases + g10_new
    models = (*base_names, "regime_ensemble", "regime_ensemble_x")

    buckets: dict[str, Any] = {
        "onset": {"y": [], "has_precursor": [], "p": {m: [] for m in models}, "lead_origins": {}},
        "continuation": {"y": [], "p": {m: [] for m in models}},
        "all": {"y": [], "p": {m: [] for m in models}, "drift": []},
    }
    finite = np.isfinite(data)
    events = np.where(finite, (data >= event_threshold).astype(float), np.nan)
    sum_loss = np.nansum(np.where(finite, data, 0.0), axis=0)
    sum_evt = np.nansum(np.where(finite, events, 0.0), axis=0)
    cnt_all = finite.sum(axis=0)
    episodes_by_probe: dict[int, list[tuple[int, bool]]] = {}
    inter_event_gaps: list[int] = []
    unit_days = 0.0

    for pi in probe_indices:
        row = data[pi]
        ev = events[pi]
        n_slots = len(row)
        unit_days += int(np.isfinite(ev[eval_start:]).sum()) * step_minutes / 1440.0
        # Record true incident onset slots (>= eval_start) & precursor-presence flag strictly for scoring.
        onsets: list[tuple[int, bool]] = []
        prev_v = -1
        last_ev_idx_score = -10**9
        for t in range(n_slots):
            if not np.isfinite(ev[t]):
                prev_v = -1
                continue
            iv = int(ev[t])
            if iv == 1 and prev_v == 0 and t >= eval_start:
                local_recent = (t - last_ev_idx_score) <= 12
                peer_recent = False
                if data.shape[0] > 1:
                    lo_p = max(0, t - 12)
                    other_ev = sum_evt[lo_p:t] - np.where(np.isfinite(ev[lo_p:t]), ev[lo_p:t], 0.0)
                    peer_recent = bool(np.any(other_ev > 0.5))
                onsets.append((t, local_recent or peer_recent))
            if iv == 1:
                if last_ev_idx_score >= 0:
                    inter_event_gaps.append(t - last_ev_idx_score)
                last_ev_idx_score = t
            prev_v = iv
        episodes_by_probe[pi] = onsets

        obs_cnt = obs_pos = onset_cnt = onset_pos = 0
        ewma_fast = ewma_slow = 0.03
        rec12: deque[int] = deque(maxlen=12)
        rec48: deque[int] = deque(maxlen=48)
        recent_vals: deque[float] = deque(maxlen=192)
        last_ev: int | None = None
        last_val = prev_val = 0.0
        streak = 0
        gap_since_event = 999
        p_bad_hmm = 0.05
        t00, t01, t10, t11 = 19.0, 1.0, 2.0, 8.0
        surv = [[[1.0, 1.0] for _ in range(5)] for _ in range(2)]
        surv_onset = [[19.0, 1.0] for _ in range(5)]
        # HSMM empirical renewal hazard by time-since-last-event bucket.
        hsmm_tbl = [[19.0, 1.0] for _ in range(7)]

        # Dual-kernel Hawkes state + online logistic parameters (fitted strictly on matured y[t]==0).
        hk_fast = 0.0
        hk_slow = 0.0
        hk_decay_fast = math.exp(-1.0 / 3.0)
        hk_decay_slow = math.exp(-1.0 / 12.0)
        hk_w = np.array([1.2, 0.7], dtype=float)
        hk_b = -4.2

        # BOCPD state.
        bocpd = _BetaBernoulliBOCPD(hazard_rate=1.0 / 96.0, alpha0=0.4, beta0=19.6, max_run=96)
        p_bocpd_1 = bocpd.predict_one_step()

        # CUSUM sequential likelihood-ratio tracker mapped online via logistic.
        cusum_stat = 0.0
        cusum_w = 0.8
        cusum_b = -4.0

        # Cross-probe precursor tracker (contemporaneous + lagged peer burst).
        peer_ema = 0.0
        xp_w = np.array([1.0, 0.8], dtype=float)
        xp_b = -4.2

        # Onset-specific online logistic regression (G9 feature set).
        w_on = np.zeros(11, dtype=float)
        b_on = -3.0

        # Separate Hedge losses for G9 6-model ensemble vs G10 11-model ensemble.
        loss_onset_g9 = np.zeros(len(g9_bases), dtype=float)
        loss_cont_g9 = np.zeros(len(g9_bases), dtype=float)
        loss_onset_x = np.zeros(len(base_names), dtype=float)
        loss_cont_x = np.zeros(len(base_names), dtype=float)

        err_win: deque[float] = deque(maxlen=64)
        ph_sum = ph_min = 0.0
        in_drift = False
        # Store compact tuples in pending maturation queue (strictly causal!).
        pending: deque[tuple[int, int, int, int, dict[str, float], np.ndarray, float, float, float, float, float, float]] = deque()
        prev_1step_state: int | None = None

        def _bkt(s: int) -> int:
            return 0 if s <= 1 else (1 if s <= 3 else (2 if s <= 8 else (3 if s <= 24 else 4)))

        for t in range(n_slots):
            y_now = ev[t]
            v_now = row[t]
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
                p_bocpd_1 = bocpd.update(iv_now)
            else:
                prev_1step_state = None

            # Mature pending forecasts whose target window has fully elapsed (tgt <= t).
            while pending and pending[0][0] <= t:
                tgt, orig_s, orig_bkt, orig_gbkt, pmap, feat, p_ens_x, o_hkf, o_hks, o_cu, o_pe, o_pe_now = pending.popleft()
                yt = int(ev[tgt]) if np.isfinite(ev[tgt]) else None
                if yt is not None:
                    surv[orig_s][orig_bkt][yt] += 1.0
                if orig_s == 0:
                    y_on = _observed_onset_window(ev[tgt - horizon + 1 : tgt + 1])
                    if y_on is None:
                        continue
                    onset_cnt += 1
                    onset_pos += y_on
                    surv_onset[orig_bkt][y_on] += 1.0
                    hsmm_tbl[orig_gbkt][y_on] += 1.0
                    # Onset logistic update (G9).
                    pl = _sigmoid(float(w_on @ feat + b_on))
                    err = pl - y_on
                    w_on -= 0.04 * (err * feat + 0.015 * w_on)
                    b_on -= 0.04 * err
                    # Hawkes dual-kernel onset update.
                    hk_vec = np.array([o_hkf, o_hks], dtype=float)
                    e_hk = _sigmoid(float(hk_w @ hk_vec + hk_b)) - y_on
                    hk_w -= 0.05 * (e_hk * hk_vec + 0.01 * hk_w)
                    hk_b -= 0.05 * e_hk
                    hk_w = np.maximum(0.0, hk_w)  # Non-negative self-excitation invariant!
                    # CUSUM onset calibration update.
                    e_cu = _sigmoid(cusum_w * o_cu + cusum_b) - y_on
                    cusum_w = max(0.0, cusum_w - 0.05 * (e_cu * o_cu + 0.01 * cusum_w))
                    cusum_b -= 0.05 * e_cu
                    # Cross-probe precursor onset update.
                    xp_vec = np.array([o_pe_now, o_pe], dtype=float)
                    e_xp = _sigmoid(float(xp_w @ xp_vec + xp_b)) - y_on
                    xp_w -= 0.05 * (e_xp * xp_vec + 0.01 * xp_w)
                    xp_b -= 0.05 * e_xp
                    xp_w = np.maximum(0.0, xp_w)

                    for i, bn in enumerate(g9_bases):
                        loss_onset_g9[i] = 0.96 * loss_onset_g9[i] + 0.04 * ((pmap[bn] - y_on) ** 2)
                    for i, bn in enumerate(base_names):
                        loss_onset_x[i] = 0.96 * loss_onset_x[i] + 0.04 * ((pmap[bn] - y_on) ** 2)
                else:
                    if yt is None:
                        continue
                    for i, bn in enumerate(g9_bases):
                        loss_cont_g9[i] = 0.96 * loss_cont_g9[i] + 0.04 * ((pmap[bn] - yt) ** 2)
                    for i, bn in enumerate(base_names):
                        loss_cont_x[i] = 0.96 * loss_cont_x[i] + 0.04 * ((pmap[bn] - yt) ** 2)

                if yt is None:
                    continue
                ae = abs(yt - p_ens_x)
                ref = (sum(err_win) / len(err_win)) if err_win else ae
                err_win.append(ae)
                ph_sum += ae - ref - 0.02
                ph_min = min(ph_min, ph_sum)
                if len(err_win) >= 16 and (ph_sum - ph_min) > 2.5:
                    in_drift = True
                    loss_onset_g9 *= 0.5
                    loss_cont_g9 *= 0.5
                    loss_onset_x *= 0.5
                    loss_cont_x *= 0.5
                    ph_sum = 0.0
                    ph_min = 0.0
                else:
                    in_drift = False

            other_cnt = int(cnt_all[t]) - (1 if np.isfinite(y_now) else 0)
            peer_loss = float((sum_loss[t] - (float(v_now) if np.isfinite(v_now) else 0.0)) / other_cnt) if other_cnt > 0 else last_val
            peer_ev = float((sum_evt[t] - (float(y_now) if np.isfinite(y_now) else 0.0)) / other_cnt) if other_cnt > 0 else 0.0
            peer_ema = 0.25 * peer_ev + 0.75 * peer_ema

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
                hk_fast = hk_decay_fast * hk_fast + float(iv)
                hk_slow = hk_decay_slow * hk_slow + float(iv)
                base_p_ref = max(0.005, (obs_pos + 1.0) / (obs_cnt + 2.0))
                cusum_stat = max(0.0, min(12.0, cusum_stat + (float(iv) - base_p_ref - 0.02)))
                if iv == 1:
                    gap_since_event = 0
                else:
                    gap_since_event = min(999, gap_since_event + 1)

            tgt = t + horizon
            if tgt >= n_slots or last_ev is None or not np.isfinite(y_now):
                continue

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
            gbkt = _gap_bucket(gap_since_event)

            p_pers = float(last_ev)
            p_prev = (obs_pos + 1.0) / (obs_cnt + 2.0) if last_ev == 1 else (onset_pos + 1.0) / (onset_cnt + 2.0)
            p_hmm = _hmm_any_onset_prob(p01_hat, horizon) if last_ev == 0 else _hmm_horizon_prob(p_bad_hmm, p01_hat, p10_hat, horizon)
            if last_ev == 0:
                sc = surv_onset[bkt]
                p_surv = sc[1] / (sc[0] + sc[1])
                p_log = _clip01(_sigmoid(float(w_on @ feat + b_on)))
                p_hk = _clip01(_sigmoid(float(hk_w[0] * hk_fast + hk_w[1] * hk_slow + hk_b)))
                p_bocpd = _hmm_any_onset_prob(p_bocpd_1, horizon)
                hc = hsmm_tbl[gbkt]
                p_hsmm = _clip01(hc[1] / (hc[0] + hc[1]))
                p_cusum = _clip01(_sigmoid(cusum_w * cusum_stat + cusum_b))
                p_xp = _clip01(_sigmoid(float(xp_w[0] * peer_ev + xp_w[1] * peer_ema + xp_b))) if data.shape[0] > 1 else p_prev
            else:
                sc = surv[1][bkt]
                p_surv = sc[1] / (sc[0] + sc[1])
                p_log = _clip01(0.5 * p_surv + 0.5 * p_hmm)
                p_hk = p_hmm
                p_bocpd = _clip01(p_bocpd_1)
                p_hsmm = p_surv
                p_cusum = p_hmm
                p_xp = p_hmm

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
                "hawkes_process": p_hk,
                "bocpd": p_bocpd,
                "hsmm_hazard": p_hsmm,
                "cusum_glr": p_cusum,
                "cross_probe_precursor": p_xp,
            }
            lg9 = loss_onset_g9 if last_ev == 0 else loss_cont_g9
            wg9 = np.exp(-6.0 * (lg9 - float(lg9.min())))
            wg9 /= wg9.sum()
            p_ens_g9 = _clip01(float(sum(wt * pmap[bn] for wt, bn in zip(wg9, g9_bases, strict=True))))

            lx = loss_onset_x if last_ev == 0 else loss_cont_x
            wx = np.exp(-8.0 * (lx - float(lx.min())))
            wx /= wx.sum()
            p_ens_x = _clip01(float(sum(wt * pmap[bn] for wt, bn in zip(wx, base_names, strict=True))))

            pmap["regime_ensemble"] = p_ens_g9
            pmap["regime_ensemble_x"] = p_ens_x
            pending.append((tgt, last_ev, bkt, gbkt, pmap, feat, p_ens_x, hk_fast, hk_slow, cusum_stat, peer_ema, peer_ev))

            if tgt >= eval_start:
                yt_eval = int(ev[tgt]) if np.isfinite(ev[tgt]) else None
                if yt_eval is not None:
                    buckets["all"]["y"].append(yt_eval)
                    buckets["all"]["drift"].append(in_drift)
                    for m in models:
                        buckets["all"]["p"][m].append(pmap[m])
                if last_ev == 0:
                    y_on = _observed_onset_window(ev[t + 1 : tgt + 1])
                    if y_on is not None:
                        # Strict causal precursor flag: local/peer activity strictly BEFORE t+1 (<= t)!
                        has_prec = (gap_since_event <= 12) or (data.shape[0] > 1 and peer_ema > 0.02)
                        buckets["onset"]["y"].append(y_on)
                        buckets["onset"]["has_precursor"].append(has_prec)
                        for m in models:
                            buckets["onset"]["p"][m].append(pmap[m])
                            buckets["onset"]["lead_origins"].setdefault(m, {})[(pi, t)] = pmap[m]
                elif yt_eval is not None:
                    buckets["continuation"]["y"].append(yt_eval)
                    for m in models:
                        buckets["continuation"]["p"][m].append(pmap[m])

    # Conformal lower-bound time-to-event (10th percentile of observed inter-event gaps in minutes).
    conformal_tte_min = (
        round(float(np.quantile(inter_event_gaps, 0.10)) * step_minutes, 2)
        if len(inter_event_gaps) >= 5 else None
    )

    def _score_bucket(
        y_list: list[int],
        p_list: list[float],
        *,
        onset_mode: bool = False,
        model_name: str = "",
        prec_list: list[bool] | None = None,
    ) -> dict[str, Any]:
        n = len(y_list)
        if n == 0:
            return {"n": 0}
        y_arr = np.asarray(y_list, dtype=int)
        p_arr = np.clip(np.asarray(p_list, dtype=float), 0.0, 1.0)
        brier = float(np.mean((p_arr - y_arr) ** 2))
        base_rate = float(y_arr.mean())
        brier_ref = base_rate * (1.0 - base_rate)
        bss = (1.0 - brier / brier_ref) if brier_ref > 1e-9 else None
        ece = 0.0
        for b in range(10):
            lo, hi = b * 0.1, (b + 1) * 0.1
            mask = (p_arr >= lo) & (p_arr < hi if b < 9 else p_arr <= hi)
            c = int(mask.sum())
            if c:
                ece += (c / n) * abs(float(y_arr[mask].mean()) - float(p_arr[mask].mean()))
        pos = int(y_arr.sum())
        pr_auc = _threshold_average_precision(y_arr, p_arr)

        def _thr_stats(thr_val: float) -> dict[str, Any]:
            pred = (p_arr >= thr_val).astype(int)
            tp = int(np.sum((pred == 1) & (y_arr == 1)))
            fp = int(np.sum((pred == 1) & (y_arr == 0)))
            fn = int(np.sum((pred == 0) & (y_arr == 1)))
            res_t: dict[str, Any] = {
                "threshold": round(thr_val, 4),
                "precision": round(tp / (tp + fp), 4) if tp + fp else None,
                "recall": round(tp / (tp + fn), 4) if tp + fn else None,
                "f1": round(2 * tp / (2 * tp + fp + fn), 4) if 2 * tp + fp + fn else None,
                "false_alerts_per_unit_day": round(fp / max(unit_days, 1e-9), 3),
            }
            if onset_mode:
                origins = buckets["onset"]["lead_origins"].get(model_name, {})
                in_h_missed = 0
                in_h_leads: list[float] = []
                ext_hits = 0
                prec_total = prec_hit = cold_total = cold_hit = 0
                tot_ep = 0
                for pi, ep_list in episodes_by_probe.items():
                    for start_t, has_prec in ep_list:
                        tot_ep += 1
                        # STRICT in-horizon credit: 1 <= lead <= horizon ONLY!
                        best_in_h = None
                        for lead in range(1, horizon + 1):
                            pv = origins.get((pi, start_t - lead))
                            if pv is not None and pv >= thr_val:
                                best_in_h = lead * step_minutes
                        # Separate extended 2*horizon warning episode tracking (never mixed into lead!).
                        any_ext = best_in_h is not None or any(
                            (origins.get((pi, start_t - lead)) or -1.0) >= thr_val
                            for lead in range(horizon + 1, horizon * 2 + 1)
                        )
                        if any_ext:
                            ext_hits += 1
                        if best_in_h is None:
                            in_h_missed += 1
                        else:
                            in_h_leads.append(float(best_in_h))
                        if has_prec:
                            prec_total += 1
                            prec_hit += int(best_in_h is not None)
                        else:
                            cold_total += 1
                            cold_hit += int(best_in_h is not None)
                res_t.update({
                    "total_onsets": tot_ep,
                    "missed_onsets_in_horizon": in_h_missed,
                    "detected_in_horizon": tot_ep - in_h_missed,
                    "mean_in_horizon_lead_min": round(float(np.mean(in_h_leads)), 2) if in_h_leads else None,
                    "extended_2h_episode_hits": ext_hits,
                    "extended_2h_episode_recall": round(ext_hits / tot_ep, 4) if tot_ep else None,
                    "precursor_onsets_detected": f"{prec_hit}/{prec_total}",
                    "cold_start_onsets_detected": f"{cold_hit}/{cold_total}",
                })
            return res_t

        # Adaptive calibrated lift threshold (2x base rate, floor 0.015) — fair for rare onsets!
        lift_thr = min(0.5, max(0.015, 2.0 * base_rate)) if onset_mode else 0.50
        out: dict[str, Any] = {
            "n": n,
            "positives": pos,
            "base_rate": round(base_rate, 5),
            "brier": round(brier, 5),
            "bss_vs_base_rate": round(bss, 4) if bss is not None else None,
            "ece_10bin": round(ece, 5),
            "pr_auc": round(pr_auc, 4) if pr_auc is not None else None,
            **_thr_stats(lift_thr),
        }
        if onset_mode:
            out["at_fixed_thr_010"] = _thr_stats(fixed_threshold)
            if prec_list is not None and len(prec_list) == n:
                pm = np.asarray(prec_list, dtype=bool)
                if pm.any():
                    out["precursor_subset_pr_auc"] = _subset_pr_auc(y_arr[pm], p_arr[pm])
                if (~pm).any():
                    out["cold_start_subset_pr_auc"] = _subset_pr_auc(y_arr[~pm], p_arr[~pm])
        return out

    return {
        "horizon_slots": horizon,
        "horizon_minutes": horizon * step_minutes,
        "unit_days": round(unit_days, 2),
        "lead_time_audit": "STRICT_IN_HORIZON_1_TO_H_ONLY",
        "conformal_inter_event_tte_p10_min": conformal_tte_min,
        "onset": {
            m: _score_bucket(
                buckets["onset"]["y"], buckets["onset"]["p"][m],
                onset_mode=True, model_name=m, prec_list=buckets["onset"]["has_precursor"],
            )
            for m in models
        },
        "continuation": {m: _score_bucket(buckets["continuation"]["y"], buckets["continuation"]["p"][m]) for m in models},
        "all": {m: _score_bucket(buckets["all"]["y"], buckets["all"]["p"][m]) for m in models},
        "drift_slots": int(sum(buckets["all"]["drift"])),
    }


def _threshold_average_precision(y: np.ndarray, p: np.ndarray) -> float | None:
    """Non-interpolated AP; tied scores form one attainable threshold."""
    pos = int(y.sum())
    if pos == 0 or len(y) == 0:
        return None
    order = np.argsort(-p, kind="mergesort")
    ys, ps = y[order], p[order]
    # Evaluate precision/recall only after admitting every observation with
    # the same score. Timestamp ordering of ties provides no ranking evidence.
    ends = np.r_[np.flatnonzero(ps[1:] != ps[:-1]), len(ps) - 1]
    cumulative_tp = np.cumsum(ys)[ends]
    new_tp = np.diff(np.r_[0, cumulative_tp])
    return float(np.sum(cumulative_tp / (ends + 1) * new_tp) / pos)


def _subset_pr_auc(y_sub: np.ndarray, p_sub: np.ndarray) -> float | None:
    ap = _threshold_average_precision(y_sub, p_sub)
    return round(ap, 4) if ap is not None else None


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
            key=lambda kv: (kv[1].get("brier", 1e9), kv[0] != "hawkes_process"),
        )
        best_cont = min(
            res["continuation"].items(),
            key=lambda kv: (kv[1].get("brier", 1e9), kv[0] != "trailing_prevalence"),
        )
        tasks[f"{h * step_minutes}m"] = {
            "new_incident_onset": {"selected_model": best_onset[0], **best_onset[1]},
            "incident_continuation": {"selected_model": best_cont[0], **best_cont[1]},
            "conformal_tte_p10_min": res["conformal_inter_event_tte_p10_min"],
        }
    return {
        "state": "empirical" if tasks else "insufficient_data",
        "event_threshold": event_threshold,
        "tasks": tasks,
        "lead_time_audit": "STRICT_IN_HORIZON_1_TO_H_ONLY",
        "promotion_eligible": False,
        "effect_authorized": False,
    }


def _sigmoid_clipped(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))


def forecast_event_risk(
    values: list[float | None],
    *,
    event_threshold: float,
    step_seconds: int = 300,
    horizons: tuple[int, ...] = (1, 3, 6),
    drift_delta: float = 0.02,
    drift_threshold: float = 2.5,
) -> dict[str, Any]:
    """Strictly causal rolling-origin probabilistic event-exceedance forecasting.

    Returned horizons are relative to the end of the supplied calendar grid.
    If its last observation is older than the grid end, each nominal horizon
    must be learned/scored at the corresponding elapsed lag from the last
    observation, not a shorter horizon whose target may already have passed.

    Relocated cleanly from frozen `backend/security_forecasting.py` (restoring the
    immutable Genesis III source pin `2b1c390976b6...` without weakening any check).
    """
    from backend.security_forecasting import (
        MAX_FORECAST_STEP_SECONDS,
        MAX_HORIZON,
        _calendar_grid,
        _operational_number,
    )

    grid, observed = _calendar_grid(values)
    if not _operational_number(event_threshold):
        raise ValueError("event_threshold exceeds finite operational range")
    if type(step_seconds) is not int or not 1 <= step_seconds <= MAX_FORECAST_STEP_SECONDS:
        raise ValueError("step_seconds must be between one second and one year")
    if (not isinstance(horizons, (tuple, list)) or not 1 <= len(horizons) <= MAX_HORIZON
            or any(type(h) is not int or not 1 <= h <= MAX_HORIZON for h in horizons)):
        raise ValueError(f"horizons must contain 1..{MAX_HORIZON} steps in 1..{MAX_HORIZON}")
    points = sum(observed)
    last_observation_age_steps = (
        len(observed) - 1 - max(i for i, present in enumerate(observed) if present)
        if points else None
    )
    if points < 24:
        return {
            "state": "insufficient_data",
            "observed_points": points,
            "last_observation_age_steps": last_observation_age_steps,
            "event_threshold": event_threshold,
            "unscored_horizons": list(dict.fromkeys(horizons)),
            "horizons": {},
            "promotion_eligible": False,
        }

    events: list[int | None] = [
        (1 if v >= event_threshold else 0) if obs else None
        for v, obs in zip(grid, observed, strict=True)
    ]
    base_names = ("persistence", "trailing_prevalence", "ewma_hazard", "markov_transition")
    all_names = (*base_names, "ensemble_calibrated")
    horizon_reports: dict[str, Any] = {}

    for requested_h in dict.fromkeys(horizons):
        # The last forecast in the loop is conditioned on the last real
        # observation, not a carried or invented observation in a gap.
        h = requested_h + last_observation_age_steps
        if h > MAX_HORIZON:
            continue
        obs_cnt = 0
        obs_pos = 0
        ewma_val = 0.05
        mk = [[1.0, 1.0], [1.0, 1.0]]
        loss_ema = [0.0] * len(base_names)
        cal_cnt = [2.0] * 10
        cal_pos = [0.2 * (k + 0.5) for k in range(10)]
        pending: deque[tuple[int, int, dict[str, float], float]] = deque()
        brier_sums = dict.fromkeys(all_names, 0.0)
        scored_n = 0
        err_win: deque[float] = deque(maxlen=64)
        ph_sum = 0.0
        ph_min = 0.0
        drift_events = 0
        last_ev: int | None = None
        last_pmap: dict[str, float] | None = None

        for t, y in enumerate(events):
            while pending and pending[0][0] <= t:
                tgt, orig_s, pmap, raw_ens = pending.popleft()
                yt = events[tgt]
                if yt is None:
                    continue
                mk[orig_s][yt] += 1.0
                for idx, bn in enumerate(base_names):
                    bl = (pmap[bn] - yt) ** 2
                    loss_ema[idx] = 0.96 * loss_ema[idx] + 0.04 * bl
                bi = min(9, max(0, int(raw_ens * 10.0)))
                cal_cnt[bi] = 0.99 * cal_cnt[bi] + 1.0
                cal_pos[bi] = 0.99 * cal_pos[bi] + yt
                abs_e = abs(yt - raw_ens)
                ref_mean = (sum(err_win) / len(err_win)) if err_win else abs_e
                err_win.append(abs_e)
                ph_sum += abs_e - ref_mean - drift_delta
                ph_min = min(ph_min, ph_sum)
                if len(err_win) >= 16 and (ph_sum - ph_min) > drift_threshold:
                    drift_events += 1
                    loss_ema = [0.5 * v for v in loss_ema]
                    ph_sum = 0.0
                    ph_min = 0.0
                if tgt >= 12:
                    scored_n += 1
                    for name in all_names:
                        brier_sums[name] += (pmap[name] - yt) ** 2

            if y is not None:
                obs_cnt += 1
                obs_pos += y
                ewma_val = 0.30 * y + 0.70 * ewma_val
                last_ev = y
                p_pers = float(y)
                p_prev = (obs_pos + 1.0) / (obs_cnt + 2.0)
                p_ewma = max(1e-6, min(1.0 - 1e-6, ewma_val))
                mc = mk[y]
                p_mk = mc[1] / (mc[0] + mc[1])
                base_map = {
                    "persistence": p_pers,
                    "trailing_prevalence": p_prev,
                    "ewma_hazard": p_ewma,
                    "markov_transition": p_mk,
                }
                best_l = min(loss_ema)
                wts = [math.exp(-4.0 * (v - best_l)) for v in loss_ema]
                wt_sum = sum(wts) or 1.0
                raw_ens = sum((wt / wt_sum) * base_map[bn] for wt, bn in zip(wts, base_names, strict=True))
                bi = min(9, max(0, int(raw_ens * 10.0)))
                p_ens = max(1e-6, min(1.0 - 1e-6, 0.70 * raw_ens + 0.30 * (cal_pos[bi] / cal_cnt[bi])))
                pmap = {**base_map, "ensemble_calibrated": p_ens}
                last_pmap = pmap
                if t + h < len(events):
                    pending.append((t + h, y, pmap, raw_ens))

        if scored_n == 0 or last_pmap is None or last_ev is None:
            continue
        briers = {name: round(brier_sums[name] / scored_n, 5) for name in all_names}
        selected = min(all_names, key=lambda name: (briers[name], name != "trailing_prevalence", name))
        horizon_reports[f"{requested_h * step_seconds}s"] = {
            "steps": requested_h,
            "horizon_seconds": requested_h * step_seconds,
            "effective_steps_from_last_observation": h,
            "selected_method": selected,
            "event_probability": round(last_pmap[selected], 5),
            "brier_by_method": briers,
            "scored_origins": scored_n,
            "drift_events": drift_events,
            "calibrated": selected in {"markov_transition", "trailing_prevalence", "ensemble_calibrated"},
        }

    return {
        "state": "empirical" if horizon_reports else "insufficient_data",
        "observed_points": points,
        "last_observation_age_steps": last_observation_age_steps,
        "event_threshold": event_threshold,
        "unscored_horizons": [h for h in dict.fromkeys(horizons) if f"{h * step_seconds}s" not in horizon_reports],
        "horizons": horizon_reports,
        "promotion_eligible": False,
    }


def predict_incident_onsets(
    values: list[float | None],
    *,
    event_threshold: float,
    peer_values: list[float | None] | None = None,
    step_minutes: int = 5,
    horizons: tuple[int, ...] = (1, 3, 6, 12),
    period_slots: int = 288,
) -> dict[str, Any]:
    """Runtime entrypoint to regime-separated onset & continuation prediction."""
    return predict_incident_risks(
        values,
        event_threshold=event_threshold,
        peer_series=peer_values,
        step_minutes=step_minutes,
        horizons=horizons,
        period_slots=period_slots,
    )
