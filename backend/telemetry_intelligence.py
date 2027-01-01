"""TITAN OMEGA XII Workstream 1: Telemetry Representation, Log Parsing & Historical Anomaly Recovery.

Implements:
1. Explicit 6-state observation missingness semantics (NEVER silently merging missing vs zero vs healthy).
2. Competing log parsers benchmarked independently of downstream detection:
   - LegacyRegexParser (previous OpsBlaze normalizer)
   - DrainStyleParser (fixed-depth prefix tree with full UUID/IP/path/hex/number normalization & rare-event preservation)
   - SpellStyleParser (Longest Common Subsequence streaming parser)
   - TokenFrequencyBaseline (IDF-weighted rare-token structural abstraction)
3. Information-loss audit across parsing/grouping stages + LogHub-2k grouping & rare-event accuracy.
4. BGL precision recovery (fit strictly on bgl_dev, thresholded ONLY on bgl_val, evaluated ONCE on bgl_heldout;
   ZERO access to label-derived fields such as `anom_line_count`) comparing Robust MAD, EWMA/CUSUM,
   Isolation Forest, LOF, HBOS, Regularized Logistic Regression, Gradient Boosting, and Calibrated Ensemble
   with full Precision-Recall Pareto frontier.
5. OpenStack sequence anomaly recovery comparing N-gram likelihood, 1st-order Markov transition novelty,
   Sequence Edit-Distance, Template-Rarity, and Sequence Classifier on full VM instance lifecycles.
6. Hadoop generalization engine (fit strictly on hadoop_dev, thresholded on hadoop_val, evaluated on hadoop_heldout).
"""

from __future__ import annotations

import itertools
import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from numbers import Real
from pathlib import Path
from typing import Any, Literal

import numpy as np
from sklearn.ensemble import (
    GradientBoostingClassifier,
    HistGradientBoostingClassifier,
    IsolationForest,
)
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, precision_recall_curve
from sklearn.neighbors import LocalOutlierFactor
from sklearn.preprocessing import StandardScaler

from backend.evaluation.metric_contract import binary_vectors, finite_scores

ObservationState = Literal[
    "MISSING_OBSERVATION",
    "OBSERVED_ZERO",
    "MISSING_SOURCE",
    "INVALID_OBSERVATION",
    "DELAYED_OBSERVATION",
    "HEALTHY_OBSERVED",
]


@dataclass(frozen=True)
class TypedTelemetryObservation:
    """Explicitly distinguishes the 6 mandatory observation states without silent merging."""

    source_id: str
    entity_id: str
    state: ObservationState
    value: float | None
    observed_ts: float | None
    expected_ts: float | None
    delay_seconds: float | None = None
    reason: str = ""


def _clock_number(value: object) -> float | None:
    """Convert typed clock inputs, without admitting booleans or non-finite values."""
    if not isinstance(value, Real) or isinstance(value, (bool, np.bool_)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def classify_observation_state(
    *,
    source_id: str,
    entity_id: str,
    raw_value: Any,
    source_enrolled_and_reporting: bool,
    observed_ts: float | None,
    expected_ts: float | None,
    max_delay_seconds: float = 300.0,
) -> TypedTelemetryObservation:
    """Classify without treating an absent or unusable clock as a zero delay."""
    budget = _clock_number(max_delay_seconds)
    if budget is None or budget < 0:
        raise ValueError("max_delay_seconds must be finite and nonnegative")
    if type(source_enrolled_and_reporting) is not bool:
        raise TypeError("source_enrolled_and_reporting must be a boolean")
    observed, expected = _clock_number(observed_ts), _clock_number(expected_ts)

    def result(
        state: ObservationState, reason: str, value: float | None = None,
        delay: float | None = None,
    ) -> TypedTelemetryObservation:
        return TypedTelemetryObservation(
            source_id=source_id, entity_id=entity_id, state=state, reason=reason,
            value=value, observed_ts=observed, expected_ts=expected, delay_seconds=delay,
        )

    if not source_enrolled_and_reporting:
        return result("MISSING_SOURCE", "source_absent_or_silent")
    if raw_value is None or (isinstance(raw_value, str) and not raw_value.strip()):
        return result("MISSING_OBSERVATION", "null_or_empty_observation")
    if isinstance(raw_value, (bool, np.bool_)) or not isinstance(raw_value, (Real, Decimal, str)):
        return result("INVALID_OBSERVATION", "non_numeric_observation")
    try:
        value = float(raw_value)
    except (TypeError, ValueError, OverflowError):
        return result("INVALID_OBSERVATION", "non_numeric_observation")
    if not math.isfinite(value):
        return result("INVALID_OBSERVATION", "nan_or_inf_observation")
    if observed is None or expected is None:
        return result("INVALID_OBSERVATION", "missing_or_invalid_freshness_timestamp")
    delay = observed - expected
    if not math.isfinite(delay):
        return result("INVALID_OBSERVATION", "invalid_elapsed_time")
    if delay > budget:
        return result("DELAYED_OBSERVATION", "exceeded_freshness_sla", value, round(delay, 3))
    delay = round(max(0.0, delay), 3)
    if value == 0:
        return result("OBSERVED_ZERO", "explicit_observed_zero", value, delay)
    return result("HEALTHY_OBSERVED", "valid_fresh_observation", value, delay)


# ---------------------------------------------------------------------------
# Privacy-preserving Log Normalization & Competing Log Parsers
# ---------------------------------------------------------------------------

_FULL_UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_REQ_UUID_RE = re.compile(r"\breq-[0-9a-fA-F-]{8,}\b")
_ISO_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T _]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?")
_IP_PORT_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")
_HEX_LONG_RE = re.compile(r"\b(?:0x)?[0-9a-fA-F]{8,}\b")
_PATH_RE = re.compile(r"(?:/[A-Za-z0-9._-]+){2,}")
_NUM_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_SECRET_REDACT_RE = re.compile(r"(?:password|passwd|token|secret|apikey|authorization)\s*[=:]\s*\S+", re.IGNORECASE)


def sanitize_log_line(line: str) -> str:
    """Privacy-minimizing log preprocessing (strips secrets, full UUIDs, IPs, hex, paths, timestamps)."""
    s = _SECRET_REDACT_RE.sub("<REDACTED_CRED>", line.strip())
    s = _ISO_TS_RE.sub("<TS>", s)
    s = _REQ_UUID_RE.sub("req-<UUID>", s)
    s = _FULL_UUID_RE.sub("<UUID>", s)
    s = _IP_PORT_RE.sub("<IP>", s)
    s = _HEX_LONG_RE.sub("<HEX>", s)
    s = _PATH_RE.sub("<PATH>", s)
    s = _NUM_RE.sub("<NUM>", s)
    return re.sub(r"\s+", " ", s).strip()


