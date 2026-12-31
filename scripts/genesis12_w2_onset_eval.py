"""Genesis XII untouched chronological holdout W2 (2025-11-18..2025-11-25) onset evaluation.

Strict point-in-time ablation across RIPE Atlas ping (1001), DNS (10001), Traceroute (5051),
and RIPE RIS BGP update activity (`bgp-update-activity`, written ONLY at `slot >= bucket_end`).
Original W1 (2025-11-10..17) is EXPOSED and NOT used here.
Evaluates identical false-alert-per-unit-day budgets: FA/d <= 0.1, 1.0, 5.0.
Reports trailing prevalence, loss-only, ping-multimodal, +DNS, +TR, +RIS BGP, and adaptive hedge.
"""

from __future__ import annotations

import json
import math
from collections import deque
from pathlib import Path
from typing import Any

import numpy as np

CACHE = Path(".venv/g12")
LOSS_THR = 0.10
WARMUP = 288 * 2  # 2 UTC days warmup, 5 untouched evaluation days.


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))


def _load_w2() -> tuple[np.ndarray, dict[str, Any]]:
    parts = [np.load(CACHE / f"atlas12_w2_{i}.npy", allow_pickle=False) for i in range(8)]
    data = np.concatenate(parts, axis=0)  # (32, 2016, 11)
    manifest = json.loads((CACHE / "atlas12_w2_manifest.json").read_text(encoding="utf-8"))
    return data, manifest


def _pr_auc(y: np.ndarray, p: np.ndarray) -> float | None:
    pos = int(y.sum())
    if pos == 0 or len(y) == 0:
        return None
    order = np.argsort(-p, kind="mergesort")
    ys = y[order]
    return round(float(np.sum((np.cumsum(ys) / np.arange(1, len(ys) + 1, dtype=float)) * ys) / pos), 4)


def _robust_z(val: float, hist: deque[float], *, min_len: int = 12, floor: float = 1.0, cap: float = 6.0) -> float:
    if not np.isfinite(val):
        return 0.0
    z = 0.0
    if len(hist) >= min_len:
        arr = np.fromiter(hist, dtype=float)
        med = float(np.median(arr))
        mad = max(float(np.median(np.abs(arr - med))) * 1.4826, floor)
        z = max(-2.0, min(cap, (float(val) - med) / mad))
    hist.append(float(val))
    return z


