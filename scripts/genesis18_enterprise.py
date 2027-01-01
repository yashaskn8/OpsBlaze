"""OpenRCA one-way transfer with fixed historical candidates, verified raw windows and labels."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import pickle
import re
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pyarrow.csv as arrow_csv
from threadpoolctl import threadpool_limits

from scripts.genesis13_enterprise import HISTORY, file_hash, pinned_json, seconds
from scripts.genesis18_enterprise_rcaeval import OUT, fit_tree, summary

OLD = Path(".venv/g12/openrca")
RAW = Path(".venv/g13/enterprise_data")
PIN = "4d05a657772207055f1f78c9763c840b70cf8f771ca794699f589ebb4c283cb1"


class _Snapshot(pickle.Unpickler):
    """Only permit the ndarray constructors present in the byte-pinned local artifact."""

    def find_class(self, module, name):
        if (module, name) not in {
            ("numpy._core.multiarray", "_reconstruct"),
            ("numpy", "ndarray"),
            ("numpy", "dtype"),
        }:
            raise ValueError("unknown cached object")
        return super().find_class(module, name)


def family(reason):
    for group, words in (
        ("compute", "cpu"),
        ("network", "network"),
        ("storage", "disk"),
        ("memory", "memory|heap"),
        ("database", r"^db "),
    ):
        if re.search(words, reason, re.IGNORECASE):
            return group
    raise ValueError("unclassified mechanism")


def load():
    path = Path(os.environ["LOCALAPPDATA"]) / "OpsBlazeCache/openrca/openrca_inv9.pkl"
    if path.stat().st_size != 17151726:
        raise ValueError("unexpected historical cache size")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != PIN:
        raise ValueError("historical cache checksum mismatch")
    cache = _Snapshot(io.BytesIO(data)).load()
    old = pinned_json(
        HISTORY, "7cd7c7b62c2f26db9c1b9dce9fba36b3a6834adb348ac866451e1df246a5104d"
    )["provenance"]["files"]
    files = {k: (OLD / k, v) for k, v in old.items()}
    for name, digest in [
        (
            "manifest",
            "bdb75545d23318a6e1d769ffaa3ed31126dfc925d2d902234cd3a68f3035cce8",
        ),
        (
            "subsequent",
            "0713847b73818e36868eee3b23c351230c74579edf0f36d7fafcb1b5f8d08d61",
        ),
    ]:
        meta = pinned_json(RAW / f"{name}.json", digest)
        files.update(
            {k: (RAW / k, v["parts"]["0"]) for k, v in meta.items() if "/metric/" in k}
        )
    domains = {}
    for domain, count in (("Bank", 136), ("Telecom", 51)):
        days, rows = cache[domain]
        record, digest = files[domain + "/record.csv"]
        if file_hash(record) != digest or len(rows) != count:
            raise ValueError("invalid source labels")
        with record.open(encoding="utf8") as fh:
            dataset = list(csv.DictReader(fh))

        def day(rec):
            return datetime.fromtimestamp(
                seconds(rec["timestamp"]) + 28800, tz=UTC
            ).strftime("%Y_%m_%d")

        for row, rec in zip(rows, sorted(dataset, key=day), strict=True):
            if day(rec) != row["day"] or row["label"] != rec["component"].strip():
                raise ValueError("historical roster alignment failed")
            row.update(
                time=seconds(rec["timestamp"]),
                family=family(rec["reason"]),
                level=rec["level"],
            )
        for date in days:
            series = {}
            for rel, (path, digest) in files.items():
                if not rel.startswith(f"{domain}/telemetry/{date}/metric/"):
                    continue
                if file_hash(path) != digest:
                    raise ValueError("metric digest mismatch")
                read_series(path, series)
            for row in rows:
                if row["day"] != date:
                    continue
                t = row["time"]
                windows = {}
                for key, (stamps, values) in series.items():
                    a, b = np.searchsorted(stamps, [t - 1800, t])
                    c = stamps.searchsorted(t + 600, side="right")
                    if b - a >= 5 and c - b >= 2:
                        windows[key] = (values[a:b], values[b:c])
                sig = signatures(windows, sorted(row["inv"]))
                row["anon"] = {s: v[0] for s, v in sig.items()}
                row["unsupported"] = len(set(row["inv"]) - {s for s, _ in windows})
                row["physics"] = sorted(sig, key=lambda s: (-sig[s][1], s))
                row["pool"] = sorted(sig, key=lambda s: (-sig[s][2], s))
                row["flow"] = flow_contrast(windows, sorted(row["inv"]))
                row["operational"] = sorted(
                    row["flow"], key=lambda s: (-row["flow"][s], s)
                )
                row["combined"] = {
                    s: np.append(v, row["flow"][s]) for s, v in row["anon"].items()
                }
            print(domain, date, flush=True)
        domains[domain] = rows
    return domains


def read_series(path, series):
    table = arrow_csv.read_csv(
        path, read_options=arrow_csv.ReadOptions(use_threads=False)
    )
    if "timestamp" not in table.column_names:
        return  # Original scorer does not admit the service-name app table.

    def codes(name):
        vec = table[name].combine_chunks().dictionary_encode()
        return vec.indices.to_numpy(), vec.dictionary.to_pylist()

    id_col = "cmdb_id" if "cmdb_id" in table.column_names else "tc"
    sid, entities = codes(id_col)
    stamp = table["timestamp"].to_numpy().astype(float)
    stamp = np.where(stamp > 1e10, stamp / 1000.0, stamp).astype(np.int64)
    if id_col == "tc":
        blocks = [
            (np.zeros(len(stamp), int), [k], k) for k in ("rr", "sr", "cnt", "mrt")
        ]
    else:
        kid, kpis = codes("name" if "name" in table.column_names else "kpi_name")
        blocks = [(kid, kpis, "value")]
    for kid, kpis, column in blocks:
        key = sid * len(kpis) + kid
        values = table[column].to_numpy().astype(float)
        order = np.lexsort((stamp, key))
        indices = np.flatnonzero(np.diff(key[order])) + 1
        for block in np.split(order, indices):
            i = block[0]
            identity = (entities[sid[i]].strip(), kpis[kid[i]].strip())
            block = block[np.isfinite(values[block])]
            if identity in series:
                raise ValueError("duplicate cross-file time series")
            series[identity] = (stamp[block], values[block])


def signatures(windows, names):
    """Estimate signed onset, persistence and relative change without exposing sensor IDs to trees."""
    batches = defaultdict(list)
    for (s, k), (a, b) in windows.items():
        if s in names and len(a) >= 5 and len(b) >= 2:
            batches[len(a), len(b)].append((s, k, a, b))
    groups = defaultdict(list)
    for batch in batches.values():
        x, y = (np.asarray([r[i] for r in batch], float) for i in (2, 3))
        low, med, hi = np.quantile(x, [0.1, 0.5, 0.9], axis=1)
        tol = np.maximum.reduce(
            [
                np.median(abs(x - med[:, None]), axis=1) * 1.4826,
                0.03 * abs(med),
                np.full(len(x), 0.001),
            ]
        )
        start = np.median(y[:, : min(3, y.shape[1])], axis=1) - np.median(
            x[:, -3:], axis=1
        )
        peak = np.quantile(y, 0.9, axis=1) - med
        trough = med - np.quantile(y, 0.1, axis=1)
        direction = np.maximum(peak, trough)
        hold = np.mean(abs(y - med[:, None]) >= 3 * tol[:, None], axis=1)
        spread = np.std(y, axis=1)
        for i, (s, k, _, _) in enumerate(batch):
            groups[k].append(
                (
                    s,
                    [
                        tol[i],
                        abs(med[i]),
                        hi[i] - low[i],
                        peak[i],
                        trough[i],
                        direction[i],
                        start[i],
                        spread[i],
                        hold[i],
                    ],
                )
            )
    items = defaultdict(list)
    for k, group in groups.items():
        tol, level, width, up, down, size, onset, spread, hold = np.array(
            [v for _, v in group]
        ).T
        # Pool the *typical* resolution. A single noisy peer cannot set the floor for all replicas.
        floor = max(0.001, np.median(tol), 0.03 * np.median(level))
        scale = np.maximum(tol, floor)
        z = size / scale
        excess = np.maximum(0.0, z - (np.median(z) if len(group) >= 3 else 0))
        contrast = excess / (1 + np.median(z) if len(group) >= 3 else 1)
        x = np.stack(
            [
                z,
                excess,
                contrast,
                hold * contrast,
                abs(onset) / scale,
                spread / scale,
                np.maximum(up, 0) / scale,
                np.maximum(down, 0) / scale,
                size / (scale + width),
                abs(onset) / (scale + width),
            ],
            axis=1,
        )
        f = np.log1p(x)
        # Independent diagnostic readout using broad operational measurement semantics.
        # Distinguish capacity pressure, binary availability, connection collapse and IO wait.
        key = k.lower()
        signal = np.log1p(contrast) * np.sqrt(0.1 + hold)
        if "cpu" in key and re.search("used|util|idle|free|user|sys|load", key):
            change = down if re.search("idle|free", key) else up
            pressure = np.maximum(change, 0) / (1 + np.maximum(level * 0.1, tol))
            signal = np.maximum(
                signal,
                np.log1p(pressure) * 2 + np.minimum(np.maximum(change, 0) / 100, 1) * 4,
            )
        elif re.search(
            "connect|session|sess_|on_off|availability|status|ping|lock|login", key
        ):
            signal = np.maximum(signal, 1.7 * np.log1p(contrast))
        elif re.search("error|loss|drop|retrans|queue|blocked|iowait|disk_await", key):
            signal = np.maximum(signal, 1.3 * np.log1p(contrast))
        else:
            signal *= 0.45
        for i, (s, _) in enumerate(group):
            items[s].append((f[i], signal[i], contrast[i]))
    out = {}
    for s in names:
        rows = items[s]
        if rows:
            scores = np.array([r[0] for r in rows])
            vec = np.concatenate([scores.max(axis=0), np.quantile(scores, 0.9, axis=0)])
            out[s] = (vec, max(r[1] for r in rows), max(r[2] for r in rows))
        else:
            out[s] = (np.zeros(20), 0.0, 0.0)
    if names:
        matrix = np.stack([out[s][0] for s in names if items[s]] or [np.zeros(20)])
        med = np.median(matrix, axis=0)
        peak = np.maximum(1.0, matrix.max(axis=0))
        out = {
            s: (np.concatenate([v - med, v / peak]) if items[s] else np.zeros(40), a, b)
            for s, (v, a, b) in out.items()
        }
    return out


def split(rows, budget):
    if type(budget) is not int or budget < 0 or budget >= len(rows):
        raise ValueError("invalid prefix budget")
    ordered = sorted(rows, key=lambda r: r["time"])
    return ordered[:budget], ordered[budget:]


def eligible(rows, test):
    """Purge an entire reference interval plus the inclusive post-onset interval."""
    reference_start = min(r["time"] for r in test) - 1800
    return [r for r in rows if r["time"] + 600 < reference_start]


def rank(order, label):
    return order.index(label) + 1 if label in order else np.inf


def flow_contrast(windows, names):
    """Separate broad resource pressure from a session drain with reconnect demand.

    Use only measurements whose units admit a directional interpretation.
    No capacity or dependency is synthesized from the absence of a channel.
    """
    state = defaultdict(lambda: defaultdict(float))
    for (s, key), (x, y) in windows.items():
        k = key.lower()
        if s not in names or not re.search(
            "cpu|connect|login|sess|status|on_off|availab|ping|retrans|packet|queue", k
        ):
            continue
        before = float(np.median(x))
        lo, hi = np.quantile(y, [0.1, 0.9])
        up = max(0.0, hi - before)
        down = max(0.0, before - lo)
        sx = state[s]
        if "cpu" in k and re.search("util|used|usage|idle|free|user|system|sys", k):
            # Percentage-point changes have a physical scale even at zero variance.
            if re.search("idle|free", k):
                move, values = down, before - np.asarray(y)
            else:
                move, values = up, np.asarray(y) - before
            if 0 <= before <= 100 and np.max(y) <= 200:
                sx["cpu"] = max(
                    sx["cpu"],
                    min(1.0, move / 100) * np.sqrt(np.mean(values >= move / 3)),
                )
        elif re.search("connect|sess", k) and before > 0:
            sx["drain"] = max(sx["drain"], min(1.0, down / before))
        elif "login" in k:
            sx["retry"] = max(
                sx["retry"], up / (1 + before + up) if before >= 0 else 0.0
            )
        elif re.search("on_off|availability|status", k) and before == 1 and lo == 0:
            sx["offline"] = 1.0
        elif re.search("ping|retrans|error.*packet|packet.*error|queue", k):
            sx["link"] = max(sx["link"], up / (5 + abs(before) + up))
    out = {}
    for s in names:
        sx = state[s]
        out[s] = max(
            sx["cpu"],
            sx["offline"],
            np.sqrt(sx["drain"] * sx["retry"]),
            0.25 * sx["link"],
        )
    return out


def fit_predict(train, test, key, *, support=False, audit_key=None):
    model = fit_tree([(r[key], r["label"]) for r in train], trees=100)
    if model is None:
        return [r["operational"] for r in test]
    data = [r[key][s] for r in test for s in sorted(r[key])]
    y = model.predict_proba(data)[:, 1] if data else np.empty(0)
    orders = []
    offset = 0
    for rec in test:
        names = sorted(rec[key])
        v = y[offset : offset + len(names)]
        offset += len(names)
        if support:
            # Exploratory follow-up. A weak physical effect cannot veto a source-only model.
            strength = np.array([rec["flow"][s] for s in names])
            v = np.maximum(v / max(1e-12, v.sum()), strength**2)
        if audit_key:
            rec[audit_key] = dict(zip(names, v.tolist(), strict=True))
        orders.append([names[i] for i in np.argsort(-v, kind="stable")])
    return orders


def results(rows, methods, baseline):
    answers = {
        k: [rank(order, r["label"]) for r, order in zip(rows, orders, strict=True)]
        for k, orders in methods.items()
    }
    base = np.array(answers[baseline]) == 1
    days = sorted({r["day"] for r in rows})
    dates = np.array([days.index(r["day"]) for r in rows])
    if len(days) > 1:
        rng = np.random.default_rng(18)
        samples = rng.integers(len(days), size=(1500, len(days)))
        sizes = np.bincount(dates)[samples].sum(axis=1)
    out = {}
    for key, values in answers.items():
        ok = np.array(values) == 1
        delta = ok.astype(float) - base
        ci = None
        if len(days) > 1:
            boot = np.bincount(dates, weights=delta)[samples].sum(axis=1) / sizes
            ci = np.quantile(boot, [0.025, 0.975]).round(4).tolist()
        out[key] = {
            **summary(values),
            "recovered": int(np.sum(delta > 0)),
            "lost": int(np.sum(delta < 0)),
            "paired_delta_fraction_date_ci": ci,
        }
    return out


def audit(group, key="flow"):
    scores = [(r[key], r["label"]) for r in group]
    tied = [
        (d, t)
        for d, t in scores
        if max(d.values(), default=0.0) <= 0
        or list(d.values()).count(max(d.values(), default=0.0)) > 1
    ]
    return {
        "n": len(group),
        "tied_or_zero": len(tied),
        "zero": int(sum(max(d.values(), default=0.0) == 0 for d, _ in scores)),
        "unique_correct": int(
            sum(
                d.get(t, 0.0) > 0
                and d[t] == max(d.values(), default=0.0)
                and list(d.values()).count(d[t]) == 1
                for d, t in scores
            )
        ),
    }


def evaluate(domains):
    report = {}
    for target, source in (("Telecom", "Bank"), ("Bank", "Telecom")):
        rows = domains[target]
        train = domains[source]
        methods = {
            k: [r[k] for r in rows]
            for k in ("z", "g10", "peer", "physics", "pool", "operational")
        }
        methods["invariant"] = fit_predict(train, rows, "inv", audit_key="invariant")
        methods["exploratory_union"] = fit_predict(
            train, rows, "inv", support=True, audit_key="exploratory_union"
        )
        methods["exploratory_joint_tree"] = fit_predict(
            train, rows, "combined", audit_key="exploratory_joint_tree"
        )
        methods["anonymous"] = fit_predict(train, rows, "anon", audit_key="anonymous")
        # Transductive unlabeled target correction. No future-label or real-time assumption.
        for pop in (train, rows):
            data = np.stack([v for r in pop for v in r["anon"].values()])
            low, mid, high = np.quantile(data, [0.1, 0.5, 0.9], axis=0)
            for r in pop:
                r["aligned"] = {
                    s: (v - mid) / np.maximum(0.01, high - low)
                    for s, v in r["anon"].items()
                }
        methods["unlabelled"] = fit_predict(
            train, rows, "aligned", audit_key="unlabelled"
        )
        cutoff = results(rows, methods, "peer")
        print(target, {k: v["top1"] for k, v in cutoff.items()}, flush=True)

        def subset(indices, rows=rows, methods=methods):
            return results(
                [rows[i] for i in indices],
                {k: [v[i] for i in indices] for k, v in methods.items()},
                "peer",
            )

        groups = {
            level: subset(
                [
                    i
                    for i, r in enumerate(rows)
                    if r["level"] == level and r["label"] in r["inv"]
                ]
            )
            for level in sorted({r["level"] for r in rows})
        }
        print(
            target,
            {k: {m: v["top1"] for m, v in part.items()} for k, part in groups.items()},
            flush=True,
        )
        budgets = {}
        for budget in (0, 1, 5, 10, 20, 50):
            prefix, test = split(rows, budget)
            predictions = {}
            for which, examples in (
                ("pooled", train + prefix),
                ("target_only", prefix),
            ):
                for kind in ("inv", "anon"):
                    predictions[which + "_" + kind] = fit_predict(examples, test, kind)
            predictions["operational"] = [r["operational"] for r in test]
            # Separate the frozen all-source experiment from calendar-time transfer.
            safe_target = eligible(prefix, test)
            safe_source = eligible(train, test)
            safe_orders = {}
            for kind in ("inv", "anon"):
                safe_orders["target_only_" + kind] = (
                    predictions["target_only_" + kind]
                    if len(safe_target) == len(prefix)
                    else fit_predict(safe_target, test, kind)
                )
                if not safe_source:
                    safe_orders["pooled_" + kind] = safe_orders["target_only_" + kind]
                elif len(safe_source) == len(train) and len(safe_target) == len(prefix):
                    safe_orders["pooled_" + kind] = predictions["pooled_" + kind]
                else:
                    safe_orders["pooled_" + kind] = fit_predict(
                        safe_source + safe_target, test, kind
                    )
            disjoint = [
                i
                for i, r in enumerate(test)
                if r["label"] not in {p["label"] for p in prefix}
            ]
            budgets[budget] = {
                "charged": budget,
                "usable": sum(r["label"] in r["inv"] for r in prefix),
                "test_missing": sum(r["label"] not in r["inv"] for r in test),
                "strict_calendar": {
                    "eligible_source": len(safe_source),
                    "eligible_target": len(safe_target),
                    "target_overlap": len(prefix) - len(safe_target),
                    "source_after_cutoff": len(train) - len(safe_source),
                    "metrics": results(test, safe_orders, "target_only_inv"),
                },
                "chronological": results(test, predictions, "target_only_inv"),
                "novel_target_root": results(
                    [test[i] for i in disjoint],
                    {k: [v[i] for i in disjoint] for k, v in predictions.items()},
                    "target_only_inv",
                ),
            }
        families = {}
        for mechanism in sorted({r["family"] for r in rows}):
            training = [r for r in train if r["family"] != mechanism]
            test = [r for r in rows if r["family"] == mechanism]
            families[mechanism] = results(
                test,
                {
                    "operational": [r["operational"] for r in test],
                    **{k: fit_predict(training, test, k) for k in ("inv", "anon")},
                },
                "inv",
            )
        paired = results(
            rows,
            {
                m: methods[m]
                for m in (
                    "operational",
                    "invariant",
                    "exploratory_union",
                    "exploratory_joint_tree",
                )
            },
            "invariant",
        )

        report[target] = {
            "zero_shot": cutoff,
            "observed_by_level": groups,
            "paired_source": paired,
            "raw_candidates_without_window": sum(r["unsupported"] for r in rows),
            "empty_candidate_sets": sum(not r["inv"] for r in rows),
            "tree_audits": {
                m: audit(rows, m)
                for m in (
                    "invariant",
                    "anonymous",
                    "unlabelled",
                    "exploratory_union",
                    "exploratory_joint_tree",
                )
            },
            "operational_audit": {
                "all": audit(rows),
                **{
                    level: audit(
                        [
                            r
                            for r in rows
                            if r["level"] == level and r["label"] in r["inv"]
                        ]
                    )
                    for level in groups
                },
            },
            "omitted_truth": sum(r["label"] not in r["inv"] for r in rows),
            "budgets": budgets,
            "family_excluded_from_source": families,
        }
    return report


if __name__ == "__main__":
    with threadpool_limits(1):
        start = time.perf_counter()
        domains = load()
        prep = time.perf_counter() - start
        report = evaluate(domains)
        output = {
            "exposure": "EXPOSED_REGRESSION_ONLY",
            "promotion_eligible": False,
            "cache_sha256": PIN,
            "domains": report,
            "preparation_seconds": round(prep, 3),
            "total_seconds": round(time.perf_counter() - start, 3),
        }
        (OUT / "enterprise_openrca.json").write_text(
            json.dumps(output, indent=2, sort_keys=True) + "\n", encoding="utf8"
        )