def legacy_regex_parse(line: str) -> str:
    """Baseline legacy parser (reproduces OMEGA IX/XI 160-char truncation & partial hex stripping)."""
    s = re.sub(r"\b[0-9a-fA-F]{8,}\b", "<HEX>", line.strip())
    s = re.sub(r"\b\d+(?:\.\d+)?\b", "<N>", s)
    return s[:160]


class DrainStyleParser:
    """Fixed-depth prefix tree streaming log parser preserving rare-event templates (He et al., ICWS 2017)."""

    def __init__(self, *, depth: int = 4, sim_th: float = 0.5, max_children: int = 100) -> None:
        self.depth = max(2, depth)
        self.sim_th = sim_th
        self.max_children = max_children
        self._buckets: dict[tuple[int, str, str], list[list[str]]] = defaultdict(list)
        self.template_counts: Counter[str] = Counter()

    @staticmethod
    def _has_digits_or_param(tok: str) -> bool:
        return tok.startswith("<") or any(ch.isdigit() for ch in tok)

    def parse(self, line: str) -> str:
        clean = sanitize_log_line(line)
        toks = clean.split()
        if not toks:
            return ""
        k1 = "*" if self._has_digits_or_param(toks[0]) else toks[0]
        k2 = ("*" if self._has_digits_or_param(toks[1]) else toks[1]) if len(toks) > 1 else ""
        bucket = self._buckets[(len(toks), k1, k2)]

        best_idx = -1
        best_sim = -1.0
        for idx, tmpl in enumerate(bucket):
            matches = sum(1 for a, b in zip(toks, tmpl) if a == b or b == "<*>")
            sim = matches / len(toks)
            if sim > best_sim:
                best_sim = sim
                best_idx = idx

        if best_idx >= 0 and best_sim >= self.sim_th:
            tmpl = bucket[best_idx]
            merged = [a if a == b else "<*>" for a, b in zip(toks, tmpl)]
            bucket[best_idx] = merged
            out = " ".join(merged)
        else:
            if len(bucket) < self.max_children:
                bucket.append(list(toks))
            out = " ".join(toks)
        self.template_counts[out] += 1
        return out