def _eval_horizon(data: np.ndarray, horizon: int, *, probe_indices: list[int]) -> dict[str, Any]:
    n_slots = data.shape[1]
    loss_all = data[:, :, 0]
    rtt_avg = data[:, :, 1]
    rtt_max = data[:, :, 2]
    rtt_jit = data[:, :, 3]
    ttl_all = data[:, :, 4]
    to_any = data[:, :, 5]
    dns_fail = data[:, :, 6]
    dns_rtt = data[:, :, 7]
    tr_fail = data[:, :, 8]
    tr_hops = data[:, :, 9]
    bgp_ann = data[:, :, 10]
    ev_all = np.where(np.isfinite(loss_all), (loss_all >= LOSS_THR).astype(float), np.nan)

    peer_loss_sum = np.nansum(np.where(np.isfinite(loss_all), loss_all, 0.0), axis=0)
    peer_ev_sum = np.nansum(np.where(np.isfinite(ev_all), ev_all, 0.0), axis=0)
    peer_cnt = np.sum(np.isfinite(ev_all), axis=0)
    peer_rtt_sum = np.nansum(np.where(np.isfinite(rtt_avg), rtt_avg, 0.0), axis=0)
    peer_rtt_cnt = np.sum(np.isfinite(rtt_avg), axis=0)

    models = (
        "trailing_prevalence",
        "loss_only",
        "ping_mm",
        "ping_dns",
        "ping_dns_tr",
        "ping_dns_tr_bgp",
        "adaptive_hedge",
    )
    dims = {"loss_only": 5, "ping_mm": 11, "ping_dns": 13, "ping_dns_tr": 15, "ping_dns_tr_bgp": 17}
    y_out: list[int] = []
    lead_out: list[int] = []  # first future slot offset (1..horizon) when positive, else 0
    precursor_seen: list[int] = []
    p_out: dict[str, list[float]] = {m: [] for m in models}
    unit_days = 0.0

    for pi in probe_indices:
        unit_days += int(np.isfinite(ev_all[pi, WARMUP:]).sum()) * 5.0 / 1440.0
        onset_cnt = onset_pos = 0
        ewma_fast = ewma_slow = 0.02
        rec12: deque[int] = deque(maxlen=12)
        rtt_h: deque[float] = deque(maxlen=96)
        jit_h: deque[float] = deque(maxlen=96)
        drtt_h: deque[float] = deque(maxlen=96)
        bgp_h: deque[float] = deque(maxlen=96)
        last_ttl: float | None = None
        last_hops: float | None = None
        last_ev: int | None = None
        last_bgp: float = 0.0
        streak = 0
        to_streak = 0
        # Carry strictly past non-zero BGP activity (held over 2 slots since 10m bucket = 2x5m)
        bgp_age = 99
        weights = {k: np.zeros(d, dtype=float) for k, d in dims.items()}
        biases = {k: -3.8 for k in dims}
        loss_ema = np.zeros(4, dtype=float)  # prev, loss_only, ping_mm, full
        pending: deque[tuple[int, dict[str, np.ndarray], dict[str, float]]] = deque()

        for t in range(n_slots):
            yv = ev_all[pi, t]
            while pending and pending[0][0] <= t:
                tgt, feats, pm = pending.popleft()
                win = ev_all[pi, tgt - horizon + 1 : tgt + 1]
                fw = win[np.isfinite(win)]
                if len(fw) == 0:
                    continue
                yon = int(np.any(fw >= 1.0))
                onset_cnt += 1
                onset_pos += yon
                for k in dims:
                    fk = feats[k]
                    err = _sigmoid(float(weights[k] @ fk + biases[k])) - yon
                    weights[k] -= 0.04 * (err * fk + 0.015 * weights[k])
                    biases[k] -= 0.04 * err
                for idx, bn in enumerate(("trailing_prevalence", "loss_only", "ping_mm", "ping_dns_tr_bgp")):
                    loss_ema[idx] = 0.96 * loss_ema[idx] + 0.04 * ((pm[bn] - yon) ** 2)

            if not np.isfinite(yv):
                last_ev = None
                continue
            iv = int(yv)
            ewma_fast = 0.30 * iv + 0.70 * ewma_fast
            ewma_slow = 0.04 * iv + 0.96 * ewma_slow
            rec12.append(iv)
            streak = (streak + 1) if last_ev == iv else 1
            last_ev = iv

            rv, rmax, jv, tv, to_v = rtt_avg[pi, t], rtt_max[pi, t], rtt_jit[pi, t], ttl_all[pi, t], to_any[pi, t]
            to_streak = (to_streak + 1) if (np.isfinite(to_v) and to_v > 0.5) else 0
            med_r = float(np.median(np.fromiter(rtt_h, dtype=float))) if len(rtt_h) >= 12 else 0.0
            rtt_z = _robust_z(float(rv), rtt_h, floor=1.0)
            max_ratio = max(0.0, min(6.0, (float(rmax) / max(med_r, 1.0)) - 1.0)) if (med_r > 0 and np.isfinite(rmax)) else 0.0
            jit_z = _robust_z(float(jv), jit_h, floor=0.5)
            ttl_chg = 1.0 if (last_ttl is not None and np.isfinite(tv) and abs(float(tv) - last_ttl) >= 1.0) else 0.0
            if np.isfinite(tv):
                last_ttl = float(tv)

            df_v = float(dns_fail[pi, t]) if np.isfinite(dns_fail[pi, t]) else 0.0
            drtt_z = _robust_z(float(dns_rtt[pi, t]), drtt_h, floor=2.0)

            tf_v = float(tr_fail[pi, t]) if np.isfinite(tr_fail[pi, t]) else 0.0
            hv = tr_hops[pi, t]
            hop_chg = 1.0 if (last_hops is not None and np.isfinite(hv) and abs(float(hv) - last_hops) >= 1.0) else 0.0
            if np.isfinite(hv):
                last_hops = float(hv)

            bv = bgp_ann[pi, t]
            if np.isfinite(bv) and bv > 0.0:
                last_bgp = float(bv)
                bgp_age = 0
            else:
                bgp_age += 1
            eff_bgp = last_bgp if bgp_age <= 12 else (0.0 if np.isfinite(bv) else float("nan"))
            bgp_z = _robust_z(eff_bgp, bgp_h, min_len=24, floor=5.0)
            bgp_spike = 1.0 if bgp_z >= 2.5 else 0.0

            tgt = t + horizon
            if iv != 0 or tgt >= n_slots:
                continue

            oc = int(peer_cnt[t]) - 1
            peer_ev = float((peer_ev_sum[t] - yv) / oc) if oc > 0 else 0.0
            orc = int(peer_rtt_cnt[t]) - (1 if np.isfinite(rv) else 0)
            peer_rtt = float((peer_rtt_sum[t] - (float(rv) if np.isfinite(rv) else 0.0)) / orc) if orc > 0 else 0.0
            peer_loss = float((peer_loss_sum[t] - float(loss_all[pi, t])) / oc) if oc > 0 else 0.0

            base5 = [ewma_fast, ewma_slow, math.log1p(streak), sum(rec12) / len(rec12), peer_ev]
            mm11 = base5 + [rtt_z, jit_z, max_ratio, ttl_chg, float(min(to_streak, 5)), min(5.0, (peer_rtt / 100.0) + peer_loss)]
            dns13 = mm11 + [df_v, drtt_z]
            tr15 = dns13 + [tf_v, hop_chg]
            bgp17 = tr15 + [bgp_z, bgp_spike]
            feats = {
                "loss_only": np.array(base5, dtype=float),
                "ping_mm": np.array(mm11, dtype=float),
                "ping_dns": np.array(dns13, dtype=float),
                "ping_dns_tr": np.array(tr15, dtype=float),
                "ping_dns_tr_bgp": np.array(bgp17, dtype=float),
            }
            p_prev = (onset_pos + 1.0) / (onset_cnt + 2.0)
            pm: dict[str, float] = {"trailing_prevalence": p_prev}
            for k in dims:
                pm[k] = max(1e-6, min(1.0 - 1e-6, _sigmoid(float(weights[k] @ feats[k] + biases[k]))))
            wts = np.exp(-10.0 * (loss_ema - float(loss_ema.min())))
            wts /= wts.sum()
            pm["adaptive_hedge"] = max(
                1e-6,
                min(1.0 - 1e-6, float(wts[0] * pm["trailing_prevalence"] + wts[1] * pm["loss_only"] + wts[2] * pm["ping_mm"] + wts[3] * pm["ping_dns_tr_bgp"])),
            )
            pending.append((tgt, feats, pm))

            if tgt >= WARMUP and np.isfinite(ev_all[pi, tgt]):
                win_ev = ev_all[pi, t + 1 : tgt + 1]
                fw_idx = np.where(np.isfinite(win_ev) & (win_ev >= 1.0))[0]
                is_pos = int(len(fw_idx) > 0)
                y_out.append(is_pos)
                lead_out.append(int(fw_idx[0] + 1) if is_pos else 0)
                has_prec = int(
                    rtt_z >= 2.0 or jit_z >= 2.0 or ttl_chg > 0 or to_streak > 0 or df_v > 0 or drtt_z >= 2.0 or tf_v > 0 or hop_chg > 0 or bgp_spike > 0
                )
                precursor_seen.append(has_prec)
                for m in models:
                    p_out[m].append(pm[m])

    y_arr = np.asarray(y_out, dtype=int)
    lead_arr = np.asarray(lead_out, dtype=int)
    prec_arr = np.asarray(precursor_seen, dtype=int)
    pos = int(y_arr.sum())
    base_rate = float(y_arr.mean()) if len(y_arr) else 0.0
    b_ref = base_rate * (1.0 - base_rate)
    summary: dict[str, Any] = {}
    for m in models:
        p_arr = np.asarray(p_out[m], dtype=float)
        brier = float(np.mean((p_arr - y_arr) ** 2)) if len(y_arr) else 0.0
        ece = 0.0
        for b in range(10):
            lo, hi = b * 0.1, (b + 1) * 0.1
            mask = (p_arr >= lo) & (p_arr < hi if b < 9 else p_arr <= hi)
            if mask.any():
                ece += (float(mask.sum()) / len(y_arr)) * abs(float(y_arr[mask].mean()) - float(p_arr[mask].mean()))
        fa_budget: dict[str, Any] = {}
        for budget in (0.1, 1.0, 5.0):
            max_fp = int(budget * unit_days)
            neg_scores = np.sort(p_arr[y_arr == 0])[::-1]
            thr = float(neg_scores[min(max_fp, len(neg_scores) - 1)]) if len(neg_scores) else 1.0
            pred = p_arr >= thr
            hit = pred & (y_arr == 1)
            tp = int(hit.sum())
            fp = int(np.sum(pred & (y_arr == 0)))
            rec = tp / max(pos, 1)
            prec = tp / max(tp + fp, 1)
            f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
            mean_lead = float(np.mean(lead_arr[hit]) * 5.0) if tp > 0 else None
            fa_budget[f"fa_le_{budget:g}d"] = {
                "thr": round(thr, 4),
                "recall": round(rec, 4),
                "precision": round(prec, 4),
                "f1": round(f1, 4),
                "tp": tp,
                "fp": fp,
                "fa_per_day": round(fp / max(unit_days, 1e-6), 3),
                "in_horizon_mean_lead_min": round(mean_lead, 2) if mean_lead is not None else None,
            }
        summary[m] = {
            "n": len(y_arr),
            "positives": pos,
            "brier": round(brier, 5),
            "bss": round(1.0 - brier / max(b_ref, 1e-9), 4),
            "ece": round(ece, 5),
            "pr_auc": _pr_auc(y_arr, p_arr),
            "matched_fa_budgets": fa_budget,
        }
    pos_mask = y_arr == 1
    prec_frac = round(float(prec_arr[pos_mask].mean()), 4) if pos > 0 else None
    return {
        "horizon_minutes": horizon * 5,
        "unit_days": round(unit_days, 2),
        "positives_with_any_precursor_at_t": int(prec_arr[pos_mask].sum()) if pos > 0 else 0,
        "precursor_fraction_of_onsets": prec_frac,
        "models": summary,
    }


