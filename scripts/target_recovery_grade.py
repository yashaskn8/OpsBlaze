"""Independent offline endpoint arithmetic. Keep individual observations private."""

from __future__ import annotations

import ast
import hashlib
import json
import math
from pathlib import Path

import numpy as np


def ratio(n, d):
    return n / d if d else None


def recover(truths, predictions):
    """Micro-averaged set recovery. None abstains and misses every true item."""
    tp = fp = fn = decided = exact = 0
    for truth, pred in zip(truths, predictions, strict=True):
        observed = set() if pred is None else set(pred)
        actual = set(truth)
        tp += len(observed & actual)
        fp += len(observed - actual)
        fn += len(actual - observed)
        decided += int(pred is not None)
        exact += int(pred is not None and actual == observed)
    n = len(truths)
    return {
        "n": n,
        "exact": exact,
        "decided": decided,
        "wrong": decided - exact,
        "coverage": ratio(decided, n),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": ratio(tp, tp + fp),
        "recall": ratio(tp, tp + fn),
        "f1": ratio(2 * tp, 2 * tp + fp + fn),
    }


def paired(old, new):
    """Percentile bootstrap, one matched binary pair per system or first failure."""
    old, new = map(np.asarray, (old, new))
    if (
        old.shape != new.shape
        or old.ndim != 1
        or not len(old)
        or not np.isin(old, [0, 1]).all()
        or not np.isin(new, [0, 1]).all()
    ):
        raise ValueError("expected nonempty aligned binary endpoints")
    delta = new.astype(int) - old.astype(int)
    draws = np.random.default_rng(8143).multinomial(
        len(delta), np.bincount(delta + 1, minlength=3) / len(delta), size=20000
    )
    bounds = np.quantile((draws[:, 2] - draws[:, 0]) / len(delta), [0.025, 0.975])
    gained, lost = int((delta == 1).sum()), int((delta == -1).sum())
    # A sparse percentile interval can miss zero with only five discordant pairs.
    discordant = gained + lost
    tail = sum(math.comb(discordant, i) for i in range(min(gained, lost) + 1))
    return {
        "n": len(delta),
        "gained": gained,
        "lost": lost,
        "sign_p_two_sided": min(1.0, 2 * tail / (1 << discordant)),
        "delta": float(delta.mean()),
        "interval95": bounds.tolist(),
    }


def census(d, failure):
    """First dated failures per serial/model epoch, including those with no origin."""
    day, sn, model = (d[k] for k in ("day", "sn", "model"))
    if (
        day.ndim != 1
        or not len(day)
        or any(v.shape != day.shape for v in (sn, model, failure))
        or not np.isin(failure, [0, 1]).all()
        or day.dtype.kind not in "iu"
        or np.any(day < 0)
        or np.any(day >= d["days"])
        or np.any(sn[1:] < sn[:-1])
        or np.any((sn[1:] == sn[:-1]) & (day[1:] <= day[:-1]))
    ):
        raise ValueError("invalid calendar, event or device ordering")
    day = day.astype(np.int64, copy=False)
    starts = np.r_[True, (sn[:-1] != sn[1:]) | (model[:-1] != model[1:])]
    ids = starts.cumsum(dtype=np.int32) - 1
    when = np.full(int(ids[-1]) + 1, d["days"] + 3, dtype=np.int32)
    failed = np.flatnonzero(failure)
    np.minimum.at(when, ids[failed], day[failed])
    rows = np.flatnonzero((day < when[ids]) & (day < d["days"] - 3))
    delta = when[ids[rows]] - day[rows]
    end = rows + 3
    last = end.clip(max=len(day) - 1)
    full = (end < len(day)) & (ids[rows] == ids[last]) & (day[last] == day[rows] + 3)
    return {
        "rows": rows,
        "ids": ids[rows],
        "epochs": len(when),
        "targets": np.flatnonzero((when >= 7) & (when < d["days"])),
        "outcome": np.where(delta <= 3, 1, np.where(full, 0, -1)).astype(np.int8),
        "lead": np.where(delta <= 3, delta, 0).astype(np.int8),
    }


def dispatch(ids, day, ties, risk, slots):
    """Full stable sort at each origin date. Cooldown survives pre-roll."""
    if (
        risk.ndim != 1
        or any(x.shape != risk.shape for x in (day, ties, ids))
        or slots.ndim != 1
        or any(x.dtype.kind not in "iu" for x in (ids, day, ties))
        or risk.dtype.kind != "f"
        or not np.isfinite(risk).all()
        or np.any((risk < 0) | (risk > 1))
        or slots.dtype.kind not in "iu"
        or np.any(slots < 0)
        or np.any(day < 0)
        or np.any(day >= len(slots))
    ):
        raise ValueError("invalid dispatch inputs")
    picks = []
    prior = set()
    for t, k in enumerate(slots):
        rows = np.flatnonzero(day == t)
        order = rows[np.lexsort((ties[rows], -risk[rows]))]
        selected = []
        for j in order:
            if len(selected) == k:
                break
            if ids[j] not in prior:
                selected.append(j)
        if len(selected) != k or len(set(ids[selected])) != k:
            raise ValueError("realized budget mismatch")
        picks.append(selected)
        prior = {ids[j] for batch in picks[-2:] for j in batch}
    return np.array([i for batch in picks for i in batch], np.int64)


