"""Later, same-site panel. Test event-history transfer at the weakest horizon."""

import hashlib
import json
from pathlib import Path
from time import process_time

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier

from scripts.genesis13_audit import verify_ledger
from scripts.genesis13_predict import features, forecast, prior, regime
from scripts.genesis13_predict_eval import (
    BUDGETS,
    _days,
    _event_report,
    _paired_ci,
    _probability,
    onsets,
    replay,
    tail_mass,
    targets,
    threshold,
)

ROOT = Path(".venv/g13")


def contexts(data):
    """Exposure-adjusted event counts distinguish recurrent bursts from outages."""
    loss = data[:, :, 0]
    x = features(data)
    observed = np.isfinite(loss)
    exposure = np.zeros_like(observed)
    exposure[:, 1:] = (loss[:, :-1] < 0.1) & observed[:, 1:]
    failures = exposure & (loss >= 0.1)
    columns = [x]
    for a in (
        exposure,
        failures,
        observed & (loss >= 0.1),
        observed & (x[:, :, 5] >= 2),
    ):
        integral = np.cumsum(a, axis=1)
        for length in (3, 12, 72, 288):
            count = integral.copy()
            count[:, length:] -= integral[:, :-length]
            columns.append(count[:, :, None])
    return np.concatenate(columns, axis=2)


def learn(panels):
    xs, ys = [], []
    for data in panels:
        y = targets(data[:, :, 0], 1)
        ok = np.isfinite(y)
        xs.append(contexts(data)[ok])
        ys.append(y[ok])
    return HistGradientBoostingClassifier(
        max_iter=60,
        max_leaf_nodes=8,
        min_samples_leaf=120,
        l2_regularization=2.0,
        learning_rate=0.08,
        early_stopping=False,
        random_state=13,
    ).fit(np.concatenate(xs), np.concatenate(ys))


def models(data, base, model):
    loss = data[:, :, 0]
    p = forecast(data, 1, base)
    p["regime"] = regime(loss, base)[1]
    ok = loss < 0.1
    risk = np.full_like(loss, np.nan)
    risk[ok] = model.predict_proba(contexts(data)[ok])[:, 1]
    p["pooled"] = risk
    return p


def run():
    clock = process_time()
    w1 = np.concatenate([np.load(f".venv/g11/atlas11_mm_{i}.npy") for i in range(8)])
    w2 = np.concatenate(
        [np.load(f".venv/g12/atlas12_w2_{i}.npy")[:, :, :6] for i in range(8)]
    )
    w3 = np.load(ROOT / "w3.npy")[:, :, :6].copy()
    base = prior(w1, 1)
    model = learn([w1, w2])
    former = models(w3, base, model)
    past = targets(w3[:, :, 0], 1)
    past[:, :575] = np.nan
    period = np.load(ROOT / "w4.npy")
    data = period[:, :, :6].copy()
    scores = models(data, base, model)
    loss = data[:, :, 0]
    offsets = period[:, :, 6]
    events = onsets(loss)
    days = _days(loss)
    labels = targets(loss, 1)
    labels[:, :575] = np.nan
    valid = np.isfinite(labels)
    y = labels[valid]
    if not np.isfinite(offsets[events]).all() or int(y.sum()) != int(events.sum()):
        raise ValueError("missing lead timestamps or inconsistent denominator")
    ref = ((scores["trailing_prevalence"][valid] - y) ** 2).mean()
    report = {}
    hits = {}
    signals = features(data)
    precursors = np.zeros_like(events)
    precursors[:, 1:] = (
        (signals[:, :-1, 5] >= 2)
        | (signals[:, :-1, 6] >= 2)
        | (signals[:, :-1, 8] > 0)
        | (signals[:, :-1, 9] > 0)
    )
    for name, p in scores.items():
        r = _probability(y, p[valid], ref)
        r["predictions"] = hashlib.sha256(p.tobytes()).hexdigest()
        for price in BUDGETS:
            tail = tail_mass(past, former[name], int(_days(w3[:, :, 0]) * price))
            cutoff = threshold(p, tail)
            issued, lead, censored = replay(loss, p, offsets, 1, cutoff, price)
            hits[name, price] = (lead > 0).sum(1)
            result = _event_report(
                issued, lead, censored, events, precursors, days, True
            )
            ledger, sent, unknown, sha = verify_ledger(
                loss, offsets, p, cutoff, 1, price
            )
            if (len(ledger), sent, unknown) != (
                result["tp"],
                int(issued.sum()),
                censored,
            ) or result["fa_day_upper"] > price:
                raise ValueError("ledger mismatch")
            r[str(price)] = dict(result, ledger=sha)
        report[name] = r
    return {
        "events": int(events.sum()),
        "sites": len(data),
        "days": days,
        "metrics": report,
        "paired_pooled_minus_controls": {
            k: _paired_ci(hits["pooled", 1] - hits[k, 1], events.sum(1))
            for k in scores
            if k != "pooled"
        },
        "cpu_seconds": process_time() - clock,
    }


if __name__ == "__main__":
    (ROOT / "future.json").write_text(
        json.dumps(run(), indent=2, allow_nan=False) + "\n"
    )
