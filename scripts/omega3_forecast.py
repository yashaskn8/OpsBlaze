"""Bounded, day-forward Backblaze experiment. No model state enters serving."""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections import deque
from datetime import date
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score

from scripts.titan_omega2_backblaze_nov import SHARED_SMART_COLS

ROOT = Path(os.environ.get("LOCALAPPDATA", ".")) / "OpsBlazeCache"
HORIZON = 3


def _stream(split):
    if split == "fit":
        files = sorted((ROOT / "backblaze").glob("q*_smart.parquet"))
    else:
        files = sorted(
            (ROOT / ("backblaze_q4_2025" if split == "cal" else "backblaze_q4_2025_nov")).glob("*.parquet")
        )
        files = files[: 10 if split == "cal" else 21]
    for path in files:
        source = pq.ParquetFile(path)
        for j in range(source.num_row_groups):
            t = source.read_row_group(j, use_threads=False)
            serial = "serial_number" if split == "fit" else "serial_id"
            if split == "fit":
                (stamp,) = pc.unique(t["date"]).to_pylist()
            else:
                stamp = path.stem
            keys = t[serial].combine_chunks()
            if len(pc.unique(keys)) != len(keys) or keys.null_count or t["failure"].null_count:
                raise ValueError("ambiguous observation")
            raw = np.column_stack([pc.fill_null(t[c], -1).to_numpy() for c in SHARED_SMART_COLS])
            if raw.dtype != np.int64:
                raise ValueError("exact signed SMART integers required")
            yield date.fromisoformat(stamp).toordinal(), keys, raw, t["failure"].to_numpy().astype(bool)


def _match(keys, other):
    return pc.fill_null(pc.index_in(keys, value_set=other), -1).to_numpy()


def _features(raw, prev, valid):
    # SMART 188 is compared as an integer before any floating point conversion.
    # Vendor layout is not assured. Do not give the packed fields universal units.
    logs = np.log1p(raw.clip(min=0)).astype(np.float32)
    masks = (raw >= 0) & (prev >= 0) & valid[:, None]
    rising = masks & (raw > prev)
    indices = [0, 3, 4, 7, 8]
    packed = raw[:, 4].clip(min=0)
    older = prev[:, 4].clip(min=0)
    transitions = [
        (((packed >> shift) & 65535) > ((older >> shift) & 65535)) & masks[:, 4] for shift in (0, 16, 32)
    ]
    return np.column_stack(
        [
            logs,
            raw < 0,
            rising[:, indices],
            *transitions,
            (raw[:, indices] > 0).sum(axis=1).astype(np.float32),
            valid,
        ]
    ).astype(np.float32)


def _labels(days):
    keys = days[0][1]
    lead = np.zeros(len(keys), dtype=np.int8)
    observed = np.ones(len(keys), dtype=bool)
    for ahead, (_, later, _, failed) in enumerate(list(days)[1:], start=1):
        pos = _match(keys, later)
        event = (pos >= 0) & failed[pos]
        lead[event & (lead == 0)] = ahead
        observed &= pos >= 0
    # Never silently label a vanished device healthy.
    return lead, observed | (lead > 0)


def _origins(split, events):
    days = deque()
    prior = None
    failed_before = set()
    rng = np.random.default_rng(4127)
    for day in _stream(split):
        if days and day[0] != days[-1][0] + 1:
            prior = None
            days.clear()
        if days and events is not None:
            for sid in day[1].filter(pa.array(day[3])).to_pylist():
                events.setdefault(sid, day[0])
        days.append(day)
        if len(days) < HORIZON + 1:
            continue
        stamp, ids, raw, fail = days[0]
        lead, known = _labels(days)
        failed_before.update(ids.filter(pa.array(fail)).to_pylist())
        eligible = ~pc.is_in(ids, value_set=pa.array(list(failed_before), type=ids.type)).to_numpy(
            zero_copy_only=False
        )
        if split == "fit":
            eligible &= known & ((lead > 0) | (rng.random(len(ids)) < 0.02))
        ix = np.flatnonzero(eligible)
        keys = ids.take(pa.array(ix))
        prev = raw[ix]
        valid = np.zeros(len(ix), dtype=bool)
        if prior is not None:
            pos = _match(keys, prior[1])
            valid = pos >= 0
            prev = prior[2][pos]
        yield stamp, keys, _features(raw[ix], prev, valid), lead[ix], known[ix]
        prior = days.popleft()