def main() -> None:
    data, manifest = _load_w2()
    names = ("loss", "rtt_avg", "rtt_max", "rtt_jitter", "ttl", "timeout_any", "dns_fail", "dns_rtt", "tr_fail", "tr_hops", "bgp_ann")
    completeness = {name: round(float(np.isfinite(data[:, :, idx]).mean()), 4) for idx, name in enumerate(names)}
    bgp_nonzero = round(float(np.mean(np.nan_to_num(data[:, :, 10], nan=0.0) > 0.0)), 4)
    res = {
        "protocol": "opsblaze-genesis-xii-atlas-w2-multimodal-ris-v1",
        "source": "UNTOUCHED W2 2025-11-18..2025-11-25 RIPE Atlas 1001/10001/5051 + RIPE RIS bgp-update-activity (point-in-time bucket_end)",
        "manifest": manifest,
        "channel_completeness": completeness,
        "bgp_nonzero_fraction": bgp_nonzero,
        "horizons_test_probes_8_31": {f"{h * 5}m": _eval_horizon(data, h, probe_indices=list(range(8, 32))) for h in (1, 3, 6, 12)},
        "horizons_all_32_probes": {f"{h * 5}m": _eval_horizon(data, h, probe_indices=list(range(32))) for h in (1, 3, 6, 12)},
    }
    (CACHE / "w2_multimodal_ris_results.json").write_text(json.dumps(res, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print("W2 completeness:", completeness, "bgp_nonzero:", bgp_nonzero, flush=True)
    for hk, blk in res["horizons_test_probes_8_31"].items():
        print(f"=== W2 Untouched Onset (probes 8..31) h={hk} unit_days={blk['unit_days']} prec_frac={blk['precursor_fraction_of_onsets']} ===", flush=True)
        for m, s in blk["models"].items():
            f01 = s["matched_fa_budgets"]["fa_le_0.1d"]
            f1 = s["matched_fa_budgets"]["fa_le_1d"]
            f5 = s["matched_fa_budgets"]["fa_le_5d"]
            print(
                f"  {m:20s} Brier={s['brier']:.5f} BSS={s['bss']:+.4f} PR={s['pr_auc']} "
                f"| 0.1/d:R={f01['recall']:.3f} P={f01['precision']:.3f} "
                f"| 1/d:R={f1['recall']:.3f} P={f1['precision']:.3f} "
                f"| 5/d:R={f5['recall']:.3f} P={f5['precision']:.3f}",
                flush=True,
            )


if __name__ == "__main__":
    main()
