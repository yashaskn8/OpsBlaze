"""Genesis XI authentic RIPE Atlas 1001 loss-only vs multimodal onset evaluation.

Strictly causal, zero future leakage, test probes 8..31 ONLY (dev probes 0..7 unused in scoring),
strict in-horizon lead credit (1 <= lead <= horizon), and matched false-alert-per-unit-day budgets.
Tests whether RTT avg, RTT max, RTT jitter (max-min), TTL changes, partial timeouts, and peer RTT
genuinely add predictive information for `loss >= 10%` incident onset!
"""

from __future__ import annotations

import json
import math
from collections import deque
from pathlib import Path
from typing import Any

import numpy as np

CACHE = Path(".venv/g11")
LOSS_THR = 0.10
WARMUP = 288 * 2


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))


def _load_mm() -> tuple[np.ndarray, dict[str, Any]]:
    parts = [np.load(CACHE / f"atlas11_mm_{i}.npy", allow_pickle=False) for i in range(8)]
    data = np.concatenate(parts, axis=0)  # (32, 2304, 6)
    manifest = json.loads((CACHE / "atlas11_manifest.json").read_text(encoding="utf-8"))
    return data, manifest


def _pr_auc(y: np.ndarray, p: np.ndarray) -> float | None:
    pos = int(y.sum())
    if pos == 0 or len(y) == 0:
        return None
    order = np.argsort(-p, kind="mergesort")
    ys = y[order]
    return round(float(np.sum((np.cumsum(ys) / np.arange(1, len(ys) + 1, dtype=float)) * ys) / pos), 4)


