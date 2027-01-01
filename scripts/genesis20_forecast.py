"""Opt-in, offline Backblaze matched-issued-warning evaluator. No runtime changes."""

from __future__ import annotations

import argparse
import hashlib
import json
import pickle
from pathlib import Path

import numpy as np
from scipy.special import expit
from sklearn.ensemble import HistGradientBoostingClassifier

from scripts import genesis18_backblaze_alerts as alerts
from scripts import genesis18_backblaze_fit as fit
from scripts import genesis19_backblaze_trial as old
from scripts import genesis20_warning_queue as warning

H = 3
QUOTA_PER_1000 = 0.5
old.SPLITS = old.SPLITS | {"december": ("2025-12-18", 14, 4)}


def hgb(d):
    pop = fit.cohort(d, H)
    rows = pop["rows"]
    y = pop["target"]
    sample = np.random.default_rng(17 + H).random(len(d["serials"])) < 0.2
    sample[d["sn"][pop["events"]]] = True
    sel = (y >= 0) & sample[d["sn"][rows]]
    return HistGradientBoostingClassifier(
        max_depth=5,
        max_iter=180,
        learning_rate=0.06,
        l2_regularization=5,
        random_state=17,
    ).fit(old.matrix(d, rows[sel], False), y[sel])


def score(d, pop, model):
    rows = pop["rows"]
    risk = np.empty(len(rows), np.float32)
    change = np.empty_like(risk)
    for i in range(0, len(rows), 32768):
        sl = slice(i, i + 32768)
        x = fit.features(d, rows[sl])
        p = model.predict_proba(x)[:, 1].clip(1e-7, 1 - 1e-7)
        risk[sl] = expit(np.log(p / (1 - p)) + np.log(0.2))
        # Only positive day-to-day and three-calendar-day log SMART counter changes;
        # static counter levels and unavailable lags are not new damage evidence.
        change[sl] = x[:, 46] + 0.5 * x[:, 47]
    return risk, change


def execute(d, model, threshold):
    pop = fit.cohort(d, H)
    rows = pop["rows"]
    y = pop["target"]
    lead = pop["lead"]
    allids = fit._index(d)[0]
    ids = allids[rows]
    day = d["day"][rows]
    events = allids[pop["events"]]
    # Hashed serials are a deterministic tie-break only, never persisted in a public receipt.
    tie_map = np.array(
        [
            int.from_bytes(hashlib.sha256(s.encode()).digest()[:8], "big")
            for s in d["serials"]
        ],
        np.uint64,
    )
    if len(np.unique(tie_map)) != len(tie_map):
        raise ValueError("tie-key collision")
    ties = tie_map[d["sn"][rows]]
    risk, change = score(d, pop, model)
    starts = alerts.starts(risk > threshold, ids, day, H)
    caps = np.bincount(day[starts], minlength=d["days"])
    cap_fixed = (np.bincount(day, minlength=d["days"]) * QUOTA_PER_1000 / 1000).astype(
        int
    )
    out = {}
    hits = {}
    out["legacy"], hits["legacy"] = warning.assess(ids, starts, y, lead, events)
    ledgers = {"legacy": starts}
    for sched, slots in (("matched", caps), ("fixed", cap_fixed)):
        for reserve in (False, True):
            key = f"{sched}_{'hybrid' if reserve else 'risk'}"
            issued = warning.queue(
                ids, day, ties, risk, change, slots, horizon=H, change_share=reserve
            )
            actual = np.bincount(day[issued], minlength=d["days"])
            if not np.array_equal(actual, slots):
                raise RuntimeError("burdens unmatched")
            out[key], hits[key] = warning.assess(ids, issued, y, lead, events)
            ledgers[key] = issued
    paired = {}
    for a, b in (
        ("matched_risk", "legacy"),
        ("matched_hybrid", "legacy"),
        ("matched_hybrid", "matched_risk"),
        ("fixed_hybrid", "fixed_risk"),
    ):
        delta = hits[a].astype(int) - hits[b]
        ci = (
            np.quantile(
                np.random.default_rng(20)
                .choice(delta, (4000, len(delta)), replace=True)
                .mean(1),
                [0.025, 0.975],
            ).tolist()
            if len(delta)
            else None
        )
        paired[f"{a}_minus_{b}"] = {
            "gained": int((delta > 0).sum()),
            "lost": int((delta < 0).sum()),
            "paired_event_bootstrap95": ci,
        }
    return {
        "all_events": len(events),
        "eligible_events": len(np.unique(ids[y == 1])),
        "origin_labels": [int(np.sum(y == v)) for v in (-1, 0, 1)],
        "rows": len(d["sn"]),
        "fixed_slots_per_day": cap_fixed.tolist(),
        "adaptive_slots_per_day": caps.tolist(),
        "methods": out,
        "paired": paired,
        "source_members": [
            {k: r[k] for k in ("member", "compressed_sha256", "rows", "zip_crc32")}
            for r in d["manifest"]
        ],
    }, ledgers