def warnings(ids, day, issue, outcome, lead, targets, slots):
    """Charge every issue. Prior positives and unresolved outcomes earn no credit."""
    if (
        any(x.ndim != 1 for x in (ids, issue, targets, slots))
        or any(x.shape != ids.shape for x in (day, outcome, lead))
        or issue.dtype.kind not in "iu"
        or np.any(issue < 0)
        or np.any(issue >= len(ids))
        or len(np.unique(targets)) != len(targets)
        or not np.isin(outcome, [-1, 0, 1]).all()
        or not np.array_equal(outcome == 1, lead > 0)
    ):
        raise ValueError("invalid warning ledger")
    if not np.array_equal(np.bincount(day[issue], minlength=len(slots)), slots):
        raise ValueError("actual daily quota mismatch")
    last = {}
    for j in issue:
        if int(day[j]) - last.get(ids[j], -3) < 3:
            raise ValueError("overlapping notification horizons")
        last[ids[j]] = int(day[j])
    positive = issue[outcome[issue] == 1]
    in_window = day[positive] + lead[positive] >= 7
    if not np.array_equal(in_window, np.isin(ids[positive], targets)):
        raise ValueError("event outside the supplied date census")
    credited = positive[in_window]
    hit = np.isin(targets, ids[credited])
    w, n, k = len(issue), len(targets), len(credited)
    if k != int(hit.sum()) or not np.isin(lead[positive], [1, 2, 3]).all():
        raise ValueError("invalid first-event ledger")
    return {
        "charged": w,
        "targets": n,
        "exact": k,
        "prior_positive": len(positive) - k,
        "preboundary_target_hits": int((day[credited] < 7).sum()),
        "unresolved": int((outcome[issue] < 0).sum()),
        "known_false": int((outcome[issue] == 0).sum()),
        "preboundary": int((day[issue] < 7).sum()),
        "lead_days": [int((lead[credited] == v).sum()) for v in (1, 2, 3)],
        "precision_lower": ratio(k, w),
        "recall": ratio(k, n),
        "f1_lower": ratio(2 * k, w + n),
    }, hit


def historical():
    """Reconcile published counts and source hashes without recreating private ledgers."""
    root = Path(__file__).resolve().parents[1]
    docs = root / "docs" / "engineering"

    def read(name):
        return json.loads(
            (docs / name / "independent_aggregate.json").read_text(encoding="utf-8")
        )

    a, b = read("genesis_xxxi"), read("genesis_xxxii")
    basis = b["basis"]
    graph = basis["targets"]["graph"]
    effects = a["effects"]
    moments = a["cumulants"]
    j = a["temporal"]
    vector = b["temporal"]["by_driver_count"]["2"]
    archived = (
        docs / "genesis_xxix/archive/temporal_joint_sparse_frozen.py.txt"
    ).read_text(encoding="utf-8")
    for script, receipt in (
        ("genesis32_source_basis", basis),
        ("genesis26_resource_effects", effects),
        ("genesis29_residual_cumulants", moments),
        ("genesis29_temporal_joint_sparse", j),
        ("genesis30_temporal_adaptive_states", b["temporal"]),
    ):
        source = (root / "scripts" / (script + ".py")).read_text(encoding="utf-8")
        if receipt is j:
            if ast.dump(ast.parse(source)) != ast.dump(ast.parse(archived)):
                raise ValueError("archived J syntax tree mismatch")
            source = archived
        if hashlib.sha256(source.encode()).hexdigest() != receipt["source"]:
            raise ValueError("historical source mismatch for " + script)

    july = json.loads(
        (docs / "genesis_xxxii/forecast_july_summary.json").read_text(encoding="utf-8")
    )
    for name in ("baseline", "candidate"):
        hits = july[name + "_hits"]
        if (
            hits != sum(july[name + "_leads_1_2_3_days"])
            or hits
            + sum(
                july[k + "_" + name]
                for k in (
                    "known_false_warnings",
                    "unresolved_warnings",
                    "pre_window_positive_warnings",
                )
            )
            != july["charged_warnings_per_arm"]
        ):
            raise ValueError("July ledger mismatch")
    may = (docs / "genesis_forward/may_qualification.md").read_text(encoding="utf-8")
    if "| 54/170 | 48/170 |" not in may or "| 2,449 | 2,449 |" not in may:
        raise ValueError("May aggregate mismatch")
    return {
        "basis": [
            graph["exact"]["combined"]["actual_unique"],
            graph["complete"],
            basis["N"],
        ],
        "effects": [effects["methods"]["joint"]["exact_effect"], effects["N"]],
        "temporal": [j["methods"]["J"]["exact"], j["eligible"]],
        "support": [moments["methods"]["joint"]["exact_support"], moments["eligible"]],
        "vector": [vector["methods"]["K"]["exact"], vector["N"]],
        "july_richer": [july["candidate_hits"], july["target_failures"]],
        "may_original": [54, 170],
        "may_rejected": [48, 170],
    }
