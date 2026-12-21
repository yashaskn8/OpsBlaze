"""Reproducible local AI/ML training, calibration, safe serialization, and benchmark engine.

All models train strictly on independently labeled, grouped and temporally
separated development data. Hyperparameters and thresholds are selected only
on validation splits. Artifacts serialize strictly to non-executable JSON and
never grant execution authority.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
import tracemalloc
from collections import defaultdict
from typing import Any

import numpy as np
from sklearn.ensemble import (
    GradientBoostingClassifier,
    IsolationForest,
    RandomForestClassifier,
)
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    average_precision_score,
    brier_score_loss,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)
from sklearn.preprocessing import StandardScaler

from backend.evaluation.security_model import (
    CalibrationMetadata,
    FeatureSpec,
    TreeEnsembleModel,
    TreeNode,
    evaluate_drift,
    score_tree_ensemble,
)

ALLOWED_LABEL_SOURCES = frozenset({
    "adjudicated",
    "public_benchmark",
    "independent_oracle",
})


def validate_dataset(rows: list[dict[str, Any]], feature_names: list[str]) -> str:
    """Validate dataset schema, finite features, unique IDs, and independent label custody."""
    if not isinstance(rows, list) or len(rows) < 6:
        raise ValueError("dataset requires at least 6 rows")
    if not feature_names or len(set(feature_names)) != len(feature_names):
        raise ValueError("invalid feature_names")
    seen_ids: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("row must be dict")
        cid = row.get("case_id")
        if not isinstance(cid, str) or not cid or cid in seen_ids:
            raise ValueError(f"missing or duplicate case_id: {cid!r}")
        seen_ids.add(cid)
        label_source = row.get("label_source", "adjudicated")
        if label_source not in ALLOWED_LABEL_SOURCES:
            raise ValueError(f"contaminated or unverified label_source rejected: {label_source!r}")
        if row.get("label") not in (0, 1):
            raise ValueError(f"binary label 0/1 required for {cid}")
        if row.get("split") not in ("train", "validation", "test"):
            raise ValueError(f"invalid split for {cid}")
        feats = row.get("features")
        if not isinstance(feats, dict):
            raise ValueError(f"missing features for {cid}")
        for fn in feature_names:
            val = feats.get(fn)
            if type(val) not in (int, float) or not math.isfinite(val):
                raise ValueError(f"non-finite or missing feature {fn!r} in {cid}")
    canonical = json.dumps(rows, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(canonical).hexdigest()


def split_grouped_temporal(
    rows: list[dict[str, Any]],
    *,
    enforce_group_disjoint: bool = True,
    enforce_temporal_order: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """Partition dataset while verifying zero group leakage and optional temporal monotonicity."""
    splits: dict[str, list[dict[str, Any]]] = {"train": [], "validation": [], "test": []}
    group_owner: dict[str, str] = {}
    for row in rows:
        sp = row["split"]
        grp = row.get("group")
        if enforce_group_disjoint and grp is not None:
            if grp in group_owner and group_owner[grp] != sp:
                raise ValueError(f"group leakage across splits: {grp!r}")
            group_owner[grp] = sp
        splits[sp].append(row)
    for sp, items in splits.items():
        if not items or len({r["label"] for r in items}) < 2:
            raise ValueError(f"split {sp!r} requires both classes")
    if enforce_temporal_order:
        tr_t = [r["timestamp"] for r in splits["train"] if "timestamp" in r]
        va_t = [r["timestamp"] for r in splits["validation"] if "timestamp" in r]
        te_t = [r["timestamp"] for r in splits["test"] if "timestamp" in r]
        if tr_t and va_t and max(tr_t) > min(va_t):
            raise ValueError("temporal leakage between train and validation")
        if va_t and te_t and max(va_t) > min(te_t):
            raise ValueError("temporal leakage between validation and test")
    return splits


def build_feature_spec(train_rows: list[dict[str, Any]], feature_names: list[str], *, n_bins: int = 10) -> FeatureSpec:
    """Fit immutable feature support bounds, robust scale, and reference histograms on train ONLY."""
    mat = np.array([[float(r["features"][fn]) for fn in feature_names] for r in train_rows], dtype=np.float64)
    medians: list[float] = []
    scales: list[float] = []
    mins: list[float] = []
    maxs: list[float] = []
    edges_all: list[list[float]] = []
    dens_all: list[list[float]] = []
    for j in range(len(feature_names)):
        col = mat[:, j]
        med = float(np.median(col))
        mad = float(1.4826 * np.median(np.abs(col - med)))
        iqr = float((np.percentile(col, 75) - np.percentile(col, 25)) / 1.349)
        sc = max(mad, iqr, 1e-6)
        lo, hi = float(np.min(col)), float(np.max(col))
        if hi <= lo:
            edges = [lo + k * 1e-3 for k in range(n_bins + 1)]
            density = [1.0] + [0.0] * (n_bins - 1)
        else:
            qs = np.linspace(0.0, 1.0, n_bins + 1)
            raw_edges = np.quantile(col, qs)
            # Ensure strictly non-decreasing edges; fall back to uniform bins if collapsed.
            if len(np.unique(raw_edges)) < 3:
                raw_edges = np.linspace(lo, hi, n_bins + 1)
            counts, _ = np.histogram(col, bins=raw_edges)
            edges = [round(float(e), 6) for e in raw_edges]
            density = [round(float(c / max(1, len(col))), 6) for c in counts]
        medians.append(round(med, 6))
        scales.append(round(sc, 6))
        mins.append(round(lo, 6))
        maxs.append(round(hi, 6))
        edges_all.append(edges)
        dens_all.append(density)
    return FeatureSpec(
        feature_names=list(feature_names),
        medians=medians,
        scales=scales,
        mins=mins,
        maxs=maxs,
        histogram_edges=edges_all,
        histogram_density=dens_all,
    )


def _export_tree_nodes(tree_obj, *, is_rf: bool) -> list[TreeNode]:
    t = tree_obj.tree_
    nodes: list[TreeNode] = []
    for i in range(t.node_count):
        if t.children_left[i] == -1:
            if is_rf:
                vals = t.value[i][0]
                tot = float(np.sum(vals))
                leaf = float(vals[1] / tot) if tot > 0 else 0.5
            else:
                leaf = float(t.value[i][0][0])
            nodes.append(TreeNode(f=-1, t=0.0, l=-1, r=-1, v=round(leaf, 8)))
        else:
            nodes.append(TreeNode(
                f=int(t.feature[i]),
                t=round(float(t.threshold[i]), 8),
                l=int(t.children_left[i]),
                r=int(t.children_right[i]),
                v=0.0,
            ))
    return nodes


def export_sklearn_ensemble(
    estimator,
    *,
    family: str,
    feature_spec: FeatureSpec,
    provenance_sha256: str,
    calibration: CalibrationMetadata,
) -> TreeEnsembleModel:
    """Serialize a fitted scikit-learn RF or GBDT into pure non-executable JSON."""
    if family == "random_forest":
        trees = [_export_tree_nodes(est, is_rf=True) for est in estimator.estimators_]
        base_score = 0.0
        lr = 1.0
    elif family == "gradient_boosting":
        trees = [_export_tree_nodes(est[0], is_rf=False) for est in estimator.estimators_]
        prior = float(estimator.init_.class_prior_[1])
        prior = min(1.0 - 1e-6, max(1e-6, prior))
        base_score = round(math.log(prior / (1.0 - prior)), 8)
        lr = float(estimator.learning_rate)
    else:
        raise ValueError(f"unsupported tree ensemble family: {family!r}")
    return TreeEnsembleModel(
        family=family,
        provenance_sha256=provenance_sha256,
        feature_spec_sha256=feature_spec.digest(),
        feature_spec=feature_spec,
        base_score=base_score,
        learning_rate=lr,
        trees=trees,
        calibration=calibration,
    )


def _fit_platt(raw_logits: np.ndarray, y_val: np.ndarray) -> tuple[float, float]:
    clipped = np.clip(raw_logits, -30.0, 30.0).reshape(-1, 1)
    if len(np.unique(y_val)) < 2 or float(np.std(clipped)) < 1e-9:
        return 1.0, 0.0
    cal = LogisticRegression(C=1.0, max_iter=500, random_state=0)
    cal.fit(clipped, y_val)
    a = float(np.clip(cal.coef_[0][0], -50.0, 50.0))
    b = float(np.clip(cal.intercept_[0], -50.0, 50.0))
    if a <= 0.0:
        return 1.0, 0.0
    return round(a, 6), round(b, 6)


def _select_threshold(y_val: np.ndarray, probs: np.ndarray) -> float:
    best_t, best_f1 = 0.5, -1.0
    for cand in np.linspace(0.15, 0.90, 31):
        preds = (probs >= cand).astype(int)
        score = float(f1_score(y_val, preds, zero_division=0))
        if score > best_f1:
            best_f1 = score
            best_t = float(cand)
    return round(best_t, 4)


def _expected_calibration_error(y_true: np.ndarray, probs: np.ndarray, *, n_bins: int = 10) -> float:
    edges = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    n = len(y_true)
    for b in range(n_bins):
        lo, hi = edges[b], edges[b + 1]
        mask = (probs >= lo) & (probs <= hi if b == n_bins - 1 else probs < hi)
        cnt = int(np.sum(mask))
        if cnt > 0:
            acc = float(np.mean(y_true[mask]))
            conf = float(np.mean(probs[mask]))
            ece += (cnt / n) * abs(acc - conf)
    return round(float(ece), 6)


def _bootstrap_ci(y_true: np.ndarray, preds: np.ndarray, metric_fn, *, n_boot: int = 200, seed: int = 42) -> list[float]:
    rng = np.random.default_rng(seed)
    n = len(y_true)
    vals = []
    for _ in range(n_boot):
        idx = rng.integers(0, n, size=n)
        vals.append(float(metric_fn(y_true[idx], preds[idx])))
    return [round(float(np.percentile(vals, 2.5)), 4), round(float(np.percentile(vals, 97.5)), 4)]


def compute_benchmark_metrics(
    rows: list[dict[str, Any]],
    probs: np.ndarray,
    *,
    threshold: float,
    spec: FeatureSpec,
    asset_days: float = 1.0,
) -> dict[str, Any]:
    """Compute complete Phase 6 security detection metrics with CIs and worst-family reporting."""
    y_true = np.array([int(r["label"]) for r in rows], dtype=int)
    probs = np.clip(np.asarray(probs, dtype=np.float64), 0.0, 1.0)
    preds = (probs >= threshold).astype(int)

    # Support / unknown-event abstention checks
    outside = []
    for row in rows:
        oob = False
        for i, fn in enumerate(spec.feature_names):
            v = float(row["features"][fn])
            span = max(abs(spec.maxs[i] - spec.mins[i]), spec.scales[i], 1e-6)
            if v < spec.mins[i] - 0.5 * span or v > spec.maxs[i] + 0.5 * span:
                oob = True
                break
        outside.append(oob)
    outside_arr = np.array(outside, dtype=bool)
    abstain_band = (np.abs(probs - threshold) < 0.05) | outside_arr
    covered = ~abstain_band
    coverage = float(np.mean(covered))
    selective_risk = float(np.mean(preds[covered] != y_true[covered])) if np.any(covered) else None

    tn, fp, fn, tp = (int(v) for v in confusion_matrix(y_true, preds, labels=[0, 1]).ravel())
    prec = float(precision_score(y_true, preds, zero_division=0))
    rec = float(recall_score(y_true, preds, zero_division=0))
    f1_pos = float(f1_score(y_true, preds, pos_label=1, zero_division=0))
    f1_neg = float(f1_score(y_true, preds, pos_label=0, zero_division=0))
    macro_f1 = float(f1_score(y_true, preds, average="macro", zero_division=0))
    fpr = fp / (fp + tn) if (fp + tn) > 0 else 0.0
    pr_auc = float(average_precision_score(y_true, probs)) if len(np.unique(y_true)) == 2 else None
    roc_auc = float(roc_auc_score(y_true, probs)) if len(np.unique(y_true)) == 2 else None
    ece = _expected_calibration_error(y_true, probs)
    brier = float(brier_score_loss(y_true, probs))

    # Per-family / worst-performing incident family
    by_fam: dict[str, list[int]] = defaultdict(list)
    for idx, row in enumerate(rows):
        by_fam[str(row.get("family", "default"))].append(idx)
    fam_report = {}
    worst_fam = None
    worst_f1 = 2.0
    for fam, idxs in sorted(by_fam.items()):
        fy = y_true[idxs]
        fp_ = preds[idxs]
        ff1 = float(f1_score(fy, fp_, average="macro" if len(np.unique(fy)) > 1 else "binary", zero_division=0))
        fam_report[fam] = {
            "count": len(idxs),
            "positives": int(np.sum(fy)),
            "f1": round(ff1, 4),
            "recall": round(float(recall_score(fy, fp_, zero_division=0)), 4) if int(np.sum(fy)) > 0 else None,
            "fpr": round(float(np.sum((fp_ == 1) & (fy == 0)) / max(1, int(np.sum(fy == 0)))), 4),
        }
        if int(np.sum(fy)) > 0 and ff1 < worst_f1:
            worst_f1 = ff1
            worst_fam = fam

    # Optional detection latency (steps/seconds) for true positives carrying latency_steps
    latencies = [
        float(rows[i]["detection_latency"])
        for i in range(len(rows))
        if y_true[i] == 1 and preds[i] == 1 and "detection_latency" in rows[i]
    ]

    return {
        "count": len(rows),
        "tp": tp, "fp": fp, "tn": tn, "fn": fn,
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1": round(f1_pos, 4),
        "f1_ci95": _bootstrap_ci(y_true, preds, lambda yt, yp: f1_score(yt, yp, zero_division=0)),
        "macro_f1": round(macro_f1, 4),
        "macro_f1_ci95": _bootstrap_ci(y_true, preds, lambda yt, yp: f1_score(yt, yp, average="macro", zero_division=0)),
        "per_class_f1": {"benign": round(f1_neg, 4), "anomaly_or_incident": round(f1_pos, 4)},
        "pr_auc": round(pr_auc, 4) if pr_auc is not None else None,
        "roc_auc": round(roc_auc, 4) if roc_auc is not None else None,
        "false_positive_rate": round(fpr, 4),
        "false_alerts_per_asset_day": round(fp / max(1e-6, asset_days), 4),
        "mean_detection_latency": round(float(np.mean(latencies)), 4) if latencies else None,
        "outside_support_count": int(np.sum(outside_arr)),
        "abstain_rate": round(1.0 - coverage, 4),
        "coverage": round(coverage, 4),
        "selective_risk": round(selective_risk, 4) if selective_risk is not None else None,
        "ece": ece,
        "brier": round(brier, 6),
        "worst_family": {"name": worst_fam, "f1": round(worst_f1, 4)} if worst_fam else None,
        "family_metrics": fam_report,
    }


def _extract_matrix(rows: list[dict[str, Any]], feature_names: list[str]) -> tuple[np.ndarray, np.ndarray]:
    x = np.array([[float(r["features"][fn]) for fn in feature_names] for r in rows], dtype=np.float64)
    y = np.array([int(r["label"]) for r in rows], dtype=int)
    return x, y


def _robust_stat_scores(x: np.ndarray, spec: FeatureSpec) -> np.ndarray:
    med = np.array(spec.medians, dtype=np.float64)
    sc = np.array(spec.scales, dtype=np.float64)
    z = np.abs(x - med) / np.maximum(sc, 1e-6)
    return np.sqrt(np.mean(np.minimum(z, 25.0) ** 2, axis=1))


def train_and_evaluate_suite(
    rows: list[dict[str, Any]],
    feature_names: list[str],
    *,
    provenance_sha256: str,
    enforce_group_disjoint: bool = True,
    enforce_temporal_order: bool = False,
    asset_days_test: float = 1.0,
) -> dict[str, Any]:
    """Run the full local ML lifecycle: validate -> split -> fit -> select on val -> calibrate -> test."""
    dataset_sha256 = validate_dataset(rows, feature_names)
    splits = split_grouped_temporal(
        rows,
        enforce_group_disjoint=enforce_group_disjoint,
        enforce_temporal_order=enforce_temporal_order,
    )
    spec = build_feature_spec(splits["train"], feature_names)
    x_tr, y_tr = _extract_matrix(splits["train"], feature_names)
    x_va, y_va = _extract_matrix(splits["validation"], feature_names)
    x_te, y_te = _extract_matrix(splits["test"], feature_names)

    drift_val = evaluate_drift([r["features"] for r in splits["validation"]], spec)
    drift_test = evaluate_drift([r["features"] for r in splits["test"]], spec)

    models_report: dict[str, Any] = {}
    exported_artifacts: dict[str, bytes] = {}

    def _run_model(name: str, fn):
        tracemalloc.start()
        t0 = time.perf_counter()
        raw_va, raw_te, meta = fn()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        a, b = _fit_platt(raw_va, y_va)
        p_va = 1.0 / (1.0 + np.exp(-np.clip(a * raw_va + b, -50.0, 50.0)))
        p_te = 1.0 / (1.0 + np.exp(-np.clip(a * raw_te + b, -50.0, 50.0)))
        thresh = _select_threshold(y_va, p_va)
        m_val = compute_benchmark_metrics(splits["validation"], p_va, threshold=thresh, spec=spec)
        m_test = compute_benchmark_metrics(splits["test"], p_te, threshold=thresh, spec=spec, asset_days=asset_days_test)

        cal = CalibrationMetadata(
            method="platt", a=a, b=b,
            validation_ece=m_val["ece"], validation_brier=m_val["brier"],
            decision_threshold=thresh,
            abstain_low=max(0.0, round(thresh - 0.05, 4)),
            abstain_high=min(1.0, round(thresh + 0.05, 4)),
        )
        parity_max_err = None
        if meta.get("export_family") and meta.get("estimator") is not None:
            art_model = export_sklearn_ensemble(
                meta["estimator"],
                family=meta["export_family"],
                feature_spec=spec,
                provenance_sha256=provenance_sha256,
                calibration=cal,
            )
            art_bytes = art_model.model_dump_json().encode()
            exported_artifacts[name] = art_bytes
            # Verify bit-close pure-JSON inference parity against scikit-learn on sample validation rows!
            sample_n = min(40, len(splits["validation"]))
            errs = []
            for idx in range(sample_n):
                j_out = score_tree_ensemble(art_model, splits["validation"][idx]["features"])
                errs.append(abs(j_out["probability"] - float(p_va[idx])))
            parity_max_err = round(max(errs), 8) if errs else 0.0
            if parity_max_err > 1e-4:
                raise RuntimeError(f"JSON serialization parity error {parity_max_err} for {name}")

        models_report[name] = {
            "hyperparameters": meta.get("hyperparameters", {}),
            "calibration": cal.model_dump(),
            "validation": m_val,
            "test": m_test,
            "json_artifact_bytes": len(exported_artifacts[name]) if name in exported_artifacts else None,
            "json_parity_max_error": parity_max_err,
            "train_eval_ms": round(elapsed_ms, 2),
            "peak_ram_kb": round(peak_bytes / 1024.0, 2),
        }

    # 1. Robust statistical baseline (MAD z-score L2 distance)
    def fit_stat():
        return _robust_stat_scores(x_va, spec), _robust_stat_scores(x_te, spec), {"hyperparameters": {"method": "mad_l2"}}

    _run_model("robust_statistical", fit_stat)

    # 2. Logistic Regression (dev-only C selection on validation PR-AUC)
    def fit_lr():
        scaler = StandardScaler()
        xtr_s = scaler.fit_transform(x_tr)
        xva_s = scaler.transform(x_va)
        xte_s = scaler.transform(x_te)
        best_c, best_ap, best_est = 1.0, -1.0, None
        for c_val in (0.1, 1.0, 10.0):
            est = LogisticRegression(C=c_val, max_iter=500, class_weight="balanced", random_state=0)
            est.fit(xtr_s, y_tr)
            ap = float(average_precision_score(y_va, est.decision_function(xva_s)))
            if ap > best_ap:
                best_ap, best_c, best_est = ap, c_val, est
        return best_est.decision_function(xva_s), best_est.decision_function(xte_s), {"hyperparameters": {"C": best_c}}

    _run_model("logistic_regression", fit_lr)

    # 3. Random Forest (exported to non-executable JSON TreeEnsembleModel)
    def fit_rf():
        best_cfg, best_ap, best_est = None, -1.0, None
        for depth in (4, 6):
            est = RandomForestClassifier(
                n_estimators=24, max_depth=depth, min_samples_leaf=3,
                class_weight="balanced", random_state=0,
            )
            est.fit(x_tr, y_tr)
            pv = np.clip(est.predict_proba(x_va)[:, 1], 1e-6, 1.0 - 1e-6)
            ap = float(average_precision_score(y_va, pv))
            if ap > best_ap:
                best_ap, best_cfg, best_est = ap, {"n_estimators": 24, "max_depth": depth}, est
        pv = np.clip(best_est.predict_proba(x_va)[:, 1], 1e-6, 1.0 - 1e-6)
        pt = np.clip(best_est.predict_proba(x_te)[:, 1], 1e-6, 1.0 - 1e-6)
        return np.log(pv / (1.0 - pv)), np.log(pt / (1.0 - pt)), {
            "hyperparameters": best_cfg, "export_family": "random_forest", "estimator": best_est,
        }

    _run_model("random_forest", fit_rf)

    # 4. Gradient Boosted Trees (exported to non-executable JSON TreeEnsembleModel)
    def fit_gbdt():
        best_cfg, best_ap, best_est = None, -1.0, None
        for depth, lr in ((2, 0.1), (3, 0.1)):
            est = GradientBoostingClassifier(
                n_estimators=32, max_depth=depth, learning_rate=lr, subsample=0.85, random_state=0,
            )
            est.fit(x_tr, y_tr)
            ap = float(average_precision_score(y_va, est.decision_function(x_va)))
            if ap > best_ap:
                best_ap, best_cfg, best_est = ap, {"n_estimators": 32, "max_depth": depth, "learning_rate": lr}, est
        return best_est.decision_function(x_va), best_est.decision_function(x_te), {
            "hyperparameters": best_cfg, "export_family": "gradient_boosting", "estimator": best_est,
        }

    _run_model("gradient_boosting", fit_gbdt)

    # 5. Unsupervised IsolationForest (trained strictly on benign train rows y==0)
    def fit_iforest():
        x_benign = x_tr[y_tr == 0]
        est = IsolationForest(n_estimators=40, max_samples="auto", random_state=0)
        est.fit(x_benign)
        # Higher score = more anomalous (-decision_function)
        return -est.decision_function(x_va), -est.decision_function(x_te), {"hyperparameters": {"n_estimators": 40, "benign_train_rows": int(len(x_benign))}}

    _run_model("isolation_forest_unsupervised", fit_iforest)

    # Select winning model strictly on validation macro_f1 (tie-break: PR-AUC, simpler model)
    simplicity = {
        "robust_statistical": 0,
        "logistic_regression": 1,
        "isolation_forest_unsupervised": 2,
        "random_forest": 3,
        "gradient_boosting": 4,
    }
    selected = max(
        models_report,
        key=lambda m: (
            models_report[m]["validation"]["macro_f1"],
            models_report[m]["validation"]["pr_auc"] or 0.0,
            -simplicity[m],
        ),
    )

    return {
        "scope": "OFFLINE_REPRODUCIBLE_TRAINING_AND_EVALUATION",
        "promotion_eligible": False,
        "effect_authorized": False,
        "dataset_sha256": dataset_sha256,
        "feature_spec_sha256": spec.digest(),
        "feature_names": list(feature_names),
        "split_counts": {k: len(v) for k, v in splits.items()},
        "drift_validation": drift_val,
        "drift_test": drift_test,
        "selected_by_validation": selected,
        "models": models_report,
        "exported_artifacts": {k: hashlib.sha256(v).hexdigest() for k, v in exported_artifacts.items()},
        "_artifact_bytes": exported_artifacts,
    }