def _eval_horizon(data: np.ndarray, horizon: int) -> dict[str, Any]:
    test_idx = list(range(8, 32))
    loss_all = data[:, :, 0]
    rtt_avg = data[:, :, 1]
    rtt_max = data[:, :, 2]
    rtt_jit = data[:, :, 3]
    ttl_all = data[:, :, 4]
    to_any = data[:, :, 5]
    ev_all = np.where(np.isfinite(loss_all), (loss_all >= LOSS_THR).astype(float), np.nan)

    # Precompute cross-probe peer aggregates (strictly contemporaneous at slot t — zero future leak!).
    peer_loss_sum = np.nansum(np.where(np.isfinite(loss_all), loss_all, 0.0), axis=0)
    peer_ev_sum = np.nansum(np.where(np.isfinite(ev_all), ev_all, 0.0), axis=0)
    peer_cnt = np.sum(np.isfinite(ev_all), axis=0)
    peer_rtt_sum = np.nansum(np.where(np.isfinite(rtt_avg), rtt_avg, 0.0), axis=0)
    peer_rtt_cnt = np.sum(np.isfinite(rtt_avg), axis=0)

    models = ("trailing_prevalence", "loss_only_logistic", "multimodal_logistic", "multimodal_ensemble")
    y_out: list[int] = []
    p_out: dict[str, list[float]] = {m: [] for m in models}
    unit_days = 0.0

    for pi in test_idx:
        n_slots = data.shape[1]
        unit_days += int(np.isfinite(ev_all[pi, WARMUP:]).sum()) * 5.0 / 1440.0
        obs_cnt = obs_pos = onset_cnt = onset_pos = 0
        ewma_fast = ewma_slow = 0.02
        rec12: deque[int] = deque(maxlen=12)
        rtt_hist: deque[float] = deque(maxlen=96)
        jit_hist: deque[float] = deque(maxlen=96)
        last_ttl: float | None = None
        last_ev: int | None = None
        streak = 0
        to_streak = 0

        w_loss = np.zeros(5, dtype=float)
        b_loss = -3.8
        w_mm = np.zeros(11, dtype=float)
        b_mm = -3.8
        loss_ema = np.zeros(3, dtype=float)
        pending: deque[tuple[int, np.ndarray, np.ndarray, dict[str, float]]] = deque()

        for t in range(n_slots):
            yv = ev_all[pi, t]
            # Mature pending forecasts whose target window [tgt-h+1..tgt] completely elapsed.
            while pending and pending[0][0] <= t:
                tgt, fl, fm, pm = pending.popleft()
                win = ev_all[pi, tgt - horizon + 1 : tgt + 1]
                fw = win[np.isfinite(win)]
                if len(fw) == 0:
                    continue
                yon = int(np.any(fw >= 1.0))
                onset_cnt += 1
                onset_pos += yon
                el = _sigmoid(float(w_loss @ fl + b_loss)) - yon
                w_loss -= 0.04 * (el * fl + 0.015 * w_loss)
                b_loss -= 0.04 * el
                em = _sigmoid(float(w_mm @ fm + b_mm)) - yon
                w_mm -= 0.04 * (em * fm + 0.015 * w_mm)
                b_mm -= 0.04 * em
                for i, bn in enumerate(("trailing_prevalence", "loss_only_logistic", "multimodal_logistic")):
                    loss_ema[i] = 0.96 * loss_ema[i] + 0.04 * ((pm[bn] - yon) ** 2)

            if not np.isfinite(yv):
                last_ev = None
                continue
            iv = int(yv)
            obs_cnt += 1
            obs_pos += iv
            ewma_fast = 0.30 * iv + 0.70 * ewma_fast
            ewma_slow = 0.04 * iv + 0.96 * ewma_slow
            rec12.append(iv)
            streak = (streak + 1) if last_ev == iv else 1
            last_ev = iv

            rv = rtt_avg[pi, t]
            rmax = rtt_max[pi, t]
            jv = rtt_jit[pi, t]
            tv = ttl_all[pi, t]
            to_v = to_any[pi, t]
            to_streak = (to_streak + 1) if (np.isfinite(to_v) and to_v > 0.5) else 0

            # Robust online RTT & jitter z-scores (strictly past history!).
            rtt_z = jit_z = max_ratio = 0.0
            if np.isfinite(rv):
                if len(rtt_hist) >= 12:
                    arr_r = np.fromiter(rtt_hist, dtype=float)
                    med_r = float(np.median(arr_r))
                    mad_r = max(float(np.median(np.abs(arr_r - med_r))) * 1.4826, 1.0)
                    rtt_z = max(-2.0, min(6.0, (float(rv) - med_r) / mad_r))
                    if np.isfinite(rmax):
                        max_ratio = max(0.0, min(6.0, (float(rmax) / max(med_r, 1.0)) - 1.0))
                rtt_hist.append(float(rv))
            if np.isfinite(jv):
                if len(jit_hist) >= 12:
                    arr_j = np.fromiter(jit_hist, dtype=float)
                    med_j = float(np.median(arr_j))
                    mad_j = max(float(np.median(np.abs(arr_j - med_j))) * 1.4826, 0.5)
                    jit_z = max(-2.0, min(6.0, (float(jv) - med_j) / mad_j))
                jit_hist.append(float(jv))
            ttl_chg = 1.0 if (last_ttl is not None and np.isfinite(tv) and abs(float(tv) - last_ttl) >= 1.0) else 0.0
            if np.isfinite(tv):
                last_ttl = float(tv)

            tgt = t + horizon
            if iv != 0 or tgt >= n_slots:
                continue

            oc = int(peer_cnt[t]) - 1
            peer_ev = float((peer_ev_sum[t] - yv) / oc) if oc > 0 else 0.0
            orc = int(peer_rtt_cnt[t]) - (1 if np.isfinite(rv) else 0)
            peer_rtt = float((peer_rtt_sum[t] - (float(rv) if np.isfinite(rv) else 0.0)) / orc) if orc > 0 else 0.0
            peer_loss = float((peer_loss_sum[t] - float(loss_all[pi, t])) / oc) if oc > 0 else 0.0

            fl = np.array([ewma_fast, ewma_slow, math.log1p(streak), sum(rec12) / len(rec12), peer_ev], dtype=float)
            fm = np.array([
                ewma_fast, ewma_slow, math.log1p(streak), sum(rec12) / len(rec12), peer_ev,
                rtt_z, jit_z, max_ratio, ttl_chg, float(min(to_streak, 5)),
                min(5.0, (peer_rtt / 100.0) + peer_loss),
            ], dtype=float)

            p_prev = (onset_pos + 1.0) / (onset_cnt + 2.0)
            p_loss = max(1e-6, min(1.0 - 1e-6, _sigmoid(float(w_loss @ fl + b_loss))))
            p_mm = max(1e-6, min(1.0 - 1e-6, _sigmoid(float(w_mm @ fm + b_mm))))
            wts = np.exp(-8.0 * (loss_ema - float(loss_ema.min())))
            wts /= wts.sum()
            p_ens = max(1e-6, min(1.0 - 1e-6, float(wts[0] * p_prev + wts[1] * p_loss + wts[2] * p_mm)))
            pm = {"trailing_prevalence": p_prev, "loss_only_logistic": p_loss, "multimodal_logistic": p_mm, "multimodal_ensemble": p_ens}
            pending.append((tgt, fl, fm, pm))

            if tgt >= WARMUP and np.isfinite(ev_all[pi, tgt]):
                win_ev = ev_all[pi, t + 1 : tgt + 1]
                fw_ev = win_ev[np.isfinite(win_ev)]
                if len(fw_ev) > 0:
                    y_out.append(int(np.any(fw_ev >= 1.0)))
                    for m in models:
                        p_out[m].append(pm[m])

    y_arr = np.asarray(y_out, dtype=int)
    pos = int(y_arr.sum())
    base_rate = float(y_arr.mean())
    b_ref = base_rate * (1.0 - base_rate)
    summary: dict[str, Any] = {}
    for m in models:
        p_arr = np.asarray(p_out[m], dtype=float)
        brier = float(np.mean((p_arr - y_arr) ** 2))
        ece = 0.0
        for b in range(10):
            lo, hi = b * 0.1, (b + 1) * 0.1
            mask = (p_arr >= lo) & (p_arr < hi if b < 9 else p_arr <= hi)
            if mask.any():
                ece += (float(mask.sum()) / len(y_arr)) * abs(float(y_arr[mask].mean()) - float(p_arr[mask].mean()))
        # Matched false-alert-per-unit-day budgets: FA/d <= 1.0 and FA/d <= 5.0!
        fa_budget: dict[str, Any] = {}
        for budget in (1.0, 5.0):
            max_fp = int(budget * unit_days)
            neg_scores = np.sort(p_arr[y_arr == 0])[::-1]
            thr = float(neg_scores[min(max_fp, len(neg_scores) - 1)]) if len(neg_scores) else 1.0
            pred = p_arr >= thr
            tp = int(np.sum(pred & (y_arr == 1)))
            fp = int(np.sum(pred & (y_arr == 0)))
            fa_budget[f"fa_le_{int(budget)}d"] = {
                "thr": round(thr, 4),
                "recall": round(tp / max(pos, 1), 4),
                "precision": round(tp / max(tp + fp, 1), 4),
                "tp": tp, "fp": fp, "fa_per_day": round(fp / max(unit_days, 1e-6), 3),
            }
        summary[m] = {
            "n": len(y_arr), "positives": pos,
            "brier": round(brier, 5),
            "bss": round(1.0 - brier / max(b_ref, 1e-9), 4),
            "ece": round(ece, 5),
            "pr_auc": _pr_auc(y_arr, p_arr),
            "matched_fa_budgets": fa_budget,
        }
    return {"horizon_minutes": horizon * 5, "unit_days": round(unit_days, 2), "models": summary}


