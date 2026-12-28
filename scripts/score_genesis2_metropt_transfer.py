"""Score frozen compressor referrals against sparse reported windows, not exhaustive anomaly truth."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
from sklearn.metrics import average_precision_score, roc_auc_score

from backend.timeseries_intelligence import compute_tsbad_range_vus_pr


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def grade(root, features, admission, windows, manifest_pin):
    manifest = root / "manifest.json"
    if sha(manifest) != manifest_pin:
        raise ValueError("prediction manifest changed")
    m = json.loads(manifest.read_text())
    ad = json.loads(admission.read_text())
    w = json.loads(windows.read_text())
    payload = root / "metro01.npz"
    if (
        set(m["cases"]) != {"metro01"}
        or sha(payload) != m["cases"]["metro01"]["prediction_sha256"]
        or sha(features) != ad["held_sha256"]
    ):
        raise ValueError("prediction/input digest mismatch")
    with (
        np.load(payload, allow_pickle=False) as p,
        np.load(features, allow_pickle=False) as f,
    ):
        scores, flags, obs = p["scores"], p["flags"], p["observed"]
        known = f["test_mask"].any(axis=1)
        if not np.array_equal(known, f["test_row_count"] > 0):
            raise ValueError("source mask/count mismatch")
    names = m["column_order"]
    step = ad["grid"]["step_seconds"]
    n = ad["grid"]["held_bins"]
    if (
        scores.shape != flags.shape
        or scores.shape != (n, len(names))
        or flags.dtype != bool
        or obs.dtype != bool
        or obs.shape != (n,)
        or not np.array_equal(obs, known)
        or flags[~obs].any()
        or not np.isfinite(scores).all()
        or np.any(scores[~obs] != 0)
    ):
        raise ValueError("missingness/prediction contract violation")
    origin = np.datetime64(
        ad["grid"]["training_boundary_source_local"].replace(" ", "T"), "s"
    )
    l = origin + np.arange(n) * np.timedelta64(step, "s")
    r = l + np.timedelta64(step, "s")
    truth = np.zeros(n, bool)
    periods = []
    if len(w["windows"]) != 4:
        raise ValueError("provider-report denominator changed")
    for j, (start, end) in enumerate(w["windows"]):
        a = np.datetime64(start.replace(" ", "T"), "s")
        b = np.datetime64(end.replace(" ", "T"), "s")
        loc = (l < b) & (r > a)
        if not loc.any() or np.any(truth & loc) or b <= a:
            raise ValueError("invalid source report interval")
        truth |= loc
        ix = np.flatnonzero(loc)
        observed = np.flatnonzero(loc & obs)
        periods.append(
            (
                ix[0],
                ix[-1] + 1,
                a,
                j,
                {
                    "report_number": j + 1,
                    "bins": len(ix),
                    "observed_bins": len(observed),
                    "missing_bins": len(ix) - len(observed),
                    "onset_bin_observed": bool(obs[ix[0]]),
                    "first_observable_completion_delay_seconds": int(
                        (r[observed[0]] - a) / np.timedelta64(1, "s")
                    )
                    if len(observed)
                    else None,
                },
            )
        )
    if not (truth & obs).any() or not ((~truth) & obs).any():
        raise ValueError("observed label proxy lacks both classes")
    reports = {}
    match = {}
    counts = {}
    block = max(1, 86400 // step)
    groups = np.arange(n) // block
    B = int(groups[-1]) + 1
    for i, name in enumerate(names):
        a = flags[:, i]
        s = scores[:, i]
        starts = np.flatnonzero(a & ~np.r_[False, a[:-1]])
        tp = int((a & truth).sum())
        outside = int((a & ~truth).sum())
        miss = int((~a & truth).sum())
        details = []
        hits = {}
        for start, end, t, j, base in periods:
            new = starts[(starts >= start) & (starts < end)]
            overlap = np.flatnonzero(a[start:end])
            # Flag is observable only on actual bin completion, not before acquisition.
            if len(new):
                hits[j] = int((r[new[0]] - t) / np.timedelta64(1, "s"))
            details.append(
                {
                    **base,
                    "fresh_start_hit": bool(len(new)),
                    "new_start_delay_bins": int(new[0] - start) if len(new) else None,
                    "new_start_completion_delay_seconds": hits.get(j),
                    "overlap": bool(len(overlap)),
                    "carried_in": bool(start and a[start] and a[start - 1]),
                    "duplicate_starts": max(0, len(new) - 1),
                }
            )
        match[name] = hits
        after_gap = starts[(starts > 0) & ~obs[np.maximum(starts - 1, 0)]]
        reports[name] = {
            "report_overlap_referred_bins": tp,
            "outside_report_referred_bins": outside,
            "report_bins_without_referral": miss,
            "reported_window_overlap_f1_proxy": 2 * tp / (2 * tp + outside + miss),
            "outside_report_referral_fraction_of_observed_outside": outside
            / int((~truth & obs).sum()),
            "time_under_referral_full_grid": float(a.mean()),
            "observed_time_under_referral": float(a[obs].mean()),
            "fresh_start_hits": len(hits),
            "provider_windows": 4,
            "outside_report_starts": int((~truth[starts]).sum()),
            "all_starts": len(starts),
            "starts_after_missing_bin": len(after_gap),
            "outside_starts_after_missing_bin": int((~truth[after_gap]).sum()),
            "overlap_hits": sum(x["overlap"] for x in details),
            "carried_in": sum(x["carried_in"] for x in details),
            "duplicate_starts_within_report": sum(
                x["duplicate_starts"] for x in details
            ),
            "median_p90_new_start_completion_delay_seconds": np.quantile(
                list(hits.values()), [0.5, 0.9]
            ).tolist()
            if hits
            else None,
            "observed_report_average_precision_proxy": float(
                average_precision_score(truth[obs], s[obs])
            ),
            "observed_report_roc_auc_proxy": float(roc_auc_score(truth[obs], s[obs])),
            "full_grid_zero_missing_vus_pr_w20_t250_diagnostic": compute_tsbad_range_vus_pr(
                truth, s, sliding_window=20, thre=250
            ),
            "per_report": details,
        }
        counts[name] = np.array(
            [
                [
                    int((a & truth & (groups == j)).sum()),
                    int((a & ~truth & (groups == j)).sum()),
                    int((~a & truth & (groups == j)).sum()),
                ]
                for j in range(B)
            ]
        )
    draw = np.random.default_rng(20261228).integers(0, B, (4000, B))

    def boot(c):
        a, b, z = c[draw].sum(axis=1).T
        return np.divide(
            2 * a, 2 * a + b + z, out=np.zeros(len(a)), where=2 * a + b + z > 0
        )

    primary = "early_confirmation"
    paired = {}
    for name in names:
        if name == primary:
            continue
        a, b = match[primary], match[name]
        common = sorted(a.keys() & b.keys())
        paired[name] = {
            "overlap_f1_proxy_delta_95_same_stream_day_bootstrap": np.quantile(
                boot(counts[primary]) - boot(counts[name]), [0.025, 0.975]
            ).tolist(),
            "common_fresh_reports": len(common),
            "primary_only": len(a.keys() - b.keys()),
            "comparator_only": len(b.keys() - a.keys()),
            "paired_completion_delay_delta_seconds_median_p90": np.quantile(
                [a[j] - b[j] for j in common], [0.5, 0.9]
            ).tolist()
            if common
            else None,
        }
    return {
        "manifest_sha256": manifest_pin,
        "provider_report_sha256": sha(windows),
        "input_sha256": sha(features),
        "source": m["source_commit"],
        "full_grid_bins": n,
        "observed_bins": int(obs.sum()),
        "missing_bins": int((~obs).sum()),
        "report_overlap_bins": int(truth.sum()),
        "report_overlap_observed_bins": int((truth & obs).sum()),
        "report_overlap_missing_bins": int((truth & ~obs).sum()),
        "grid_step_seconds": step,
        "provider_events": 4,
        "primary": primary,
        "methods": reports,
        "paired_primary": paired,
        "day_bootstrap_blocks": B,
        "resource_receipts": m["cases"]["metro01"]["arms"],
        "limits": "One compressor stream and four company-reported air-leak maintenance windows, not exhaustive anomaly labels. Outside alerts are referrals, not verified false positives/normality; metrics are report-window proxy diagnostics only. Half-open report windows intersect fixed bins; each prediction occurs at right-edge completion, acquisition latency included. Gap resets induce possible extra starts and missing bins kept in operational denominator. AP/AUC observed-only; VUS is local TSB-compatible full-grid zero-sentinel diagnostic, twenty-bin buffer, not a full official benchmark score. Few events; same-event paired delays shown; conditional arm medians compare different detected subsets.",
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for n in ("root", "features", "admission", "windows"):
        p.add_argument(n, type=Path)
    p.add_argument("pin")
    a = p.parse_args()
    print(
        json.dumps(
            grade(a.root, a.features, a.admission, a.windows, a.pin),
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
    )
