"""Score frozen SMD blind-ID predictions after their independent digest lock."""

import hashlib
import itertools
import json
from pathlib import Path

import numpy as np
from sklearn.metrics import roc_curve

from backend.timeseries_intelligence import compute_tsbad_range_vus_pr
from scripts.score_smd_subspace_pairs import evaluate


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def score(root, labels, expected_manifest, challenger="regime_conditional"):
    bound = root / "manifest.json"
    if digest(bound) != expected_manifest:
        raise ValueError("prediction manifest mismatch")
    meta = json.loads(bound.read_text())
    names = meta["column_order"]
    if (
        challenger not in names
        or len(names) != len(set(names))
        or set(meta["cases"]) != {p.stem for p in root.glob("*.npz")}
    ):
        raise ValueError("incomplete roster or duplicate arms")
    results, label_hashes = {}, {}
    for machine, m in sorted(meta["cases"].items()):
        payload = root / f"{machine}.npz"
        if digest(payload) != m["prediction_sha256"]:
            raise ValueError("prediction mismatch")
        path = labels / f"{machine}.labels"
        y = np.loadtxt(path, dtype=float, ndmin=1)
        label_hashes[machine] = digest(path)
        if len(y) != m["test_rows"] or not np.isin(y, (0, 1)).all():
            raise ValueError("label/observation mismatch")
        y = y.astype(bool)
        with np.load(payload, allow_pickle=False) as blob:
            s, f = blob["scores"], blob["flags"]
        if (
            s.shape != (len(y), len(names))
            or f.shape != s.shape
            or f.dtype != bool
            or not np.isfinite(s).all()
        ):
            raise ValueError("invalid frozen matrices")
        results[machine] = {}
        for i, name in enumerate(names):
            r = evaluate(y, s[:, i], f[:, i])
            r["vus_pr_w20_t250"] = compute_tsbad_range_vus_pr(
                y, s[:, i], sliding_window=20, thre=250
            )
            starts = np.flatnonzero(f[:, i] & ~np.r_[False, f[:-1, i]])
            hit = len(r["new_start_delays_samples"])
            r["strict_event_f1"] = 2 * hit / (r["episodes"] + len(starts))
            r["alert_points"] = int(np.sum(f[:, i]))
            r["alert_starts"] = len(starts)
            r["new_start_hits"] = hit
            r["overlap_hits"] = len(r["overlap_delays_samples"])
            # Held ROC operating coordinates are oracle diagnostics, never production thresholds.
            fpr, tpr, _ = roc_curve(y, s[:, i], drop_intermediate=False)
            r["oracle_recall_at_fpr_1pct"] = float(np.max(tpr[fpr <= 0.01]))
            r["oracle_fpr_at_recall_80pct"] = float(np.min(fpr[tpr >= 0.80]))
            results[machine][name] = r
    totals = {}
    for name in names:
        group = [v[name] for v in results.values()]
        tot = {
            k: sum(r[k] for r in group)
            for k in [
                "tp",
                "fp",
                "tn",
                "fn",
                "episodes",
                "new_start_hits",
                "overlap_hits",
                "carried_in",
                "false_starts_outside_truth",
                "duplicate_starts_within_episode",
                "alert_points",
                "alert_starts",
            ]
        }
        tp, fp, tn, fn = (tot[k] for k in ("tp", "fp", "tn", "fn"))
        d = [x for r in group for x in r["new_start_delays_samples"]]
        n = tp + fp + tn + fn
        totals[name] = {
            **tot,
            "macro_f1": float(np.mean([r["f1"] for r in group])),
            "pooled_f1": 2 * tp / (2 * tp + fp + fn),
            "pooled_fpr": fp / (fp + tn),
            "time_in_alert": tot["alert_points"] / n,
            "strict_event_recall": tot["new_start_hits"] / tot["episodes"],
            "missed_new_start": tot["episodes"] - tot["new_start_hits"],
            "strict_event_f1": 2
            * tot["new_start_hits"]
            / (tot["episodes"] + tot["alert_starts"]),
            "median_and_p90_detected_delay": np.quantile(d, [0.5, 0.9]).tolist()
            if d
            else None,
            "worst_machine_f1": min(r["f1"] for r in group),
            **{
                f"macro_{k}": float(np.mean([r[k] for r in group]))
                for k in [
                    "average_precision",
                    "roc_auc",
                    "vus_pr_w20_t250",
                    "oracle_recall_at_fpr_1pct",
                    "oracle_fpr_at_recall_80pct",
                ]
            },
        }
    ci = {}
    for base in [m for m in names if m != challenger]:
        diffs = np.array(
            [
                [
                    r[challenger][k] - r[base][k]
                    for k in ["f1", "average_precision", "strict_event_f1"]
                ]
                for r in results.values()
            ]
        )
        vals = np.asarray(
            [
                diffs[list(idx)].mean(axis=0)
                for idx in itertools.product(range(len(diffs)), repeat=len(diffs))
            ]
        )
        ci[base] = {
            k: np.quantile(vals[:, i], [0.025, 0.975]).tolist()
            for i, k in enumerate(
                ["macro_f1_delta_95", "macro_ap_delta_95", "macro_event_f1_delta_95"]
            )
        }
    return {
        "prediction_manifest_sha256": expected_manifest,
        "source": meta["source_commit"],
        "machines": results,
        "summary": totals,
        "label_sha256": label_hashes,
        "paired_machine_bootstrap": ci,
        "paired_challenger": challenger,
        "limits": f"{len(results)} public machines; earliest new alert start within a truth episode matches once. Carry-in overlap separately; redundant starts count against event precision. Latencies conditional on detected episodes (samples only). ROC matched operating coordinates clairvoyant diagnostics. No production promotion.",
    }


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("predictions", type=Path)
    ap.add_argument("labels", type=Path)
    ap.add_argument("manifest_sha256")
    ap.add_argument("--challenger", default="regime_conditional")
    args = ap.parse_args()
    print(
        json.dumps(
            score(args.predictions, args.labels, args.manifest_sha256, args.challenger),
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
    )
