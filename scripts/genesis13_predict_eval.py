"""Frozen-budget, prospective Genesis XIII replay, separate from the predictor."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from time import perf_counter

import numpy as np

from scripts.genesis12_w2_onset_eval import LOSS_THR, WARMUP
from scripts.genesis13_predict import (
    SLOTS_PER_DAY,
    features,
    forecast,
    prior,
    regime,
    validate,
)

BUDGETS = (0.1, 1, 5)


def onsets(loss: np.ndarray, start: int = WARMUP) -> np.ndarray:
    onset = np.zeros_like(loss, dtype=bool)
    onset[:, start:] = (loss[:, start - 1 : -1] < LOSS_THR) & (
        loss[:, start:] >= LOSS_THR
    )
    return onset


def targets(loss: np.ndarray, h: int) -> np.ndarray:
    """Probability evaluation uses complete healthy-origin windows, never continuations."""
    w = np.lib.stride_tricks.sliding_window_view(loss, h + 1, axis=1)
    valid = (w[..., 0] < LOSS_THR) & np.isfinite(w).all(axis=2)
    y = np.full_like(loss, np.nan, dtype=float)
    y[:, :-h] = np.where(valid, (w[..., 1:] >= LOSS_THR).any(axis=2), np.nan)
    return y


def average_precision(y: np.ndarray, p: np.ndarray) -> float | None:
    """Noninterpolated PR area, with equal scores handled as a group."""
    if not y.sum():
        return None
    order = np.argsort(-p)
    ends = np.flatnonzero(np.r_[np.diff(p[order]) != 0, True])
    tp = np.cumsum(y[order])[ends]
    return float(np.diff(np.r_[0, tp]) @ (tp / (ends + 1)) / tp[-1])


def threshold(p: np.ndarray, tail_fraction: float) -> float:
    warm = p[:, SLOTS_PER_DAY : WARMUP - 1]
    warm = np.sort(warm[np.isfinite(warm)])
    if not len(warm):
        return 1.0
    return float(warm[max(0, len(warm) - 1 - int(tail_fraction * len(warm)))])


def replay(
    loss: np.ndarray,
    p: np.ndarray,
    offsets: np.ndarray | None,
    h: int,
    cutoff: float,
    budget: float,
    *,
    start: int = WARMUP,
) -> tuple[np.ndarray, np.ndarray, int]:
    """One outstanding alert per site. Reserve a false-alert token until a verified hit.

    No credit for first-bin zero-second leads. Without packet times, lead is an
    upper bound at the end of the onset bin. Never impute an onset across a gap.
    """
    n, slots = loss.shape
    issued = np.zeros_like(loss, dtype=bool)
    leads = np.zeros_like(loss, dtype=float)
    active = np.full(n, -1)
    charged = exposure = censored = 0
    for t in range(start - 1, slots):
        known = np.isfinite(loss[:, t])
        open_ = active >= 0
        gap = open_ & ~known
        censored += int(gap.sum())
        fail = open_ & (loss[:, t] >= LOSS_THR)
        if fail.any():
            timestamp = 300 if offsets is None else offsets[fail, t]
            elapsed = (t - 1 - active[fail]) * 300 + timestamp
            leads[fail, t] = elapsed
            charged -= int((elapsed > 0).sum())
        active[gap | fail | ((t - active) >= h)] = -1
        if t == slots - 1:
            break
        exposure += int(known.sum())
        available = int(budget * exposure / SLOTS_PER_DAY) - charged
        if available > 0:
            # Keep one token for calibrated exceedances. Allocate excess tokens
            # to the highest current positive risks when historical scores drift.
            cand = np.flatnonzero(
                (active < 0) & (loss[:, t] < LOSS_THR) & (p[:, t] > 0)
            )
            ranked = cand[np.argsort(-p[cand, t], kind="stable")[:available]]
            chosen = ranked[
                (np.arange(len(ranked)) < available - 1) | (p[ranked, t] > cutoff)
            ]
            active[chosen] = t
            issued[chosen, t] = True
            charged += len(chosen)
    return issued, leads, censored + int((active >= 0).sum())


def tail_mass(y: np.ndarray, p: np.ndarray, max_fp: int) -> float:
    """Transfer the fraction above the historical negative cutoff, excluding ties."""
    neg = np.sort(p[y == 0])
    if not len(neg):
        raise ValueError("missing calibration negatives")
    cut = neg[-1 - max_fp] if max_fp < len(neg) else -1
    return float((p[np.isfinite(y)] > cut).mean())


def _probability(y: np.ndarray, p: np.ndarray, ref: float) -> dict:
    brier = float(np.mean((p - y) ** 2))
    residual = np.bincount(np.minimum(9, (10 * p).astype(int)), weights=p - y)
    high = np.maximum(p, 1 - p) >= 0.9
    errors = int(((p[high] >= 0.5) != y[high]).sum())
    return {
        "pr_auc": average_precision(y, p),
        "brier": brier,
        "bss_vs_trailing": 1 - brier / ref,
        "ece10": float(np.abs(residual).sum() / len(y)),
        "mean_risk": float(p.mean()),
        "confidence_ge_90": int(high.sum()),
        "errors_ge_90": errors,
        "error_rate_ge_90": errors / int(high.sum()) if high.any() else None,
        "log_loss_bits": float(-np.log2(np.where(y, p, 1 - p)).mean()),
    }


def _event_report(
    issued: np.ndarray,
    lead: np.ndarray,
    unknown: int,
    events: np.ndarray,
    precursors: np.ndarray,
    days: float,
    offsets_known: bool,
) -> dict:
    hits = lead > 0
    tp, sent, total = int(hits.sum()), int(issued.sum()), int(events.sum())
    return {
        "tp": tp,
        "missed": total - tp,
        "fp_confirmed": sent - tp - unknown,
        "unresolved": unknown,
        "fa_day_upper": (sent - tp) / days,
        "precision_lower": tp / sent if sent else None,
        "recall": tp / total if total else None,
        "f1_lower": 2 * tp / (sent + total) if sent + total else None,
        "tp_with_precursor": int((hits & precursors).sum()),
        "tp_without_precursor": int((hits & ~precursors).sum()),
        "sites_warned": int(hits.any(axis=1).sum()),
        "lead_seconds_mean": float(lead[hits].mean()) if tp else None,
        "lead_seconds_min": float(lead[hits].min()) if tp else None,
        "strict_leads_ge_300s": int((lead >= 300).sum()) if offsets_known else None,
    }


def _paired_ci(delta: np.ndarray, counts: np.ndarray) -> list[float] | None:
    """Site bootstrap, conditional on the realized shared-budget decisions."""
    rng = np.random.default_rng(13)
    draw = rng.integers(len(counts), size=(2000, len(counts)))
    count = counts[draw].sum(axis=1)
    ok = count > 0
    if not ok.any():
        return None
    z = delta[draw].sum(axis=1)[ok] / count[ok]
    return [float(delta.sum() / counts.sum()), *np.quantile(z, [0.025, 0.975]).tolist()]


def _days(loss: np.ndarray) -> float:
    return int(np.isfinite(loss[:, WARMUP - 1 : -1]).sum()) / SLOTS_PER_DAY


def score(
    training: np.ndarray,
    calibration: np.ndarray,
    data: np.ndarray,
    offsets: np.ndarray | None,
    *,
    horizons: tuple[int, ...] = (1, 3, 6, 12),
) -> dict:
    for a in (training, calibration, data):
        validate(a)
    loss = data[:, :, 0]
    n, slots = loss.shape
    days = _days(loss)
    if not days or min(slots, calibration.shape[1]) <= WARMUP + max(horizons):
        raise ValueError("insufficient evaluation data")
    events = onsets(loss)
    if offsets is not None and (
        offsets.shape != loss.shape
        or not np.isfinite(offsets[events]).all()
        or (offsets[events] < 0).any()
        or (offsets[events] >= 300).any()
    ):
        raise ValueError("invalid onset offsets")
    x = features(data)
    xc = features(calibration)
    signals = (x[..., 5] >= 2) | (x[..., 6] >= 2) | (x[..., 8] > 0) | (x[..., 9] > 0)
    precursors = np.zeros_like(events)
    precursors[:, 1:] = signals[:, :-1]
    prior_loss = loss[:, WARMUP - 1 : -1]
    now = loss[:, WARMUP:]
    summary = {
        "sites": n,
        "slots": slots,
        "observed_probe_days": days,
        "channel_coverage": np.isfinite(data).mean(axis=(0, 1)).tolist(),
        "lead_type": "first_loss_sample"
        if offsets is not None
        else "bin_end_upper_bound",
        "observed_onsets": int(events.sum()),
        "sites_with_onsets": int(events.any(axis=1).sum()),
        "onsets_with_precursor": int((events & precursors).sum()),
        "onsets_without_precursor": int((events & ~precursors).sum()),
        "missing_to_loss": int((~np.isfinite(prior_loss) & (now >= LOSS_THR)).sum()),
        "continuation_bins": int(((prior_loss >= LOSS_THR) & (now >= LOSS_THR)).sum()),
        "escalation_bins": int(((prior_loss >= LOSS_THR) & (now > prior_loss)).sum()),
        "recovery_bins": int(((prior_loss >= LOSS_THR) & (now < LOSS_THR)).sum()),
        "horizons": {},
    }
    one_step = prior(training, 1)
    filter_cal = regime(calibration[:, :, 0], one_step)
    filter_test = regime(loss, one_step)
    for h in horizons:
        base = prior(training, h)
        historical = forecast(calibration, h, base, x=xc)
        historical["regime"] = filter_cal[h]
        past = targets(calibration[:, :, 0], h)
        past[:, : WARMUP - 1] = np.nan
        scores = forecast(data, h, base, x=x)
        scores["regime"] = filter_test[h]
        labels = targets(loss, h)
        labels[:, : WARMUP - 1] = np.nan
        valid = np.isfinite(labels)
        y = labels[valid]
        if not len(y):
            raise ValueError("no complete windows")
        ref = float(np.mean((scores["trailing_prevalence"][valid] - y) ** 2))
        models, hits, bits = {}, {}, {}
        for name, p in scores.items():
            result = _probability(y, p[valid], ref)
            bits[name] = np.nansum(
                np.where(valid, -np.log2(np.where(labels, p, 1 - p)), 0), axis=1
            )
            result["budgets"] = {}
            for budget in BUDGETS:
                allowed = int(_days(calibration[:, :, 0]) * budget)
                tail = tail_mass(past, historical[name], allowed)
                cut = threshold(p, tail)
                issued, lead, unknown = replay(loss, p, offsets, h, cut, budget)
                metrics = _event_report(
                    issued, lead, unknown, events, precursors, days, offsets is not None
                )
                if metrics["fa_day_upper"] > budget + 1e-12:
                    raise ArithmeticError("alert budget exceeded")
                hits[name, budget] = (lead > 0).sum(axis=1)
                result["budgets"][str(budget)] = dict(metrics, threshold=cut, tail=tail)
            models[name] = result
        paired = {}
        for name in models:
            if name != "hazard":
                paired[name] = {
                    "bits_saved_per_window": _paired_ci(
                        bits[name] - bits["hazard"], valid.sum(axis=1)
                    ),
                    "recall_delta": {
                        str(b): _paired_ci(
                            hits["hazard", b] - hits[name, b], events.sum(axis=1)
                        )
                        for b in BUDGETS
                    },
                }
        summary["horizons"][f"{5 * h}m"] = {
            "windows": len(y),
            "positive_windows": int(y.sum()),
            "prior": base,
            "models": models,
            "hazard_vs_comparator_site_ci95": paired,
        }
    return summary


def _read(path: Path, channels: set[int]) -> np.ndarray:
    panel = np.load(path, allow_pickle=False, mmap_mode="r")
    if (
        not isinstance(panel, np.ndarray)
        or panel.ndim != 3
        or panel.shape[2] not in channels
    ):
        raise ValueError("unexpected Atlas panel shape")
    validate(panel[:, :, :6])
    return panel


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path(".venv"))
    parser.add_argument("--output", type=Path, required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--panel", type=Path)
    group.add_argument("--development", action="store_true")
    args = parser.parse_args()
    start = perf_counter()
    w1 = np.concatenate(
        [_read(args.cache / f"g11/atlas11_mm_{i}.npy", {6}) for i in range(8)]
    )
    w2 = np.concatenate(
        [
            _read(args.cache / f"g12/atlas12_w2_{i}.npy", {11})[:, :, :6]
            for i in range(8)
        ]
    )
    if args.development:
        train, calibration, test = w1[:, :1152], w1[:, 1152:], w2
    else:
        train, calibration, test = w1, w2, _read(args.panel, {6, 7})
    offsets = test[:, :, 6] if test.shape[2] == 7 else None
    report = score(train, calibration, test[:, :, :6].copy(), offsets)
    report.update(
        {
            "protocol": "genesis-xiii-atlas-v3",
            "classification": "EXPOSED_REGRESSION_ONLY",
            "promotion_eligible": False,
            "split": "W1 days 1-4 / W1 days 5-8 / W2"
            if args.development
            else "W1 / W2 / new sites",
            "array_sha256": [
                hashlib.sha256(a.tobytes()).hexdigest()
                for a in (train, calibration, test)
            ],
            "elapsed_seconds": round(perf_counter() - start, 3),
        }
    )
    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_text(
        json.dumps(report, allow_nan=False, indent=2) + "\n", encoding="utf-8"
    )
    print(args.output, report["observed_onsets"], report["elapsed_seconds"])


if __name__ == "__main__":
    main()
