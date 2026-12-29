"""Independent historical-default replay and controlled unit metamorphism.

No external data, effects, registration, state or target-based parameter search.
The frozen incumbent is obtained from the repository to test *exact* default
compatibility. This is not a field benchmark or a substitute for full tests.
"""

import argparse
import hashlib
import json
import math
import random
import sys
import time
import types
from pathlib import Path

from backend import security_forecasting as native
from backend.evaluation import genesis5_reference_units as corrected

BASE = "345862b71dda4c760470af1fec85cd2e8d328e14"
LEGACY_SHA256_LF = "2b1c390976b6d463d7def5fab89e39785aa8fc5540214c3fbce5b09a91671d8b"
SCALE = 1e-6
FAMILIES = ("daily", "weekly", "trend", "level_shift", "noise", "constant")
POINT_FIELDS = ("estimate", "lower_90", "upper_90", "backtest_mae", "backtest_rmse",
                "mean_backtest_width_90", "persistence_mean_width_90", "winkler_score_90",
                "persistence_winkler_score_90", "persistence_mae", "interval_width_90")
DISCRETE_FIELDS = ("method_used", "concept_drift", "causal_eval_samples", "selection_samples",
                   "selection_embargoed_origins", "empirical_coverage_90", "persistence_coverage_90")


def old_module():
    source = Path(native.__file__).read_text(encoding="utf-8").encode()
    if hashlib.sha256(source).hexdigest() != LEGACY_SHA256_LF:
        raise ValueError("historical native forecasting source pin mismatch")
    name = "_frozen_native_forecast"
    module = types.ModuleType(name)
    sys.modules[name] = module
    exec(compile(source, name, "exec"), module.__dict__)
    return module, hashlib.sha256(source).hexdigest()


def histories():
    rng = random.Random(1728026)
    for family in FAMILIES:
        for repeat in range(6):
            noise = [rng.uniform(-.08, .08) for _ in range(506)]
            if family == "daily":
                values = [1.8 + .5 * math.sin((i + repeat * 4) * math.tau / 24) + noise[i]
                          for i in range(506)]
            elif family == "weekly":
                values = [1.4 + .2 * math.cos(i * math.tau / 24)
                          + .4 * math.sin(i * math.tau / 168) + noise[i] for i in range(506)]
            elif family == "trend":
                values = [-1.2 + .005 * i + noise[i] for i in range(506)]
            elif family == "level_shift":
                values = [1.1 + .04 * math.sin(i * math.tau / 24) + (2 if i >= 470 + repeat else 0)
                          + noise[i] for i in range(506)]
            elif family == "noise":
                values = [1 + noise[i] for i in range(506)]
            else:
                values = [1.0] * 506
            # Preserve missing clocks rather than compressing them. Negative
            # units in trend use no physical lower bound.
            past = [None if repeat % 2 and i % 13 == 0 else value for i, value in enumerate(values[:500])]
            yield family, past, values, None if family == "trend" else 0.0


def issue(fn, *args, **kwargs):
    start = time.process_time_ns()
    result = fn(*args, **kwargs)
    return result, time.process_time_ns() - start


def compare(a, b, factor):
    disagreements = []
    for key in ("state", "selected_method", "detected_seasonal_period", "concept_drift",
                "last_observation_age_steps", "observed_points", "missing_ratio"):
        if a.get(key) != b.get(key):
            disagreements.append(key)
    if set(a["horizons"]) != set(b["horizons"]):
        raise ValueError("horizon sets changed")
    maximum = 0.0
    for h, left in a["horizons"].items():
        right = b["horizons"][h]
        for key in DISCRETE_FIELDS:
            if left[key] != right[key]:
                disagreements.append(h + ":" + key)
        for key in POINT_FIELDS:
            maximum = max(maximum, abs(left[key] - right[key] / factor))
    return disagreements, maximum


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        raise ValueError("refusing to overwrite")
    legacy, pin = old_module()
    failures = []
    rows = []
    for i, (family, past, actual, lower) in enumerate(histories()):
        small = [None if v is None else v * SCALE for v in past]
        kwargs = dict(step_seconds=3600, lower_bound=lower)
        old_normal, _ = issue(legacy.forecast_series, past, **kwargs)
        old_small, _ = issue(legacy.forecast_series, small, **kwargs)
        calls = {
            "native": (corrected.forecast_series, past, kwargs),
            "native_small": (corrected.forecast_series, small, kwargs),
            "reference_unit": (corrected.forecast_series_with_reference, past, dict(kwargs, reference_scale=1.)),
            "reference_small": (corrected.forecast_series_with_reference, small, dict(kwargs, reference_scale=SCALE)),
        }
        names = tuple(calls)
        out, cpu = {}, {}
        for name in names[i % len(names):] + names[:i % len(names)]:
            fn, values, config = calls[name]
            out[name], cpu[name] = issue(fn, values, **config)
        ref_normal = dict(out["reference_unit"])
        ref_normal.pop("reference_scale")
        if out["native"] != old_normal or out["native_small"] != old_small or ref_normal != old_normal:
            failures.append(i)
        base_diff, base_max = compare(old_normal, old_small, SCALE)
        opt_diff, opt_max = compare(old_normal, out["reference_small"], SCALE)
        scores = {}
        for name, report in out.items():
            factor = SCALE if name.endswith("small") else 1.
            point_errors, proper_losses = [], []
            for row in report["horizons"].values():
                target = actual[499 + row["steps"]]
                point, lo, hi = [row[k] / factor for k in ("estimate", "lower_90", "upper_90")]
                point_errors.append(abs(target - point))
                proper_losses.append(hi - lo + 20 * max(0., lo - target, target - hi))
            scores[name] = dict(synthetic_three_target_mae=sum(point_errors)/3,
                                synthetic_three_target_winkler=sum(proper_losses)/3)
        rows.append(dict(family=family, case=i, old_native_scale_disagreements=base_diff,
                         old_native_scale_max_delta=base_max, explicit_scale_disagreements=opt_diff,
                         explicit_scale_max_delta=opt_max, cpu_ns=cpu, scores=scores))
    with args.output.open("x") as stream:
        json.dump(dict(
            scope="controlled metamorphic numerical compatibility; no operational accuracy assessment",
            base=BASE, original_source_sha256=pin,
            candidate_sha256=hashlib.sha256(Path(corrected.__file__).read_bytes()).hexdigest(),
            roster=FAMILIES, histories=len(rows), seed=1728026, physical_scale_factor=SCALE,
            controls_per_case=4, observed_calendar_slots_per_case=500,
            exact_default_and_reference1_failures=failures,
            opt_in_scale_discrete_mismatches=sum(bool(row["explicit_scale_disagreements"]) for row in rows),
            old_native_scale_discrete_mismatches=sum(bool(row["old_native_scale_disagreements"]) for row in rows),
            maximum_opt_in_physical_metric_delta=max(row["explicit_scale_max_delta"] for row in rows),
            maximum_native_physical_metric_delta=max(row["old_native_scale_max_delta"] for row in rows),
            sum_cpu_ns={key:sum(row["cpu_ns"][key] for row in rows) for key in rows[0]["cpu_ns"]},
            rows=rows,
            limitations="No guarantee at ties, subnormal values, unrepresentable ratios or a false caller-supplied reference. Synthetic cases are only controlled numerical checks. Authenticated route and default remain unchanged; full CI not run."
        ), stream, indent=2, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
