"""Windows offline OpenRCA evaluation. Only the grader reads component labels."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import time
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from scripts.genesis12_openrca_ingest import _ingest_csv_into_series
from scripts.genesis13_enterprise_acquire import DAYS, REV, ranges
from scripts.genesis13_enterprise_model import (
    fit_transfer,
    grade,
    infer,
    metric_evidence,
    relative_features,
    spans,
    transfer_order,
)

ERROR = re.compile(
    r"error|exception|failed|fatal|timeout|deadlock|refused|rollback|unreachable|dropped|denied|corrupt|panic|unavailable|exhausted|overload|out of memory",
    re.IGNORECASE,
)
HISTORY = Path("docs/engineering/genesis_xii/openrca_results.json")


def seconds(raw):
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("nonfinite timestamp")
    return value / 1000 if value > 10_000_000_000 else value


def file_hash(path):
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def pinned_json(path, digest):
    data = json.loads(path.read_text(encoding="utf-8"))
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    if hashlib.sha256(canonical).hexdigest() != digest:
        raise ValueError("metadata digest mismatch")
    return data


def chunks(cache, rel, meta):
    path = cache / rel
    names = None
    for start, end in ranges(meta["bytes"]):
        part = path.with_suffix(path.suffix + "." + str(start))
        if (
            part.stat().st_size != end - start + 1
            or file_hash(part) != meta["parts"][str(start)]
        ):
            raise ValueError("invalid archive sample")
        lines = part.read_bytes().splitlines()
        if not names:
            names = lines[0].decode().strip().split(",")
        # Blocks cut through CSV records. Drop both incomplete edges, then require the schema.
        yield csv.reader(line.decode("utf8", "replace") for line in lines[1:-1]), names


def collect(cache, rel, meta, times, events, edges):
    malformed = 0
    ordered = sorted((t, i) for i, t in enumerate(times))
    for rows, names in chunks(cache, rel, meta):
        buckets = defaultdict(list)
        trace = "trace_id" in names or "traceId" in names
        for row in rows:
            if len(row) != len(names):
                malformed += 1
                continue
            try:
                if "trace_id" in names:
                    raw, s, parent, span, tx, duration = row
                    failed = False
                elif "traceId" in names:
                    _, raw, duration, success, tx, span, parent, s, _, _ = row
                    failed = success.lower() == "false"
                else:
                    _, raw, s, _, message = row
                t = seconds(raw)
                if trace:
                    entry = (tx, s, span, parent, t * 1000, float(duration), failed)
            except (ValueError, OverflowError):
                malformed += 1
                continue
            left = bisect_left(ordered, (t - 600, -1))
            right = bisect_right(ordered, (t + 1800, len(times)))
            for t0, i in ordered[left:right]:
                phase = int(t >= t0)
                if trace:
                    buckets[i, phase].append(entry)
                else:
                    events[i][s, "log"][phase].append(int(bool(ERROR.search(message))))
        for (i, phase), batch in buckets.items():
            for s, duration, failed in spans(batch, edges[i]):
                events[i][s, "trace"][phase].append(math.log1p(duration))
                events[i][s, "failed"][phase].append(int(failed))
    return malformed


def supplement(evidence, events):
    for (service, kind), (x, y) in events.items():
        if service not in evidence or min(len(x), len(y)) < 5:
            continue
        if kind == "trace":
            spread = max(0.1, np.std(x))
            signal = max(0.0, (np.quantile(y, 0.95) - np.quantile(x, 0.95)) / spread)
        else:
            # Binomial contrast on observed records, never impute omitted byte ranges as silence.
            p = (sum(x) + 0.5) / (len(x) + 1)
            q = (sum(y) + 0.5) / (len(y) + 1)
            signal = max(
                0.0, (q - p) / math.sqrt(p * (1 - p) / len(x) + q * (1 - q) / len(y))
            )
        e = evidence[service]
        if kind == "log":
            e.log = signal
        else:
            e.trace = max(e.trace or 0.0, signal)


def score(evidence, edges, zscore, sustained):
    bare = {name: replace(e, log=None, trace=None) for name, e in evidence.items()}
    full = infer(evidence, edges)
    order = lambda d: sorted(d, key=lambda s: (-d[s], s))
    predictions = {
        "simple_zscore": order(zscore),
        "g10_sustained_shift": order(sustained),
        "peer_innovation": infer(bare, {})["order"],
        "multimodal_no_edges": infer(evidence, {})["order"],
        "multimodal": full["order"],
    }
    linked = sum(a in evidence and b in evidence for a, b in edges)
    stats = {
        "has_logs": int(not full["missing_log"]),
        "has_traces": int(not full["missing_trace"]),
        "has_edge": int(linked > 0),
        "conflict": int(full["conflict"]),
        "multi_hypothesis": int(len(full["roots"]) > 1),
        "empty_hypothesis": int(not full["roots"]),
    }
    return predictions, stats, full["roots"]


def day_predictions(metrics, cache, folder, times, files, manifest):
    events = [defaultdict(lambda: [[], []]) for _ in times]
    edges = [{} for _ in times]
    counts = Counter()
    for modality, name in (("trace", "trace_span.csv"), ("log", "log_service.csv")):
        rel = f"{folder}/{modality}/{name}"
        if rel in manifest:
            counts["malformed_" + modality] += collect(
                cache, rel, manifest[rel], times, events, edges
            )
        elif modality == "trace" or folder.startswith("Bank/"):
            raise ValueError("missing required sample")
    series = defaultdict(list)
    for rel, digest in files.items():
        if rel.startswith(folder + "/metric/"):
            path = (metrics if rel not in manifest else cache) / rel
            if file_hash(path) != digest:
                raise ValueError("historical data digest mismatch")
            _ingest_csv_into_series(path, series, min(times) - 1800, max(times) + 600)
    for pts in series.values():
        pts.sort()
    results = []
    for t0, event, graph in zip(times, events, edges, strict=True):
        windows = {}
        for key, pts in series.items():
            lo = bisect_left(pts, (t0 - 1800,))
            split = bisect_left(pts, (t0,))
            hi = bisect_right(pts, (t0 + 600, math.inf))
            if split - lo >= 5 and hi - split >= 2:
                windows[key] = (
                    [v for _, v in pts[lo:split]],
                    [v for _, v in pts[split:hi]],
                )
        features = {}
        services, z, g10 = metric_evidence(windows, features)
        supplement(services, event)
        predictions, stats, roots = score(services, graph, z, g10)
        counts.update(stats)
        results.append(
            (
                predictions,
                roots,
                relative_features(features, services, graph) if features else {},
            )
        )
    return results, counts


def summarize(results, truth, counts, baseline):
    methods = {
        key: grade([row[key] for row, _ in results], truth) for key in results[0][0]
    }
    exact = sum(
        set(roots) == {label} for (_, roots), label in zip(results, truth, strict=True)
    )
    paired = {}
    for method in methods:
        changes = Counter()
        for (row, _), label in zip(results, truth, strict=True):
            old = row[baseline][:1] == [label]
            new = row[method][:1] == [label]
            changes[
                "recovered"
                if new and not old
                else "lost"
                if old and not new
                else "same"
            ] += 1
        paired[method] = dict(changes)
    return {
        "methods": methods,
        "coverage": dict(counts),
        "exact_singleton": exact,
        "paired_baseline": baseline,
        "paired": paired,
    }


def evaluate(metrics, cache):
    started = time.monotonic()
    manifest = pinned_json(
        cache / "manifest.json",
        "bdb75545d23318a6e1d769ffaa3ed31126dfc925d2d902234cd3a68f3035cce8",
    )
    history = pinned_json(
        HISTORY, "7cd7c7b62c2f26db9c1b9dce9fba36b3a6834adb348ac866451e1df246a5104d"
    )
    files = history["provenance"]["files"].copy()
    for rel, item in manifest.items():
        if "/metric/" in rel:
            files[rel] = item["parts"]["0"]
    report = {
        "source_revision": REV,
        "exposure": "EXPOSED_REGRESSION_ONLY",
        "promotion_eligible": False,
        "manifest_sha256": file_hash(cache / "manifest.json"),
        "domains": {},
    }
    partitions = {}
    for domain, days in DAYS.items():
        record = domain + "/record.csv"
        if file_hash(metrics / record) != files[record]:
            raise ValueError("record checksum mismatch")
        with (metrics / record).open(encoding="utf8") as file:
            roster = list(csv.DictReader(file))
        matched = []
        counts = Counter()
        labels = []
        baseline = "simple_zscore" if domain == "Bank" else "g10_sustained_shift"
        for day in days:
            rows = [
                r
                for r in roster
                if datetime.fromtimestamp(
                    seconds(r["timestamp"]) + 28800, tz=UTC
                ).strftime("%Y_%m_%d")
                == day
            ]
            times = [seconds(row["timestamp"]) for row in rows]
            outcome, obs = day_predictions(
                metrics, cache, f"{domain}/telemetry/{day}", times, files, manifest
            )
            truth = [row["component"].strip() for row in rows]
            if day in days[3:]:
                suffix = "_day4" if day == days[3] else "_day5"
                partitions[domain + suffix] = (domain, outcome, truth, obs, baseline)
            else:
                matched.extend(outcome)
                counts.update(obs)
                labels.extend(truth)
            print(
                domain,
                day,
                len(outcome),
                round(time.monotonic() - started, 1),
                flush=True,
            )
        expected = history["domains"][domain]["cases"]
        for (row, _, _), label, reference in zip(
            matched, labels, expected, strict=True
        ):
            for method in ("simple_zscore", "g10_sustained_shift"):
                order = row[method]
                ref = reference["modes"][method]
                if (len(order), order.index(label) + 1 if label in order else None) != (
                    ref["n_cands"],
                    ref["rank"],
                ):
                    raise ValueError("comparator or roster mismatch")
        partitions[domain] = (domain, matched, labels, counts, baseline)
    for target, source in (("Bank", "Telecom"), ("Telecom", "Bank")):
        _, train, source_truth, _, _ = partitions[source]
        model = fit_transfer(
            [
                (features, label)
                for (_, _, features), label in zip(train, source_truth, strict=True)
            ]
        )
        for name, (domain, population, labels, counts, baseline) in partitions.items():
            if domain != target:
                continue
            assessed = []
            for predictions, roots, features in population:
                predictions["cross_domain"] = transfer_order(model, features)
                assessed.append((predictions, roots))
            report["domains"][name] = summarize(assessed, labels, counts, baseline)
    report["seconds"] = round(time.monotonic() - started, 2)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--metrics", type=Path, default=Path(".venv/g12/openrca"))
    parser.add_argument("--cache", type=Path, default=Path(".venv/g13/enterprise_data"))
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("docs/engineering/genesis_xiii/enterprise_openrca.json"),
    )
    args = parser.parse_args()
    result = evaluate(args.metrics, args.cache)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, sort_keys=True, indent=2) + "\n")
    print(json.dumps(result))
