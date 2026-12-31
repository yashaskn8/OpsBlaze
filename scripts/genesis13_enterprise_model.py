"""Label-free service evidence model for offline Genesis XIII comparisons."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass

import numpy as np


@dataclass
class Evidence:
    metric: float = 0
    trace: float | None = None
    log: float | None = None
    mechanism: str = "unknown"


def spans(rows, edges):
    """Join only within one sampled block and transaction. Subtract the union of child time."""
    index = {}
    for transaction, service, span, parent, start, duration, failed in rows:
        if (
            transaction
            and span
            and service
            and 0 <= duration < 86_400_000
            and math.isfinite(start)
        ):
            key = (transaction, span)
            index[key] = (
                (service, parent, start, duration, failed) if key not in index else None
            )
    children = defaultdict(list)
    for (transaction, span), entry in index.items():
        if not entry:
            continue
        service, parent, start, duration, _ = entry
        other = index.get((transaction, parent))
        if other and parent != span:
            caller, _, begin, length, _ = other
            lo, hi = max(start, begin), min(start + duration, begin + length)
            if lo < hi:
                children[transaction, parent].append((lo, hi))
                if caller != service:
                    edges[caller, service] = edges.get((caller, service), 0) + 1
    result = []
    for key, entry in index.items():
        if not entry:
            continue
        service, _, start, duration, failed = entry
        until = start
        for lo, hi in sorted(children.get(key, ())):
            duration -= max(0, hi - max(lo, until))
            until = max(hi, until)
        result.append((service, max(0, duration), failed))
    return result


def infer(evidence, edges):
    """Reverse caller-to-callee edges to explain caller symptoms by dependency failures."""
    if not evidence:
        return {
            "order": [],
            "roots": [],
            "conflict": False,
            "missing_log": True,
            "missing_trace": True,
        }
    names = sorted(evidence)
    pos = {s: i for i, s in enumerate(names)}
    signals = np.array(
        [[evidence[s].metric, evidence[s].trace, evidence[s].log] for s in names], float
    )
    observed = np.isfinite(signals)
    peaks = np.max(np.where(observed, signals, 0.0), axis=0)
    winners = np.argmax(np.where(observed, signals, -1.0), axis=0)
    conflict = len(set(winners[peaks >= 3])) > 1
    # Saturating likelihood proxy. Missing channels carry no negative evidence.
    local = np.sum(np.arcsinh(np.where(observed, signals, 0.0)), axis=1)
    transfer = np.zeros((len(names), len(names)))
    for (caller, callee), count in edges.items():
        if caller in pos and callee in pos and count > 0:
            transfer[pos[caller], pos[callee]] = count
    transfer /= np.maximum(1, transfer.sum(axis=1, keepdims=True))
    # Freeze observed candidate strength, then remove its two-hop influence in turn.
    propagation = 0.5 * transfer + 0.25 * (transfer @ transfer)
    effect = np.minimum(local[:, None], propagation * local[None, :])
    unexplained = local - np.minimum(local, effect.sum(axis=1))
    score = unexplained + np.linalg.norm(effect, axis=0)
    order = sorted(names, key=lambda s: (-score[pos[s]], s))
    roots = []
    residual = local.copy()
    for name in order:
        i = pos[name]
        if residual[i] >= math.asinh(3) and score[i] >= max(score) * 0.75:
            roots.append(name)
            residual = np.maximum(0, residual - effect[:, i])
            if len(roots) >= 3:
                break
    return {
        "order": order,
        "roots": roots,
        "conflict": conflict,
        "missing_trace": not observed[:, 1].any(),
        "missing_log": not observed[:, 2].any(),
    }


def grade(orders, truth):
    ranks = [
        row.index(label) + 1 if label in row else math.inf
        for row, label in zip(orders, truth, strict=True)
    ]
    return {
        "n": len(ranks),
        "present": sum(math.isfinite(r) for r in ranks),
        **{f"top{k}": sum(r <= k for r in ranks) for k in (1, 3, 5)},
        "mrr": round(sum(1 / r for r in ranks) / max(1, len(ranks)), 5),
    }


def mechanism(kpi):
    name = kpi.lower()
    for family, pattern in (
        ("memory", r"mem|swap|heap|rss"),
        ("compute", r"cpu|processor|load"),
        ("storage", r"disk|iowait|filesystem|fsync|write|read"),
        ("link", r"packet|queue|ping|network|retrans|drop|dns|route"),
        ("contention", r"lock|wait|hang|block|session|connection|rollback|replica"),
    ):
        if re.search(pattern, name):
            return family
    return "other"


def metric_evidence(windows, features=None):
    """Compare each KPI to its own reference and simultaneous peers of the same type."""
    services = defaultdict(Evidence)
    zscore = {}
    sustained = {}
    grouped = defaultdict(list)
    for (service, kpi), (before, after) in windows.items():
        if len(before) >= 5 and len(after) >= 2:
            grouped[len(before), len(after)].append((service, kpi, before, after))
    by_kpi = defaultdict(list)
    for batch in grouped.values():
        x, y = (np.asarray([row[i] for row in batch], float) for i in (2, 3))
        lo, med, hi = np.quantile(x, [0.25, 0.5, 0.75], axis=1)
        scale = np.maximum.reduce(
            [
                hi - lo,
                1.4826 * np.median(abs(x - med[:, None]), axis=1),
                0.05 * np.quantile(abs(x), 0.75, axis=1),
                np.full(len(x), 1e-6),
            ]
        )
        dev = abs(y - med[:, None]) / scale[:, None]
        z = np.max(abs(y - x.mean(axis=1)[:, None]), axis=1) / np.maximum(
            1e-6, x.std(axis=1)
        )
        g10 = 0.55 * np.median(dev, axis=1) + 0.45 * np.quantile(dev, 0.75, axis=1)
        # Estimate the size of a sustained step with unknown duration. Penalize isolated bursts.
        centered = y - med[:, None]
        sd = np.maximum.reduce([x.std(axis=1), 0.005 * abs(med), np.full(len(x), 1e-6)])
        prefix = np.cumsum(centered, axis=1) / np.sqrt(np.arange(1, y.shape[1] + 1))
        shift = np.max(abs(prefix[:, 1:]), axis=1) / sd
        if features is not None:
            wide = np.maximum(1e-6, x.std(axis=1))
            level = np.abs(y.mean(axis=1) - x.mean(axis=1)) / wide
            onset = np.abs(y[:, :2].mean(axis=1) - x[:, -3:].mean(axis=1)) / wide
            spread = y.std(axis=1) / wide
            sustained_change = np.quantile(dev, 0.25, axis=1)
            drop = (med - np.min(y, axis=1)) / scale
            jump = (np.max(y, axis=1) - med) / scale
            signal = np.stack(
                (z, g10, shift, level, onset, spread, sustained_change, drop, jump),
                axis=1,
            )
        for i, (service, kpi, _, _) in enumerate(batch):
            zscore[service] = max(zscore.get(service, 0), z[i])
            sustained[service] = max(sustained.get(service, 0), g10[i])
            by_kpi[kpi].append((service, shift[i]))
            if features is not None:
                family = (
                    "compute",
                    "memory",
                    "storage",
                    "link",
                    "contention",
                    "other",
                ).index(mechanism(kpi))
                if service not in features:
                    features[service] = np.zeros((7, signal.shape[1]))
                for slot in (family, 6):
                    features[service][slot] = np.maximum(
                        features[service][slot], signal[i]
                    )
    for kpi, rows in by_kpi.items():
        family = mechanism(kpi)
        common = np.median([v for _, v in rows]) if len(rows) >= 3 else 0.0
        for service, value in rows:
            e = services[service]
            surprise = max(0.0, value - common) / (1 + common)
            if family == "other":
                surprise *= 0.25
            if surprise > e.metric:
                e.metric = surprise
                e.mechanism = family
    return dict(services), zscore, sustained


def relative_features(features, evidence, edges):
    """Normalize resource innovations against the same incident's alternative explanations."""
    names = sorted(features)
    x = np.array(
        [
            np.concatenate(
                (
                    features[s].ravel(),
                    [
                        evidence[s].metric,
                        evidence[s].log or 0.0,
                        evidence[s].trace or 0.0,
                        sum(v for (_, b), v in edges.items() if b == s),
                        sum(v for (a, _), v in edges.items() if a == s),
                    ],
                )
            )
            for s in names
        ]
    )
    contrast = np.log1p(x) - np.log1p(np.median(x, axis=0))
    ratio = x / np.maximum(1.0, x.max(axis=0))
    return dict(zip(names, np.column_stack((contrast, ratio)), strict=True))


def fit_transfer(development):
    """Estimate root propensity from another environment. Equal total positive and negative mass per incident."""
    from sklearn.ensemble import ExtraTreesClassifier

    x, y, w = [], [], []
    for rows, label in development:
        if label not in rows or len(rows) < 2:
            continue
        for service, values in rows.items():
            x.append(values)
            y.append(int(service == label))
            w.append(1.0 if service == label else 1.0 / (len(rows) - 1))
    if not x:
        raise ValueError("no labelled development contrasts")
    return ExtraTreesClassifier(
        n_estimators=160, random_state=13, n_jobs=1, min_samples_leaf=2
    ).fit(x, y, sample_weight=w)


def transfer_order(model, features):
    if not features:
        return []
    names = sorted(features)
    scores = model.predict_proba([features[s] for s in names])[:, 1]
    return [names[i] for i in np.argsort(-scores, kind="stable")]