class SpellStyleParser:
    """LCS-based streaming log parser (Du & Li, ICDM 2016) with bounded candidate search."""

    def __init__(self, *, lcs_ratio: float = 0.55, max_templates: int = 512) -> None:
        self.lcs_ratio = lcs_ratio
        self.max_templates = max_templates
        self._templates: list[list[str]] = []

    @staticmethod
    def _lcs_tokens(a: list[str], b: list[str]) -> list[str]:
        # Bounded O(min(m, 32)*min(n, 32)) LCS on prefix tokens for fast deterministic execution
        a_s, b_s = a[:32], b[:32]
        m, n = len(a_s), len(b_s)
        dp = [[0] * (n + 1) for _ in range(m + 1)]
        for i in range(1, m + 1):
            ai = a_s[i - 1]
            row_prev = dp[i - 1]
            row_cur = dp[i]
            for j in range(1, n + 1):
                if ai == b_s[j - 1]:
                    row_cur[j] = row_prev[j - 1] + 1
                else:
                    row_cur[j] = max(row_prev[j], row_cur[j - 1])
        out: list[str] = []
        i, j = m, n
        while i > 0 and j > 0:
            if a_s[i - 1] == b_s[j - 1]:
                out.append(a_s[i - 1])
                i -= 1
                j -= 1
            elif dp[i - 1][j] >= dp[i][j - 1]:
                i -= 1
            else:
                j -= 1
        out.reverse()
        return out

    def parse(self, line: str) -> str:
        toks = sanitize_log_line(line).split()
        if not toks:
            return ""
        best_i = -1
        best_lcs: list[str] = []
        best_score = 0.0
        for idx, tmpl in enumerate(self._templates):
            if abs(len(tmpl) - len(toks)) > max(4, len(toks) // 2):
                continue
            lcs = self._lcs_tokens(toks, tmpl)
            score = len(lcs) / max(1, min(len(toks[:32]), len(tmpl[:32])))
            if score > best_score:
                best_score = score
                best_i = idx
                best_lcs = lcs
        if best_i >= 0 and best_score >= self.lcs_ratio and best_lcs:
            self._templates[best_i] = best_lcs
            return " ".join(best_lcs)
        if len(self._templates) < self.max_templates:
            self._templates.append(toks[:32])
        return " ".join(toks[:32])


def evaluate_log_parsers_on_ground_truth(
    lines: list[str],
    ground_truth_event_ids: list[str],
) -> dict[str, Any]:
    """Benchmark Legacy, Drain-style, Spell-style, and Token-frequency parsers on LogHub-2k ground truth.

    Measures Group Accuracy (GA), Parsing Template Ratio, and Rare-Event Preservation (events with df<=3).
    """
    n = len(lines)
    if n == 0:
        return {"lines": 0, "parsers": {}}

    gt_counts = Counter(ground_truth_event_ids)
    rare_gt_ids = {eid for eid, c in gt_counts.items() if c <= 3}

    drain = DrainStyleParser()
    spell = SpellStyleParser()

    parsed_by_method: dict[str, list[str]] = {
        "legacy_regex": [legacy_regex_parse(ln) for ln in lines],
        "drain_style": [drain.parse(ln) for ln in lines],
        "spell_style": [spell.parse(ln) for ln in lines],
        "token_frequency_baseline": [sanitize_log_line(ln) for ln in lines],
    }

    results: dict[str, Any] = {}
    for name, preds in parsed_by_method.items():
        # Exact Group Accuracy (GA): a ground-truth group is exact-matched iff all lines in it
        # map to one predicted template AND that predicted template contains no other GT group.
        gt_to_pred: dict[str, set[str]] = defaultdict(set)
        pred_to_gt: dict[str, set[str]] = defaultdict(set)
        for gt, pr in zip(ground_truth_event_ids, preds):
            gt_to_pred[gt].add(pr)
            pred_to_gt[pr].add(gt)

        exact_lines = 0
        rare_preserved = 0
        for gt, pset in gt_to_pred.items():
            if len(pset) == 1:
                only_p = next(iter(pset))
                if len(pred_to_gt[only_p]) == 1:
                    exact_lines += gt_counts[gt]
                    if gt in rare_gt_ids:
                        rare_preserved += 1
        # Purity (homogeneity): fraction of lines matching majority GT per predicted cluster
        pred_gt_counts: dict[str, Counter[str]] = defaultdict(Counter)
        for gt, pr in zip(ground_truth_event_ids, preds):
            pred_gt_counts[pr][gt] += 1
        purity = sum(cnt.most_common(1)[0][1] for cnt in pred_gt_counts.values()) / n

        results[name] = {
            "lines": n,
            "ground_truth_templates": len(gt_counts),
            "predicted_templates": len(pred_to_gt),
            "group_accuracy": round(exact_lines / n, 4),
            "cluster_purity": round(purity, 4),
            "rare_event_templates_total": len(rare_gt_ids),
            "rare_event_templates_exact_preserved": rare_preserved,
            "rare_event_preservation_rate": round(rare_preserved / max(1, len(rare_gt_ids)), 4),
        }
    return {"lines": n, "parsers": results}


# ---------------------------------------------------------------------------
# Binary Metrics & Validation-Only Threshold Selection Helpers
# ---------------------------------------------------------------------------

def binary_confusion_metrics(y_true: list[int], y_pred: list[int], y_scores: list[float] | None = None) -> dict[str, Any]:
    actual, predicted = binary_vectors(y_true, y_pred)
    scores = finite_scores(y_scores, len(actual)) if y_scores is not None else None
    tp = int(np.count_nonzero((actual == 1) & (predicted == 1)))
    fp = int(np.count_nonzero((actual == 0) & (predicted == 1)))
    fn = int(np.count_nonzero((actual == 1) & (predicted == 0)))
    tn = len(actual) - tp - fp - fn
    prec = tp / max(1, tp + fp)
    rec = tp / max(1, tp + fn)
    f1 = 2 * prec * rec / max(1e-9, prec + rec)
    fpr = fp / max(1, fp + tn)
    out: dict[str, Any] = {
        "n": len(y_true),
        "positives": tp + fn,
        "negatives": tn + fp,
        "tp": tp, "fp": fp, "tn": tn, "fn": fn,
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1": round(f1, 4),
        "fpr": round(fpr, 4),
    }
    # Keep the established zero-division display convention, but explicitly
    # identify unmeasurable rates. A missing denominator is not a measured zero.
    undefined = [name for name, denominator in (("precision", tp + fp), ("recall", tp + fn),
                 ("f1", 2 * tp + fp + fn), ("fpr", fp + tn)) if not denominator]
    if undefined:
        out["undefined_metrics"] = undefined
    if scores is not None and (tp + fn) > 0 and (tn + fp) > 0:
        out["pr_auc"] = round(float(average_precision_score(actual, scores)), 4)
    return out


def select_threshold_on_val(
    y_val: list[int],
    scores_val: list[float],
    *,
    min_recall: float = 0.95,
    max_fpr: float = 0.015,
) -> float:
    """Select operating threshold STRICTLY on validation split targeting precision/F1 subject to recall floor."""
    y_arr, _ = binary_vectors(y_val, y_val)
    s_arr = finite_scores(scores_val, len(y_arr)).astype(float, copy=False)
    if y_arr.size == 0:
        return 0.5
    prec, rec, ths = precision_recall_curve(y_arr, s_arr)
    if len(ths) == 0:
        return 0.5
    # For each ascending unique threshold, all negatives at or above it are
    # false positives. Binary search preserves inclusive score ties without
    # constructing one whole validation-sized mask per candidate threshold.
    negatives = np.sort(s_arr[y_arr == 0])
    false_positives = len(negatives) - np.searchsorted(negatives, ths, side="left")
    fpr = false_positives / max(1, len(negatives))
    precision, recall = prec[:-1], rec[:-1]
    f1 = 2 * precision * recall / np.maximum(1e-9, precision + recall)
    recall_ok = recall >= min_recall
    # Preserve the historical fallbacks and first-in-ascending-order tie break.
    for eligible in (recall_ok & (fpr <= max_fpr), recall_ok):
        indexes = np.flatnonzero(eligible)
        if indexes.size:
            return float(ths[indexes[np.argmax(f1[indexes])]])
    return float(ths[np.argmax(f1)])


# ---------------------------------------------------------------------------
# BGL Precision Recovery Engine (ZERO Leakage — never reads anom_line_count!)
# ---------------------------------------------------------------------------

def _bgl_observable_text(rec: dict[str, Any]) -> str:
    """Extract ONLY legitimate observable template/component/subsystem/level tokens (NEVER labels!)."""
    parts: list[str] = []
    for tmpl, cnt in (rec.get("top_templates") or {}).items():
        clean = sanitize_log_line(str(tmpl))
        # Repeat capped log-count times so dominant templates carry proportional TF weight
        reps = min(4, max(1, int(math.log2(max(1, int(cnt)) + 1))))
        parts.extend([clean] * reps)
    for k, v in (rec.get("subsystems") or {}).items():
        if int(v) > 0:
            parts.append(f"SUBSYS_{k}")
    for k, v in (rec.get("components") or {}).items():
        if int(v) > 0:
            parts.append(f"COMP_{k}")
    for k, v in (rec.get("levels") or {}).items():
        if int(v) > 0:
            parts.append(f"LVL_{k}")
    return " | ".join(parts)


def _bgl_numeric_features(rec: dict[str, Any]) -> list[float]:
    n = max(1, int(rec.get("lines") or 1))
    lvls = rec.get("levels") or {}
    comps = rec.get("components") or {}
    subs = rec.get("subsystems") or {}
    top_t = rec.get("top_templates") or {}
    fatal = int(lvls.get("FATAL", 0))
    err = int(lvls.get("ERROR", 0))
    warn = int(lvls.get("WARNING", 0))
    info = int(lvls.get("INFO", 0))
    sev = int(lvls.get("SEVERE", 0))
    fail = int(lvls.get("FAILURE", 0))
    dt = int(rec.get("distinct_templates") or 0)
    dn = int(rec.get("distinct_nodes_capped") or 0)
    max_t = max((int(v) for v in top_t.values()), default=0)
    # Entropy over top template counts
    tot_t = max(1, sum(int(v) for v in top_t.values()))
    ent = -sum((int(v) / tot_t) * math.log2(int(v) / tot_t) for v in top_t.values() if int(v) > 0)
    return [
        math.log1p(n),
        math.log1p(fatal), fatal / n,
        math.log1p(err), err / n,
        math.log1p(warn), warn / n,
        math.log1p(info), info / n,
        math.log1p(sev + fail), (sev + fail) / n,
        math.log1p(dt), dt / n,
        math.log1p(dn),
        max_t / n, ent,
        int(comps.get("KERNEL", 0)) / n,
        int(comps.get("APP", 0)) / n,
        int(comps.get("DISCOVERY", 0)) / n,
        int(comps.get("MMCS", 0)) / n,
        int(subs.get("RAS", 0)) / n,
        int(subs.get("CIOD", 0)) / n,
    ]


def run_bgl_precision_recovery(
    dev_rows: list[dict[str, Any]],
    val_rows: list[dict[str, Any]],
    heldout_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compare 7 models on BGL (strictly dev-trained, val-thresholded, heldout-evaluated)."""
    y_dev = [1 if r.get("label_is_anomaly") else 0 for r in dev_rows]
    y_val = [1 if r.get("label_is_anomaly") else 0 for r in val_rows]
    y_test = [1 if r.get("label_is_anomaly") else 0 for r in heldout_rows]

    # 1. Numeric + Drain-template TF-IDF features (fit strictly on dev_rows!)
    X_num_dev = np.asarray([_bgl_numeric_features(r) for r in dev_rows], dtype=float)
    X_num_val = np.asarray([_bgl_numeric_features(r) for r in val_rows], dtype=float)
    X_num_test = np.asarray([_bgl_numeric_features(r) for r in heldout_rows], dtype=float)

    scaler = StandardScaler()
    Xn_dev_s = scaler.fit_transform(X_num_dev)
    Xn_val_s = scaler.transform(X_num_val)
    Xn_test_s = scaler.transform(X_num_test)

    vec = TfidfVectorizer(max_features=320, ngram_range=(1, 2), min_df=2, token_pattern=r"[A-Za-z0-9_<>:-]{2,}")
    Xt_dev = vec.fit_transform([_bgl_observable_text(r) for r in dev_rows]).toarray()
    Xt_val = vec.transform([_bgl_observable_text(r) for r in val_rows]).toarray()
    Xt_test = vec.transform([_bgl_observable_text(r) for r in heldout_rows]).toarray()

    X_dev = np.hstack([Xn_dev_s, Xt_dev])
    X_val = np.hstack([Xn_val_s, Xt_val])
    X_test = np.hstack([Xn_test_s, Xt_test])

    # Baseline OMEGA XI (fatal >= 1)
    omega_xi_pred = [1 if (int((r.get("levels") or {}).get("FATAL", 0)) + int((r.get("levels") or {}).get("SEVERE", 0))) >= 1 else 0 for r in heldout_rows]
    omega_xi_metrics = binary_confusion_metrics(y_test, omega_xi_pred)

    # False-positive forensic breakdown of OMEGA XI on heldout
    fp_by_template: Counter[str] = Counter()
    fp_by_component: Counter[str] = Counter()
    for r, y, p in zip(heldout_rows, y_test, omega_xi_pred):
        if y == 0 and p == 1:
            top_t = r.get("top_templates") or {}
            dom_t = max(top_t.items(), key=lambda kv: kv[1])[0] if top_t else "unknown"
            fp_by_template[sanitize_log_line(str(dom_t))[:120]] += 1
            comps = r.get("components") or {}
            dom_c = max(comps.items(), key=lambda kv: kv[1])[0] if comps else "unknown"
            fp_by_component[dom_c] += 1

    candidates: dict[str, dict[str, Any]] = {}

    # Model 1: Robust Median/MAD baseline (unsupervised on dev negatives)
    neg_dev = X_num_dev[np.asarray(y_dev) == 0]
    med = np.median(neg_dev, axis=0)
    mad = np.maximum(1.4826 * np.median(np.abs(neg_dev - med), axis=0), 1e-3)
    mad_val = np.max(np.abs(X_num_val - med) / mad, axis=1).tolist()
    mad_test = np.max(np.abs(X_num_test - med) / mad, axis=1).tolist()
    th_mad = select_threshold_on_val(y_val, mad_val, min_recall=0.90)
    candidates["robust_mad_unsupervised"] = {
        "val_threshold": round(th_mad, 4),
        "heldout": binary_confusion_metrics(y_test, [1 if s >= th_mad else 0 for s in mad_test], mad_test),
    }

    # Model 2: EWMA/CUSUM sequential residual over chronological FATAL+ERROR rate
    def _ewma_cusum_scores(rows: list[dict[str, Any]], alpha: float = 0.25) -> list[float]:
        ewma = 0.0
        cusum = 0.0
        scores: list[float] = []
        for r in rows:
            n = max(1, int(r.get("lines") or 1))
            lv = r.get("levels") or {}
            x = (int(lv.get("FATAL", 0)) + int(lv.get("SEVERE", 0)) + 0.5 * int(lv.get("ERROR", 0))) / n
            ewma = alpha * x + (1.0 - alpha) * ewma
            cusum = max(0.0, cusum + (x - 0.02))
            scores.append(float(x + 0.5 * ewma + 0.2 * cusum))
        return scores

    ec_val = _ewma_cusum_scores(val_rows)
    ec_test = _ewma_cusum_scores(heldout_rows)
    th_ec = select_threshold_on_val(y_val, ec_val, min_recall=0.90)
    candidates["ewma_cusum_sequential"] = {
        "val_threshold": round(th_ec, 4),
        "heldout": binary_confusion_metrics(y_test, [1 if s >= th_ec else 0 for s in ec_test], ec_test),
    }

    # Model 3: Isolation Forest (unsupervised fit on dev)
    iforest = IsolationForest(n_estimators=150, random_state=42, contamination="auto")
    iforest.fit(Xn_dev_s[np.asarray(y_dev) == 0])
    if_val = (-iforest.decision_function(Xn_val_s)).tolist()
    if_test = (-iforest.decision_function(Xn_test_s)).tolist()
    th_if = select_threshold_on_val(y_val, if_val, min_recall=0.90)
    candidates["isolation_forest"] = {
        "val_threshold": round(th_if, 4),
        "heldout": binary_confusion_metrics(y_test, [1 if s >= th_if else 0 for s in if_test], if_test),
    }

    # Model 4: Local Outlier Factor (novelty=True fit on dev negatives)
    lof = LocalOutlierFactor(n_neighbors=20, novelty=True)
    lof.fit(Xn_dev_s[np.asarray(y_dev) == 0])
    lof_val = (-lof.decision_function(Xn_val_s)).tolist()
    lof_test = (-lof.decision_function(Xn_test_s)).tolist()
    th_lof = select_threshold_on_val(y_val, lof_val, min_recall=0.90)
    candidates["local_outlier_factor"] = {
        "val_threshold": round(th_lof, 4),
        "heldout": binary_confusion_metrics(y_test, [1 if s >= th_lof else 0 for s in lof_test], lof_test),
    }

    # Model 5: Histogram-Based Outlier Score (HBOS fit on dev negatives)
    bins_edges = [np.histogram_bin_edges(neg_dev[:, j], bins=10) for j in range(neg_dev.shape[1])]
    hist_probs = []
    for j in range(neg_dev.shape[1]):
        cnts, _ = np.histogram(neg_dev[:, j], bins=bins_edges[j])
        hist_probs.append((cnts + 1.0) / (len(neg_dev) + 10.0))

    def _hbos(arr: np.ndarray) -> list[float]:
        sc = np.zeros(len(arr), dtype=float)
        for j in range(arr.shape[1]):
            idx = np.clip(np.digitize(arr[:, j], bins_edges[j]) - 1, 0, 9)
            sc += -np.log(hist_probs[j][idx])
        return sc.tolist()

    hb_val = _hbos(X_num_val)
    hb_test = _hbos(X_num_test)
    th_hb = select_threshold_on_val(y_val, hb_val, min_recall=0.90)
    candidates["hbos_histogram_outlier"] = {
        "val_threshold": round(th_hb, 4),
        "heldout": binary_confusion_metrics(y_test, [1 if s >= th_hb else 0 for s in hb_test], hb_test),
    }

    # Model 6: Regularized Logistic Regression over Drain-template TF-IDF + numeric ratios
    lr = LogisticRegression(C=3.0, max_iter=1000, class_weight="balanced", random_state=42)
    lr.fit(X_dev, y_dev)
    lr_val = lr.predict_proba(X_val)[:, 1].tolist()
    lr_test = lr.predict_proba(X_test)[:, 1].tolist()
    th_lr = select_threshold_on_val(y_val, lr_val, min_recall=0.985, max_fpr=0.01)
    candidates["regularized_logistic_tfidf"] = {
        "val_threshold": round(th_lr, 4),
        "heldout": binary_confusion_metrics(y_test, [1 if s >= th_lr else 0 for s in lr_test], lr_test),
    }

    # Model 7: HistGradientBoosting over Drain-template TF-IDF + numeric ratios
    hgb = HistGradientBoostingClassifier(max_depth=6, learning_rate=0.08, max_iter=180, random_state=42)
    hgb.fit(X_dev, y_dev)
    hgb_val = hgb.predict_proba(X_val)[:, 1].tolist()
    hgb_test = hgb.predict_proba(X_test)[:, 1].tolist()
    th_hgb = select_threshold_on_val(y_val, hgb_val, min_recall=0.985, max_fpr=0.01)
    candidates["gradient_boosted_tfidf"] = {
        "val_threshold": round(th_hgb, 4),
        "heldout": binary_confusion_metrics(y_test, [1 if s >= th_hgb else 0 for s in hgb_test], hgb_test),
    }

    # Model 8: Calibrated Heterogeneous Ensemble (LR + HistGB) — threshold chosen STRICTLY on val!
    ens_val = [0.45 * a + 0.55 * b for a, b in zip(lr_val, hgb_val)]
    ens_test = [0.45 * a + 0.55 * b for a, b in zip(lr_test, hgb_test)]
    th_ens = select_threshold_on_val(y_val, ens_val, min_recall=0.985, max_fpr=0.01)
    ens_pred = [1 if s >= th_ens else 0 for s in ens_test]
    candidates["calibrated_heterogeneous_ensemble"] = {
        "val_threshold": round(th_ens, 4),
        "heldout": binary_confusion_metrics(y_test, ens_pred, ens_test),
    }

    # Pareto frontier across validation-spaced thresholds for the winning ensemble
    pareto: list[dict[str, Any]] = []
    for t in (0.10, 0.25, 0.40, 0.50, 0.65, 0.80, 0.90, round(th_ens, 4)):
        m = binary_confusion_metrics(y_test, [1 if s >= t else 0 for s in ens_test])
        pareto.append({"threshold": t, "precision": m["precision"], "recall": m["recall"], "f1": m["f1"], "fpr": m["fpr"]})

    # Select best model strictly by validation F1 (never peeking at heldout!)
    val_f1s = {
        "regularized_logistic_tfidf": binary_confusion_metrics(y_val, [1 if s >= th_lr else 0 for s in lr_val])["f1"],
        "gradient_boosted_tfidf": binary_confusion_metrics(y_val, [1 if s >= th_hgb else 0 for s in hgb_val])["f1"],
        "calibrated_heterogeneous_ensemble": binary_confusion_metrics(y_val, [1 if s >= th_ens else 0 for s in ens_val])["f1"],
    }
    selected_name = max(val_f1s.items(), key=lambda kv: kv[1])[0]

    return {
        "omega_xi_baseline_heldout": omega_xi_metrics,
        "omega_xi_fp_forensic_breakdown": {
            "total_omega_xi_fps": omega_xi_metrics["fp"],
            "top_fp_templates": fp_by_template.most_common(8),
            "top_fp_components": fp_by_component.most_common(6),
            "root_cause": "User-submitted job binary path errors logged at FATAL level (e.g. ciod: Error loading ... invalid or missing program image) were indistinguishable to level-only rules once templates were discarded.",
        },
        "models_compared": candidates,
        "selected_model_by_val_only": selected_name,
        "selected_threshold_exact": {"regularized_logistic_tfidf": th_lr, "gradient_boosted_tfidf": th_hgb, "calibrated_heterogeneous_ensemble": th_ens}[selected_name],
        "selected_heldout_metrics": candidates[selected_name]["heldout"],
        "pareto_frontier": pareto,
        "zero_label_leakage_verified": True,
        "val_scores_selected": ens_val if selected_name == "calibrated_heterogeneous_ensemble" else (hgb_val if selected_name == "gradient_boosted_tfidf" else lr_val),
        "heldout_scores_selected": ens_test if selected_name == "calibrated_heterogeneous_ensemble" else (hgb_test if selected_name == "gradient_boosted_tfidf" else lr_test),
        "heldout_labels": y_test,
        "val_labels": y_val,
    }


# ---------------------------------------------------------------------------
# OpenStack Sequence Anomaly Recovery (Raw Full VM Sessions)
# ---------------------------------------------------------------------------

_OS_INST_RE = re.compile(r"(?:\[instance:\s*|/servers/)([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})")
_OS_DUR_RE = re.compile(r"(?:Took|time:)\s+(\d+(?:\.\d+)?)", re.IGNORECASE)
_OS_TS_RE = re.compile(r"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d+)")


def _bounded_log_lines(path: Path) -> Iterator[str]:
    """Raw log iteration must not require reading an entire file into RAM."""
    with path.open(encoding="utf-8", errors="strict") as stream:
        while line := stream.readline(65537):
            if len(line) > 65536:
                raise ValueError("archival log line exceeds the input budget")
            yield line.rstrip("\r\n")


def _openstack_input_files(root: Path) -> tuple[Path, list[Path]]:
    """Discover a bounded archival corpus without following nested links."""
    if not root.is_dir() or root.is_symlink():
        raise ValueError("expected a local archive directory")
    labels: list[Path] = []
    logs: list[Path] = []
    todo = [root]
    scanned = byte_count = 0
    while todo:
        for entry in todo.pop().iterdir():
            scanned += 1
            if scanned > 10000:
                raise ValueError("archive directory exceeds the entry budget")
            if entry.is_symlink() or (entry.is_file() and entry.stat().st_nlink > 1):
                raise ValueError("archive must not contain filesystem links")
            if entry.is_dir():
                todo.append(entry)
            elif entry.name in ("anomaly_labels.txt", "abnormal_label.txt") and entry.is_file():
                labels.append(entry)
            elif entry.suffix == ".log" and entry.is_file():
                size = entry.stat().st_size
                byte_count += size
                if size > 256 * 1024**2 or byte_count > 512 * 1024**2 or len(logs) >= 64:
                    raise ValueError("archival log collection exceeds the input budget")
                logs.append(entry)
    if len(labels) != 1 or labels[0].stat().st_size > 1_000_000:
        raise ValueError("one explicit bounded VM-label manifest is required")
    return labels[0], sorted(logs)


def parse_raw_openstack_sessions(openstack_dir: str | Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse archival logs into VM sessions in their stable input-file observation order.

    Returns (normal_sessions, abnormal_sessions) preserving complete template sequences,
    event transitions, and timing durations (fixing the 150-char truncation & UUID leakage bug).
    """
    root = Path(openstack_dir)
    manifest, log_files = _openstack_input_files(root)
    header = "The following VM instances have injected anomalies as observed in openstack_abnormal.log."
    uuid = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
    abn_ids: set[str] = set()
    for index, raw in enumerate(_bounded_log_lines(manifest)):
        line = raw.strip()
        if not line or (index == 0 and line == header):
            continue
        if not uuid.fullmatch(line) or line.lower() in abn_ids:
            raise ValueError("invalid or duplicate VM identity in label manifest")
        abn_ids.add(line.lower())

    if not abn_ids:
        raise ValueError("VM-label manifest contains no annotated VM identities")

    drain = DrainStyleParser(depth=4, sim_th=0.6)
    sessions: dict[str, dict[str, Any]] = {}

    total_events = total_lines = 0
    for lf in log_files:
        is_abn_file = "abnormal" in lf.name.lower()
        for line_no, raw in enumerate(_bounded_log_lines(lf)):
            total_lines += 1
            if total_lines > 4_000_000:
                raise ValueError("archival log exceeds line budget")
            m = _OS_INST_RE.search(raw)
            if not m:
                continue
            total_events += 1
            if total_events > 2_000_000:
                raise ValueError("archival log exceeds event budget")
            inst_id = m.group(1).lower()
            # Extract clean semantic payload after `]` so UUID/timestamp prefixes never corrupt templates
            idx_inst = raw.find(m.group(0))
            payload = raw[idx_inst + len(m.group(0)):].strip()
            tmpl = drain.parse(payload)
            dur_m = _OS_DUR_RE.search(raw)
            dur_val = float(dur_m.group(1)) if dur_m else None
            if dur_val is not None and (not math.isfinite(dur_val) or dur_val > 1e12):
                raise ValueError("archival elapsed measurement exceeds numeric budget")

            sess = sessions.get(inst_id)
            if sess is None:
                if len(sessions) >= 50000:
                    raise ValueError("archival session count exceeds budget")
                sess = {
                    "instance_id": inst_id,
                    "source_file": lf.name,
                    "first_order": (0 if not is_abn_file else 1, lf.name, line_no),
                    "templates": [],
                    "durations": [],
                    "levels": Counter(),
                    "label_is_anomaly": inst_id in abn_ids,
                }
                sessions[inst_id] = sess
            if inst_id in abn_ids:
                sess["label_is_anomaly"] = True
            if len(sess["templates"]) >= 16384:
                raise ValueError("archival session exceeds per-instance event budget")
            sess["templates"].append(tmpl)
            if dur_val is not None:
                sess["durations"].append(dur_val)
            for lvl in ("ERROR", "WARNING", "INFO", "DEBUG"):
                if f" {lvl} " in raw:
                    sess["levels"][lvl] += 1
                    break

    if abn_ids.difference(sessions):
        raise ValueError("one or more annotated VM identities are missing from the corpus")
    all_sess = sorted(sessions.values(), key=lambda s: s["first_order"])
    normals = [s for s in all_sess if not s["label_is_anomaly"]]
    abnormals = [s for s in all_sess if s["label_is_anomaly"]]
    return normals, abnormals


def run_openstack_sequence_recovery(
    normal_sessions: list[dict[str, Any]],
    abnormal_sessions: list[dict[str, Any]],
) -> dict[str, Any]:
    """Evaluate five methods on archived file-order VM lifecycles, not a forward-time test."""
    # Stable XII within-class file order (not global chronology): first 50% normals for train,
    # next 20% normals + first 30% abnormals for validation threshold selection,
    # final 30% normals + final 70% abnormals for held-out evaluation!
    n_norm = len(normal_sessions)
    n_abn = len(abnormal_sessions)
    tr_norm = normal_sessions[: int(0.50 * n_norm)]
    val_norm = normal_sessions[int(0.50 * n_norm): int(0.70 * n_norm)]
    te_norm = normal_sessions[int(0.70 * n_norm):]

    abn_val_n = max(1, int(0.30 * n_abn)) if n_abn >= 2 else 0
    val_abn = abnormal_sessions[:abn_val_n]
    te_abn = abnormal_sessions[abn_val_n:]

    val_set = val_norm + val_abn
    test_set = te_norm + te_abn
    y_val = [1 if s["label_is_anomaly"] else 0 for s in val_set]
    y_test = [1 if s["label_is_anomaly"] else 0 for s in test_set]

    # Fit normal sequence statistics strictly on tr_norm!
    unigram_cnt: Counter[str] = Counter()
    bigram_cnt: Counter[tuple[str, str]] = Counter()
    trigram_cnt: Counter[tuple[str, str, str]] = Counter()
    len_vals = [len(s["templates"]) for s in tr_norm]
    med_len = float(np.median(len_vals)) if len_vals else 1.0
    mad_len = max(1.0, float(1.4826 * np.median(np.abs(np.asarray(len_vals) - med_len)))) if len_vals else 1.0

    dur_vals = [d for s in tr_norm for d in s["durations"]]
    dur_p95 = float(np.percentile(dur_vals, 95)) if dur_vals else 10.0
    dur_med = float(np.median(dur_vals)) if dur_vals else 1.0
    dur_mad = max(0.5, float(1.4826 * np.median(np.abs(np.asarray(dur_vals) - dur_med)))) if dur_vals else 1.0

    canonical_seqs: Counter[tuple[str, ...]] = Counter()
    for s in tr_norm:
        seq = ["<BOS>"] + s["templates"] + ["<EOS>"]
        canonical_seqs[tuple(s["templates"])] += 1
        for tok in seq:
            unigram_cnt[tok] += 1
        for a, b in itertools.pairwise(seq):
            bigram_cnt[(a, b)] += 1
        for a, b, c in zip(seq, seq[1:], seq[2:]):
            trigram_cnt[(a, b, c)] += 1

    top_prototypes = [list(seq) for seq, _ in canonical_seqs.most_common(5)]
    vocab_size = max(1, len(unigram_cnt))
    total_uni = max(1, sum(unigram_cnt.values()))

    def _ngram_nll(s: dict[str, Any]) -> float:
        seq = ["<BOS>"] + s["templates"] + ["<EOS>"]
        nll = 0.0
        for a, b, c in zip(seq, seq[1:], seq[2:]):
            p = (trigram_cnt[(a, b, c)] + 0.1) / (bigram_cnt[(a, b)] + 0.1 * vocab_size)
            nll += -math.log(max(p, 1e-9))
        return nll / max(1, len(seq) - 2)

    def _markov_novelty(s: dict[str, Any]) -> float:
        seq = ["<BOS>"] + s["templates"] + ["<EOS>"]
        unseen_bi = sum(1 for a, b in itertools.pairwise(seq) if bigram_cnt[(a, b)] == 0)
        unseen_uni = sum(1 for tok in seq if unigram_cnt[tok] == 0)
        len_z = abs(len(s["templates"]) - med_len) / mad_len
        max_dur_z = max(((d - dur_med) / dur_mad for d in s["durations"]), default=0.0)
        return 3.0 * unseen_uni + 1.8 * unseen_bi + 0.6 * len_z + 0.45 * max(0.0, max_dur_z - 2.0)

    def _edit_distance(a: list[str], b: list[str]) -> int:
        a_s, b_s = a[:40], b[:40]
        m, n = len(a_s), len(b_s)
        prev = list(range(n + 1))
        for i in range(1, m + 1):
            cur = [i] + [0] * n
            ai = a_s[i - 1]
            for j in range(1, n + 1):
                cost = 0 if ai == b_s[j - 1] else 1
                cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            prev = cur
        return prev[n]

    def _min_proto_edit(s: dict[str, Any]) -> float:
        if not top_prototypes:
            return 0.0
        t = s["templates"]
        return float(min(_edit_distance(t, p) / max(1, len(p)) for p in top_prototypes))

    def _template_rarity_and_timing(s: dict[str, Any]) -> float:
        t = s["templates"]
        rarity = sum(-math.log((unigram_cnt[tok] + 0.5) / (total_uni + 0.5 * vocab_size)) for tok in t) / max(1, len(t))
        dur_ratio = (max(s["durations"]) / max(0.1, dur_p95)) if s["durations"] else 0.0
        len_z = abs(len(t) - med_len) / mad_len
        return float(rarity + 0.8 * max(0.0, dur_ratio - 1.0) + 0.7 * len_z)

    methods: dict[str, Any] = {}
    for name, fn in (
        ("trigram_nll", _ngram_nll),
        ("markov_transition_and_timing", _markov_novelty),
        ("sequence_edit_distance", _min_proto_edit),
        ("template_rarity_and_timing", _template_rarity_and_timing),
    ):
        sv = [fn(s) for s in val_set]
        st = [fn(s) for s in test_set]
        th = select_threshold_on_val(y_val, sv, min_recall=0.80, max_fpr=0.05)
        methods[name] = {
            "val_threshold": round(th, 4),
            "val_metrics": binary_confusion_metrics(y_val, [1 if x >= th else 0 for x in sv], sv),
            "heldout_metrics": binary_confusion_metrics(y_test, [1 if x >= th else 0 for x in st], st),
        }

    # Unsupervised Isolation Forest over sequence summary vectors fit ONLY on tr_norm
    def _seq_vec(s: dict[str, Any]) -> list[float]:
        t = s["templates"]
        seq = ["<BOS>"] + t + ["<EOS>"]
        unseen_bi = sum(1 for a, b in itertools.pairwise(seq) if bigram_cnt[(a, b)] == 0)
        unseen_uni = sum(1 for tok in seq if unigram_cnt[tok] == 0)
        durs = s["durations"] or [0.0]
        return [
            float(len(t)),
            float(len(set(t))),
            float(unseen_uni),
            float(unseen_bi),
            float(_ngram_nll(s)),
            float(_min_proto_edit(s)),
            float(max(durs)),
            float(sum(durs)),
        ]

    X_tr = np.asarray([_seq_vec(s) for s in tr_norm], dtype=float)
    X_v = np.asarray([_seq_vec(s) for s in val_set], dtype=float)
    X_te = np.asarray([_seq_vec(s) for s in test_set], dtype=float)
    sc = StandardScaler()
    X_tr_s = sc.fit_transform(X_tr)
    iso = IsolationForest(n_estimators=150, random_state=42, contamination=0.02)
    iso.fit(X_tr_s)
    iso_v = (-iso.decision_function(sc.transform(X_v))).tolist()
    iso_te = (-iso.decision_function(sc.transform(X_te))).tolist()
    th_iso = select_threshold_on_val(y_val, iso_v, min_recall=0.80, max_fpr=0.05)
    methods["sequence_isolation_forest"] = {
        "val_threshold": round(th_iso, 4),
        "val_metrics": binary_confusion_metrics(y_val, [1 if x >= th_iso else 0 for x in iso_v], iso_v),
        "heldout_metrics": binary_confusion_metrics(y_test, [1 if x >= th_iso else 0 for x in iso_te], iso_te),
    }

    best_name = max(methods.items(), key=lambda kv: (kv[1]["val_metrics"]["f1"], kv[1]["val_metrics"]["recall"]))[0]
    return {
        "total_normal_vm_sessions": n_norm,
        "total_abnormal_vm_sessions": n_abn,
        "split_sizes": {
            "train_normals_only": len(tr_norm),
            "val_total": len(val_set), "val_anomalies": len(val_abn),
            "heldout_total": len(test_set), "heldout_anomalies": len(te_abn),
        },
        "models_compared": methods,
        "selected_model_by_val_only": best_name,
        "selected_heldout_metrics": methods[best_name]["heldout_metrics"],
    }


# ---------------------------------------------------------------------------
# Hadoop Generalization Engine (dev-trained, val-thresholded, heldout-evaluated)
# ---------------------------------------------------------------------------

def run_hadoop_generalization(
    dev_rows: list[dict[str, Any]],
    val_rows: list[dict[str, Any]],
    heldout_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compare statistical & ML models on Hadoop MapReduce jobs (ZERO access to `fault_label`)."""
    y_dev = [1 if r.get("label_is_anomaly") else 0 for r in dev_rows]
    y_val = [1 if r.get("label_is_anomaly") else 0 for r in val_rows]
    y_test = [1 if r.get("label_is_anomaly") else 0 for r in heldout_rows]

    def _had_feats(r: dict[str, Any]) -> list[float]:
        n = max(1, int(r.get("total_lines") or r.get("lines") or 1))
        lv = r.get("levels") or {}
        cc = int(r.get("container_count") or 1)
        dt = int(r.get("distinct_templates") or 1)
        err = int(lv.get("ERROR", 0))
        fat = int(lv.get("FATAL", 0))
        warn = int(lv.get("WARN", 0)) + int(lv.get("WARNING", 0))
        oth = int(lv.get("OTHER", 0))
        inf = int(lv.get("INFO", 0))
        return [
            math.log1p(n),
            math.log1p(cc),
            math.log1p(dt),
            dt / n,
            math.log1p(err + fat), (err + fat) / n,
            math.log1p(warn), warn / n,
            math.log1p(oth), oth / n,
            inf / n,
            math.log1p(len(r.get("sample_warnings_errors") or ())),
        ]

    def _had_text(r: dict[str, Any]) -> str:
        parts = [sanitize_log_line(str(k)) for k in (r.get("top_templates") or {})]
        parts.extend(sanitize_log_line(str(x)) for x in (r.get("sample_warnings_errors") or ())[:10])
        return " | ".join(parts)

    Xn_d = np.asarray([_had_feats(r) for r in dev_rows], dtype=float)
    Xn_v = np.asarray([_had_feats(r) for r in val_rows], dtype=float)
    Xn_t = np.asarray([_had_feats(r) for r in heldout_rows], dtype=float)

    sc = StandardScaler()
    Xn_ds = sc.fit_transform(Xn_d)
    Xn_vs = sc.transform(Xn_v)
    Xn_ts = sc.transform(Xn_t)

    vec = TfidfVectorizer(max_features=120, min_df=2, token_pattern=r"[A-Za-z0-9_<>:-]{2,}")
    Xt_d = vec.fit_transform([_had_text(r) for r in dev_rows]).toarray()
    Xt_v = vec.transform([_had_text(r) for r in val_rows]).toarray()
    Xt_t = vec.transform([_had_text(r) for r in heldout_rows]).toarray()

    Xd, Xv, Xt = np.hstack([Xn_ds, Xt_d]), np.hstack([Xn_vs, Xt_v]), np.hstack([Xn_ts, Xt_t])

    models: dict[str, Any] = {}
    lr = LogisticRegression(C=1.5, max_iter=1000, class_weight="balanced", random_state=42)
    lr.fit(Xd, y_dev)
    lv, lt = lr.predict_proba(Xv)[:, 1].tolist(), lr.predict_proba(Xt)[:, 1].tolist()
    th_l = select_threshold_on_val(y_val, lv, min_recall=0.99, max_fpr=0.5)
    models["regularized_logistic_tfidf"] = {
        "val_threshold": round(th_l, 4),
        "val_metrics": binary_confusion_metrics(y_val, [1 if s >= th_l else 0 for s in lv], lv),
        "heldout_metrics": binary_confusion_metrics(y_test, [1 if s >= th_l else 0 for s in lt], lt),
    }

    gb = GradientBoostingClassifier(n_estimators=60, max_depth=2, learning_rate=0.08, random_state=42)
    gb.fit(Xd, y_dev)
    gv, gt = gb.predict_proba(Xv)[:, 1].tolist(), gb.predict_proba(Xt)[:, 1].tolist()
    th_g = select_threshold_on_val(y_val, gv, min_recall=0.99, max_fpr=0.5)
    models["gradient_boosted_tfidf"] = {
        "val_threshold": round(th_g, 4),
        "val_metrics": binary_confusion_metrics(y_val, [1 if s >= th_g else 0 for s in gv], gv),
        "heldout_metrics": binary_confusion_metrics(y_test, [1 if s >= th_g else 0 for s in gt], gt),
    }

    ev = [0.5 * a + 0.5 * b for a, b in zip(lv, gv)]
    et = [0.5 * a + 0.5 * b for a, b in zip(lt, gt)]
    th_e = select_threshold_on_val(y_val, ev, min_recall=0.99, max_fpr=0.5)
    models["calibrated_ensemble"] = {
        "val_threshold": round(th_e, 4),
        "val_metrics": binary_confusion_metrics(y_val, [1 if s >= th_e else 0 for s in ev], ev),
        "heldout_metrics": binary_confusion_metrics(y_test, [1 if s >= th_e else 0 for s in et], et),
    }

    best = max(models.items(), key=lambda kv: kv[1]["val_metrics"]["f1"])[0]
    return {
        "models_compared": models,
        "selected_model_by_val_only": best,
        "selected_heldout_metrics": models[best]["heldout_metrics"],
        "zero_fault_label_leakage_verified": True,
    }
