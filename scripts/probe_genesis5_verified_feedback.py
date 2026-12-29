"""Matched synthetic delayed-learning admission and cost; never a field grade."""

import argparse
from dataclasses import replace
import gc
import hashlib
import json
import math
import os
from pathlib import Path
import random
from statistics import median
import time
import tracemalloc

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.evaluation.genesis2_delayed_feedback import DelayedOnlineRaw
from backend.evaluation import genesis5_verified_feedback as verified

FIRST = 1_700_000_000
CADENCE = 3600
SLOTS = 500
SEED = 709174


def unsigned_replay(batches):
    learner = DelayedOnlineRaw()
    for batch in batches:
        out = learner.step(batch)
    return {h: r["online_raw"] for h, r in out.items()}


def make_request(case, key, rng):
    values = [5 + .8 * math.sin((case + i) * math.tau / 24) + rng.uniform(-.2, .2)
              + (1.2 if case % 3 == 1 and i >= 375 else 0.) for i in range(506)]
    batches = [[] for _ in range(SLOTS)]
    roster = []
    for event in range(SLOTS):
        lag = rng.randrange(4)
        if event + lag >= SLOTS or rng.random() < .09:
            continue
        if case % 3 == 2 and 250 <= event < 265:
            continue
        batches[event + lag].append((event, values[event]))
        row = verified.VerifiedForecastReceipt(
            "controlled-fixture", "one-stream", CADENCE, FIRST + event * CADENCE,
            FIRST + (event + lag) * CADENCE, hashlib.sha256(f"{case}:{event}".encode()).hexdigest(),
            values[event], b"",
        )
        roster.append(replace(row, signature=key.sign(verified.receipt_statement(row))))
    rng.shuffle(roster)
    return values, batches, roster


def run_probe():
    key = Ed25519PrivateKey.generate()  # synthetic ephemeral test key; never saved
    rng = random.Random(SEED)
    cfg = dict(verifier_pin=key.public_key(), tenant="controlled-fixture", stream="one-stream",
               start_epoch=FIRST, slots=SLOTS, step_seconds=CADENCE)
    rows, mismatches = [], []
    first = None
    for case in range(12):
        t = time.perf_counter()
        values, batches, roster = make_request(case, key, rng)
        preparation_ms = (time.perf_counter() - t) * 1000
        first = (batches, roster) if first is None else first
        calls = {
            "legacy_unsigned": lambda: unsigned_replay(batches),
            "verified_candidate": lambda: verified.forecast_verified_receipts(roster, **cfg)["horizons"],
        }
        result, wall_ms, cpu_ms = {}, {}, {}
        order = tuple(calls) if case % 2 == 0 else tuple(calls)[::-1]
        for name in order:
            t, c = time.perf_counter_ns(), time.process_time_ns()
            result[name] = calls[name]()
            wall_ms[name] = (time.perf_counter_ns() - t) / 1e6
            cpu_ms[name] = (time.process_time_ns() - c) / 1e6
        if result["legacy_unsigned"] != result["verified_candidate"]:
            mismatches.append(case)
        actual = {h: values[SLOTS+h-1] for h in (1, 3, 6)}
        scores = {}
        for name, preds in result.items():
            if set(preds) != set(actual):
                raise ValueError("incomplete forecast")
            errors = [abs(actual[h] - triple[0]) for h, triple in preds.items()]
            winkler = [hi-lo + 20*max(0., lo-actual[h], actual[h]-hi)
                       for h, (_, lo, hi) in preds.items()]
            coverage = [lo <= actual[h] <= hi for h, (_, lo, hi) in preds.items()]
            scores[name] = dict(mae=sum(errors)/3, winkler90=sum(winkler)/3,
                                coverage90=sum(coverage)/3, max_horizon_absolute_error=max(errors))
        rows.append(dict(case=case, receipts=len(roster), wall_ms=wall_ms, cpu_ms=cpu_ms,
                         generation_and_signing_ms=preparation_ms, synthetic_targets=scores))

    batches, roster = first
    memory = {}
    for name in ("legacy_unsigned", "verified_candidate"):
        gc.collect()
        tracemalloc.start()
        if name == "legacy_unsigned":
            unsigned_replay(batches)
        else:
            verified.forecast_verified_receipts(roster, **cfg)
        memory[name] = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()

    # A genuine verified observation, aliased under a distinct calendar slot.
    # Legacy input cannot express identity and will learn both; the new gate
    # rejects before any learner state is created. This is a schema limitation
    # reproduction, not an external forgery or assumption of key theft.
    honest = roster[0]
    occupied = {r.observed_epoch for r in roster}
    alias_slot = next(i for i in range(SLOTS) if FIRST+i*CADENCE not in occupied)
    alias = replace(honest, observed_epoch=FIRST+alias_slot*CADENCE, received_epoch=FIRST+alias_slot*CADENCE)
    alias = replace(alias, signature=key.sign(verified.receipt_statement(alias)))
    contaminated = [list(b) for b in batches]
    contaminated[alias_slot].append((alias_slot, alias.value))
    before = unsigned_replay(batches)
    after = unsigned_replay(contaminated)
    try:
        verified.forecast_verified_receipts([*roster, alias], **cfg)
    except verified.ReceiptAdmissionError as exc:
        rejected_alias = str(exc)
    else:
        raise AssertionError("alias entered verified learner")
    methods = ("legacy_unsigned", "verified_candidate")
    return {
        "scope": "deterministic synthetic controlled receipt mechanics, ephemeral locally generated test key; no field provenance or accuracy claim",
        "source_sha256": hashlib.sha256(Path(verified.__file__).read_bytes()).hexdigest(),
        "cpu_affinity": sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None,
        "seed": SEED, "windows": len(rows), "calendar_slots_per_window": SLOTS,
        "valid_forecast_endpoints_per_method": 9*len(rows), "valid_receipts": sum(row["receipts"] for row in rows),
        "valid_forecast_exact_mismatches": mismatches,
        "methods": {k: dict(median_ms=median(row["wall_ms"][k] for row in rows),
                            max_ms=max(row["wall_ms"][k] for row in rows),
                            cpu_total_ms=sum(row["cpu_ms"][k] for row in rows),
                            peak_traced_bytes_first_window=memory[k],
                            synthetic_only_mean_mae=sum(row["synthetic_targets"][k]["mae"] for row in rows)/len(rows),
                            synthetic_only_mean_winkler90=sum(row["synthetic_targets"][k]["winkler90"] for row in rows)/len(rows),
                            synthetic_only_coverage90=sum(row["synthetic_targets"][k]["coverage90"] for row in rows)/len(rows))
                    for k in methods},
        "alias_control": {
            "legacy_accepts_distinct_clock_same_unrepresentable_identity": True,
            "legacy_output_changed": before != after,
            "legacy_max_abs_endpoint_delta": max(abs(p-q) for h in before for p, q in zip(before[h], after[h])),
            "signed_duplicate_outcome_rejection": rejected_alias,
        },
        "limitations": "Roster generation and signing excluded from learner timing (separate per-window measurement). Tracemalloc not process RSS. Same frozen estimator, no gain in clean predictive accuracy. No proof of real source attestation, custody key trust, freshness, signer honesty, external effects or cross-request rollback. Replayed windows discard all model state.",
        "rows": rows,
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("output", type=Path)
    args = p.parse_args()
    with args.output.open("x") as stream:
        json.dump(run_probe(), stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
