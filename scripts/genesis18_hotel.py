"""Unfamiliar hotel architecture. Score cgroup telemetry without stressor, placement or pod metadata."""

import csv
import hashlib
import io
import json
import time
import warnings
from collections import defaultdict
from pathlib import Path

import numpy as np

from scripts.genesis18_hotel_archive import CACHE, REV, SHA

# Groups share underlying counters. Do not multiply them as independent measurements.
GROUPS = (
    ("IPC", "core_bound", "backend_bound", "cycles"),
    ("LLC_MPKI", "L1_miss_rate", "L2_miss_rate", "LLC_miss_rate", "LLC_replacements"),
    ("DRAM_read_BW", "DRAM_write_BW", "memory_bound", "memory_load_latency"),
    ("cpu_migrations", "scheduler_delay", "run_queue_length", "context_switches"),
    ("instructions", "cpu_utilization", "task_clock"),
)
FEATURES = sum(GROUPS, ())
DOC = Path("docs/engineering/genesis_xviii")


def counters(text):
    rows = csv.reader(io.StringIO(text))
    header = next(rows)
    selected = {}
    for j, key in enumerate(header):
        parts = key.split("_", 3)
        if len(parts) != 4 or parts[2] not in {"function", "store"}:
            continue
        feature = parts[3].removesuffix("_unknown_unknown_semantic")
        if feature == parts[3] or feature not in FEATURES:
            continue
        ident = (parts[0], feature)
        if ident in selected:
            raise ValueError("duplicate cgroup series")
        selected[ident] = j
    values = list(rows)
    if not values or any(len(x) != len(header) for x in values):
        raise ValueError("incomplete time series table")
    return {
        k: np.asarray([x[j] or np.nan for x in values], dtype=float)
        for k, j in selected.items()
    }


def array(series, names):
    size = len(next(iter(series.values())))
    return np.stack(
        [[series.get((s, k), np.full(size, np.nan)) for k in FEATURES] for s in names]
    )


def robust(x, axis):
    m = np.nanmedian(x, axis=axis, keepdims=True)
    return m, np.nanmedian(np.abs(x - m), axis=axis, keepdims=True) * 1.4826


def diagnose(ref, x):
    """Service × counter × time. Require at least half of each series to be available."""
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", "All-NaN slice encountered", RuntimeWarning)

        def clean(y):
            y = np.where(np.isfinite(y), y, np.nan)
            return np.where(
                np.isfinite(y).sum(axis=-1, keepdims=True) * 2 >= y.shape[-1], y, np.nan
            )

        normal, current = clean(ref), clean(x)
        base, scale = robust(normal, 2)
        # Resolution floor combines within-service and population scale.
        denom = np.maximum(
            scale,
            0.03 * np.abs(base) + 0.01 * np.nanmedian(np.abs(base), axis=0) + 1e-9,
        )
        z = (current - base) / denom
        peak = np.nanmax(np.abs(z), axis=(1, 2))
        sustained = np.nanmedian(z, axis=2)
        med, spread = robust(sustained, 0)
        peers = np.abs(sustained - med) / np.maximum(spread, 1.0)
        # Suppress common changes in request volume. Contrast cost per unit of work.
        work = FEATURES.index("instructions")
        pos = np.nanmedian(current, axis=2)
        stabilizer = denom[:, :, 0]
        growth = np.arcsinh(pos / stabilizer) - np.arcsinh(base[:, :, 0] / stabilizer)
        for key in (
            "cycles",
            "cpu_utilization",
            "task_clock",
            "DRAM_read_BW",
            "DRAM_write_BW",
            "LLC_replacements",
        ):
            growth[:, FEATURES.index(key)] -= growth[:, work]
        loc, mad = robust(growth, 0)
        surprise = np.abs(growth - loc) / np.maximum(mad, 0.05)
        channels = np.stack(
            [
                np.nanmax(surprise[:, [FEATURES.index(k) for k in g]], axis=1)
                for g in GROUPS
            ],
            axis=1,
        )
        joint = np.sqrt(np.nansum(np.log1p(channels**2) ** 2, axis=1))
        joint[np.isfinite(channels).sum(axis=1) < 2] = np.nan
        return {
            "peak": peak,
            "sustained": np.nanmax(np.abs(sustained), axis=1),
            "peers": np.nanmax(peers, axis=1),
            "joint": joint,
        }


def select(scores):
    if np.isfinite(scores).sum() < 4:
        return set()
    center, spread = robust(scores, 0)
    return set(np.flatnonzero(scores > center + 3 * np.maximum(spread, 1e-8)))