def _fit():
    x, y = [], []
    for _, _, features, lead, _ in _origins("fit", None):
        x.append(features)
        y.append(lead > 0)
    data, target = np.vstack(x), np.concatenate(y)
    print("fit", len(data), int(target.sum()), flush=True)
    # Case-control sampling changes prior odds. Re-estimate intercept and slope
    # from a later complete cohort, independently for each head.
    models = []
    for k in (9, data.shape[1]):
        model = LogisticRegression(C=0.5, max_iter=500, tol=1e-6).fit(data[:, :k], target)
        if model.n_iter_[0] >= 500:
            raise ValueError("fit did not converge")
        models.append(model)
    return models


def _logits(models, x):
    return [m.decision_function(x[:, : m.n_features_in_]) for m in models]


def _select(sids, scores, blocked, count):
    eligible = ~np.isin(sids, blocked)
    ix = np.flatnonzero(eligible)
    if len(ix) < count:
        raise ValueError("warning budget cannot be matched")
    return ix[np.lexsort((sids[ix], -scores[ix]))[:count]]


def main():
    start = time.perf_counter()
    models = _fit()
    cal, outcomes = [], []
    for _, _, x, lead, known in _origins("cal", None):
        cal.append(np.column_stack(_logits(models, x[known])))
        outcomes.append(lead[known] > 0)
    z, y = np.vstack(cal), np.concatenate(outcomes)
    scale = [LogisticRegression(C=10, tol=1e-8).fit(z[:, [i]], y) for i in range(len(models))]
    print("cal", len(y), int(y.sum()), flush=True)
    events, truth = {}, []
    names = ["logistic", "transition_logistic"]
    predictions = {k: [] for k in names}
    warnings = {k: [] for k in names}
    cooldowns = {k: deque(maxlen=HORIZON - 1) for k in names}
    daily = []
    for stamp, ids, x, lead, known in _origins("test", events):
        sids = ids.to_numpy()
        budget = len(ids) // 1000
        daily.append([stamp, len(ids), budget, int((~known).sum())])
        truth.append(lead[known] > 0)
        for k, logit, scaler in zip(names, _logits(models, x), scale, strict=True):
            p = scaler.predict_proba(logit[:, None])[:, 1]
            predictions[k].append(p[known])
            queue = cooldowns[k]
            blocked = np.concatenate(queue) if queue else np.empty(0, dtype=sids.dtype)
            ix = _select(sids, p, blocked, budget)
            queue.append(sids[ix])
            warnings[k].extend((stamp, int(sids[i]), int(lead[i]), bool(known[i])) for i in ix)
    if len(daily) != 18:
        raise ValueError("incomplete test span")
    y = np.concatenate(truth)
    out = {
        "daily_origin_ordinal_rows_budget_censored": daily,
        "observed_rows": len(y),
        "positive_rows": int(y.sum()),
        "failure_devices": len(events),
        "methods": {},
    }
    hits = {}
    for k in names:
        w = warnings[k]
        p = np.concatenate(predictions[k])
        hits[k] = {sid for t, sid, lead, _ in w if lead and events[sid] == t + lead}
        leads = [lead for _, _, lead, _ in w if lead]
        out["methods"][k] = {
            "alerts": len(w),
            "unresolved_alerts": sum(not known for *_, known in w),
            "hits": len(hits[k]),
            "recall": len(hits[k]) / len(events),
            "precision_lower": len(hits[k]) / len(w),
            "mean_lead_days": float(np.mean(leads)) if leads else None,
            "average_precision": float(average_precision_score(y, p)),
            "brier": float(np.mean((p - y) ** 2)),
            "expected_positive_rows": float(p.sum()),
            "prediction_hash": hashlib.sha256(p.tobytes()).hexdigest(),
        }
    out["only_baseline"] = len(hits[names[0]] - hits[names[1]])
    out["only_candidate"] = len(hits[names[1]] - hits[names[0]])
    out["elapsed_s"] = time.perf_counter() - start
    print(json.dumps(out, indent=2))
    Path(".venv/o3/forecast.json").write_text(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