def main() -> None:
    data, manifest = _load_mm()
    # Report data completeness honestly.
    completeness = {
        name: round(float(np.isfinite(data[:, :, idx]).mean()), 4)
        for idx, name in enumerate(("loss", "rtt_avg", "rtt_max", "rtt_jitter", "ttl", "timeout_any"))
    }
    res = {
        "protocol": "opsblaze-genesis-xi-atlas-multimodal-v1",
        "source": "RIPE Atlas 1001 public historic archive (2025-11-10..2025-11-17, test probes 8..31)",
        "manifest": manifest,
        "channel_completeness": completeness,
        "horizons": {f"{h * 5}m": _eval_horizon(data, h) for h in (1, 3, 6, 12)},
    }
    (CACHE / "atlas_multimodal_results.json").write_text(json.dumps(res, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print("Channel completeness:", completeness)
    for hk, blk in res["horizons"].items():
        print(f"=== RIPE Atlas Multimodal Onset h={hk} ===")
        for m, s in blk["models"].items():
            f1 = s["matched_fa_budgets"]["fa_le_1d"]
            f5 = s["matched_fa_budgets"]["fa_le_5d"]
            print(f"  {m:22s} Brier={s['brier']:.5f} PR={s['pr_auc']} ECE={s['ece']:.5f} | FA<=1/d: R={f1['recall']:.3f} P={f1['precision']:.3f} | FA<=5/d: R={f5['recall']:.3f} P={f5['precision']:.3f}")


if __name__ == "__main__":
    main()