def main():
    ap = argparse.ArgumentParser()
    for key in ("cache", "historical_freeze", "receipts"):
        ap.add_argument("--" + key.replace("_", "-"), required=True, type=Path)
    ap.add_argument(
        "--phase", choices=("freeze", "november", "december"), required=True
    )
    ap.add_argument(
        "--expected-freeze",
        help="Evaluator supplies the previously recorded freeze digest",
    )
    ap.add_argument(
        "--private-ledgers",
        type=Path,
        help="Local test-only directory; never commit row indices",
    )
    args = ap.parse_args()
    args.receipts.mkdir(parents=True, exist_ok=True)
    legacy = json.loads(args.historical_freeze.read_text())
    if (
        fit.sha(args.historical_freeze)
        != "2574962246a80f11247cba8521891f55163f51a2e1c6629492c9ca4ed6d520c6"
    ):
        raise ValueError("historical calibration fingerprint mismatch")
    train = old.panel(args.cache, "train")
    if [r["compressed_sha256"] for r in train["manifest"]] != [
        r["compressed_sha256"] for r in legacy["sources"]["train"]
    ]:
        raise ValueError("January source member mismatch")
    m = hgb(train)
    del train
    receipt = {
        "model": hashlib.sha256(pickle.dumps(m, protocol=5)).hexdigest(),
        "threshold": legacy["cuts"]["hgb"]["thresholds"]["1.0"],
        "horizon": H,
        "quota_per_1000": QUOTA_PER_1000,
        "growth_share": "one in four slots; one-day log-growth + 0.5 three-day log-growth; backfill with hazard",
        "december": "2025-12-18..31",
        "research_only": True,
        "source": {
            Path(x.__file__).name: fit.sha(Path(x.__file__))
            for x in (old, fit, alerts, warning)
        }
        | {Path(__file__).name: fit.sha(Path(__file__))},
    }
    freeze = args.receipts / "freeze.json"
    if args.phase == "freeze":
        old.write_exact(freeze, receipt)
        print("frozen", fit.sha(freeze), flush=True)
        return
    if (
        not args.expected_freeze
        or fit.sha(freeze) != args.expected_freeze
        or json.loads(freeze.read_text()) != receipt
    ):
        raise RuntimeError("source, model, or outside freeze identity changed")
    name = "final" if args.phase == "november" else "december"
    d = old.panel(args.cache, name)
    out, ledgers = execute(d, m, receipt["threshold"])
    out.update(phase=args.phase, freeze_sha256=args.expected_freeze)
    old.write_exact(args.receipts / (args.phase + ".json"), out)
    if args.private_ledgers:
        args.private_ledgers.mkdir(exist_ok=True, parents=True)
        for key, arr in ledgers.items():
            np.save(args.private_ledgers / (args.phase + "_" + key + ".npy"), arr)
    print(json.dumps(out["methods"], indent=2), flush=True)


if __name__ == "__main__":
    main()