def read(entry, kind):
    data = (CACHE / f"{int(entry['alias'])}.{kind}").read_bytes()
    if hashlib.sha256(data).hexdigest() != entry[kind]:
        raise ValueError("cache changed")
    return data.decode()


def chronological(entries, baseline):
    # Use timestamps only for ordering. Do not supply time, sequence index or
    # placement metadata to any ranking function.
    def bounds(entry):
        lines = read(entry, "cgroup").splitlines()[1:]
        return int(lines[0].split(",")[0]), int(lines[-1].split(",")[0])

    ordered = sorted(entries, key=bounds)
    if ordered[0] != baseline or any(
        bounds(b)[0] <= bounds(a)[1] for a, b in zip(ordered, ordered[1:], strict=False)
    ):
        raise ValueError("overlap or non-initial reference")
    return ordered


def evaluate(*, rolling=False):
    entries = json.loads((CACHE / "roster.json").read_text())
    first = next(
        e
        for name, e in entries.items()
        if name.endswith("_healthy-baseline") or name.endswith("_healthy_baseline")
    )
    baseline = counters(read(first, "cgroup"))
    names = sorted({name for name, _ in baseline})
    ref = array(baseline, names)
    assert len(names) == 22
    forecast = {}
    digest = hashlib.sha256()
    cpu = 0.0
    sequence = chronological(entries.values(), first) if rolling else entries.values()
    history = [ref]
    for e in sequence:
        if e == first:
            continue
        x = array(counters(read(e, "cgroup")), names)
        start = time.process_time()
        scores = diagnose(np.concatenate(history, axis=2) if rolling else ref, x)
        if rolling:
            # Unlabelled trailing reference, including earlier stressed windows.
            history = [*history[-31:], x]
        cpu += time.process_time() - start
        forecast[e["alias"]] = scores
        digest.update(np.stack(list(scores.values())).tobytes())
    # Label access is isolated to scoring. Conservative last rank for tied scores.
    rows = defaultdict(lambda: defaultdict(list))
    layout = defaultdict(list)
    for e in entries.values():
        if e == first:
            continue
        info = json.loads(read(e, "labels"))
        scores = forecast[e["alias"]]
        truth = (
            {names.index(t) for t in info["target_services"]}
            if info["kind"] == "stress"
            else set()
        )
        if not truth:
            for method, s in scores.items():
                rows["healthy"][method].append([int(not select(s)), len(select(s))])
            continue
        group = "single" if len(truth) == 1 else "paired"
        line = []
        for method, s in scores.items():
            ranks = [np.sum(s >= s[i]) if np.isfinite(s[i]) else np.inf for i in truth]
            got = select(s)
            values = [
                float(min(ranks) == 1),
                float(max(ranks) <= 3),
                float(max(ranks) <= 5),
                float(1 / min(ranks)),
                int(got == truth),
                len(got),
                int(not got),
                2 * len(got & truth) / (len(got) + len(truth)),
            ]
            for tag in ("all", group, *set(info["stressors"])):
                rows[tag][method].append(values)
            line.append(values)
        layout[tuple(sorted(truth))].append(line)
    assert len(rows["single"]["joint"]) == 140 and len(rows["paired"]["joint"]) == 60
    out = {}
    for key, methods in rows.items():
        out[key] = {
            k: {"n": len(v), "means": np.mean(v, axis=0).round(6).tolist()}
            for k, v in methods.items()
        }
    panel = np.stack([np.mean(v, axis=0) for v in layout.values()])
    rng = np.random.default_rng(7284)
    ci = {}
    for i, k in enumerate(list(rows["all"])[:-1]):
        delta = panel[:, -1] - panel[:, i]
        ci[k] = (
            np.quantile(
                delta[rng.integers(len(panel), size=(3000, len(panel)))].mean(axis=1),
                [0.025, 0.975],
                axis=0,
            )
            .round(6)
            .tolist()
        )
    return {
        "archive_sha256": SHA,
        "revision": REV,
        "roster_sha256": hashlib.sha256(
            (CACHE / "roster.json").read_bytes()
        ).hexdigest(),
        "predictions_sha256": digest.hexdigest(),
        "score_cpu_s": cpu,
        "columns": [
            "any_top1",
            "all_top3",
            "all_top5",
            "first_MRR",
            "exact",
            "size",
            "empty",
            "set_F1",
        ],
        "healthy_columns": ["correct_empty", "size"],
        "layouts": len(layout),
        "joint_minus_reference_ci95": ci,
        "results": out,
    }


if __name__ == "__main__":
    (DOC / "hotel.json").write_text(
        json.dumps(evaluate(), sort_keys=True, indent=2) + "\n"
    )
