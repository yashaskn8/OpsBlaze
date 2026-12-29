"""Synthetic OpenSearch audit. No service calls, raw captures or production inputs."""

import hashlib
import json
import random
import time
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from fractions import Fraction
from itertools import permutations, product
from pathlib import Path
from statistics import mean

DOCS = Path("docs/engineering/titan_genesis_iii")
THRESHOLD = Fraction(23, 25)


@dataclass
class Case:
    kind: str
    body: dict
    health: dict
    truth: tuple
    expected: tuple
    details: tuple


def cases(seed, repeats):
    """Truth precedes masking. Paired counterfactuals reuse two cold nodes."""
    rng = random.Random(seed)
    for _ in range(repeats):
        cold = [
            (rng.randrange(91), rng.randrange(90000), rng.randrange(5000))
            for _ in range(2)
        ]
        for peak, used in product((91, 92, 100), (91999, 92000, 99000)):
            full = cold + [(peak, used, rng.randrange(1, 5000))]
            for kind in (
                "both_counts",
                "stats_only",
                "health_only",
                "legacy_one",
                "no_counts",
                "hidden",
                "partial_visible",
                "conflict",
                "empty",
                "boolean_counter",
                "missing_heap",
                "missing_disk",
                "missing_docs",
                "invalid_heap",
                "invalid_disk",
                "invalid_docs",
                "malformed_node",
                "large_boundary",
            ):
                values = full[-1:] if kind == "legacy_one" else full
                total = 10**18 if kind == "large_boundary" else 100000
                hidden = {
                    "hidden": {2},
                    "partial_visible": {0},
                    "empty": {0, 1, 2},
                }.get(kind, set())
                body = {"nodes": {}}
                health = {}
                if kind not in ("legacy_one", "no_counts", "stats_only"):
                    health["number_of_nodes"] = 4 if kind == "conflict" else 3
                if kind not in ("legacy_one", "no_counts", "health_only"):
                    body["_nodes"] = {
                        "total": 3,
                        "successful": 3 - len(hidden),
                        "failed": False if kind == "boolean_counter" else len(hidden),
                    }
                verified = not hidden and kind not in (
                    "no_counts",
                    "conflict",
                    "boolean_counter",
                )
                heaps, disks, docs = [], [], []
                for i, (heap, parts, count) in enumerate(values):
                    if i in hidden:
                        continue
                    available = total * (100000 - parts) // 100000
                    if kind == "large_boundary" and i == 2 and parts == 91999:
                        available = total * 8 // 100 + 1
                    node = {
                        "jvm": {"mem": {"heap_used_percent": heap}},
                        "fs": {
                            "total": {
                                "total_in_bytes": total,
                                "available_in_bytes": available,
                            }
                        },
                        "indices": {"docs": {"count": count}},
                    }
                    body["nodes"][f"node-{i}"] = node
                    if i == 0 and kind == "malformed_node":
                        body["nodes"]["node-0"] = []
                        continue
                    if i == 2 and kind == "missing_heap":
                        del node["jvm"]
                    elif i == 0 and kind == "invalid_heap":
                        node["jvm"]["mem"]["heap_used_percent"] = "100"
                    else:
                        heaps.append(heap)
                    if i == 2 and kind == "missing_disk":
                        del node["fs"]
                    elif i == 0 and kind == "invalid_disk":
                        node["fs"]["total"]["available_in_bytes"] = False
                    else:
                        disks.append(Fraction(total - available, total))
                    if i == 2 and kind == "missing_docs":
                        del node["indices"]
                    elif i == 0 and kind == "invalid_docs":
                        node["indices"]["docs"]["count"] = -1
                    else:
                        docs.append(count)
                hc, fc, dc = [
                    verified and len(x) == len(values) for x in (heaps, disks, docs)
                ]
                high = max(heaps, default=-1) >= 92
                full_disk = max(disks, default=-1) >= THRESHOLD
                expected = (
                    high if hc or high else None,
                    full_disk if fc or full_disk else None,
                    sum(docs) if dc else None,
                )
                details = (
                    hc,
                    fc,
                    max(heaps) if hc or high else None,
                    round(float(max(disks)), 4) if fc or full_disk else None,
                )
                yield Case(
                    kind, body, health, (peak >= 92, used >= 92000), expected, details
                )


def incumbent(body, health):
    """Existing healthy-cluster decision path, including optional probe failure."""
    heap, disk, docs = None, None, 0
    try:
        node = next(iter(body["nodes"].values()), {})
        raw = ((node.get("jvm") or {}).get("mem") or {}).get("heap_used_percent")
        if raw is not None and 0 <= float(raw) <= 100:
            heap = float(raw)
        fs = (node.get("fs") or {}).get("total") or {}
        if "total_in_bytes" in fs and "available_in_bytes" in fs:
            total, available = int(fs["total_in_bytes"]), int(fs["available_in_bytes"])
            if total > 0 and 0 <= available <= total:
                disk = round(1 - available / total, 4)
        count = ((node.get("indices") or {}).get("docs") or {}).get("count")
        if count is not None:
            docs = int(count)
    except (TypeError, ValueError, AttributeError, OverflowError):
        pass
    return (heap or 0) >= 92, None if disk is None else disk >= 0.92, docs


def aggregate(body, health, method):
    nodes = body["nodes"]
    roster = bool(nodes) and (
        len(nodes) == 1 or "_nodes" in body or "number_of_nodes" in health
    )
    value = health.get("number_of_nodes", len(nodes))
    roster &= type(value) is int and value == len(nodes)
    if "_nodes" in body:
        status = body["_nodes"]
        roster &= all(type(v) is int for v in status.values()) and status == {
            "total": len(nodes),
            "successful": len(nodes),
            "failed": 0,
        }
    heaps, disks, docs = [], [], []
    for node in nodes.values():
        if not isinstance(node, dict):
            continue
        heap = node.get("jvm", {}).get("mem", {}).get("heap_used_percent")
        fs = node.get("fs", {}).get("total", {})
        total, avail = fs.get("total_in_bytes"), fs.get("available_in_bytes")
        count = node.get("indices", {}).get("docs", {}).get("count")
        if type(heap) is int and 0 <= heap <= 100:
            heaps.append(heap)
        if (
            type(total) is int
            and type(avail) is int
            and total > 0
            and 0 <= avail <= total
        ):
            disks.append(Fraction(total - avail, total))
        if type(count) is int and count >= 0:
            docs.append(count)

    def usable(values):
        return bool(values) and (
            method != "complete_max" or (roster and len(values) == len(nodes))
        )

    reduce = mean if method == "mean" else max
    return (
        reduce(heaps) >= 92 if usable(heaps) else None,
        reduce(disks) >= THRESHOLD if usable(disks) else None,
        sum(docs) if usable(docs) else None,
    )


def record(counts, actual, case):
    for i, metric in enumerate(("heap", "fs")):
        scores = counts[metric]
        high = case.truth[i]
        outcome = actual[i]
        if outcome is not None and type(outcome) is not bool:
            raise ValueError("invalid decision")
        scores["detections"] += int(high and outcome is True)
        scores["false_alerts"] += int(not high and outcome is True)
        scores["false_clears"] += int(high and outcome is False)
        scores["misses"] += int(high and outcome is not True)
        scores["unknown"] += int(outcome is None)
        scores["true_clears"] += int(not high and outcome is False)
        scores["observable_misses"] += int(
            case.expected[i] is True and outcome is not True
        )
        scores["unsupported_low"] += int(outcome is False and case.expected[i] is None)
        scores["evidence_errors"] += int(outcome is not case.expected[i])


def grade(methods, seed, repeats):
    output = {}
    for name, method in methods.items():
        errors = Counter()
        counts = {"heap": Counter(), "fs": Counter()}
        partial = {"heap": Counter(), "fs": Counter()}
        calls = orders = doc_errors = detail_errors = samples = elapsed = 0
        for case in cases(seed, repeats):
            samples += 1
            variants = set()
            for ordered in permutations(case.body["nodes"].items()):
                body = deepcopy({**case.body, "nodes": dict(ordered)})
                start = time.perf_counter_ns()
                result = method(body, case.health.copy())
                elapsed += time.perf_counter_ns() - start
                details_wrong = False
                if name == "candidate":
                    heap = result["jvm_heap_pct"]
                    details = (
                        result["heap_complete"],
                        result["fs_complete"],
                        heap,
                        result["fs_used_ratio"],
                    )
                    details_wrong = details != case.details or any(
                        type(x) is not bool for x in details[:2]
                    )
                    result = (
                        None if heap is None else heap >= 92,
                        result["fs_saturated"],
                        result["doc_count"],
                    )
                    variants.add((*result, *details))
                else:
                    variants.add(result)
                record(counts, result, case)
                if not all(case.details[:2]) or case.expected[2] is None:
                    record(partial, result, case)
                calls += 1
                wrong_count = result[2] != case.expected[2] or type(result[2]) not in (
                    int,
                    type(None),
                )
                doc_errors += wrong_count
                detail_errors += details_wrong
                errors[case.kind] += int(
                    wrong_count or details_wrong or result != case.expected
                )
            orders += int(len(variants) > 1)
        output[name] = {
            "calls": calls,
            "base_cases": samples,
            "all": counts,
            "incomplete_or_unverified": partial,
            "order_sensitive_cases": orders,
            "doc_errors": doc_errors,
            "candidate_detail_errors": detail_errors if name == "candidate" else None,
            "incorrect_calls_by_mask": errors,
            "passes": not sum(errors.values()) and not orders,
            "mean_kernel_us": elapsed / calls / 1000,
        }
    return output


def digest(path):
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def main():
    protocol = DOCS / "nodes_protocol.json"
    plan = json.loads(protocol.read_bytes())
    if (
        digest(Path(__file__)) != plan["grader_sha256"]
        or digest(Path("backend/opensearch_stats.py")) != plan["candidate_sha256"]
    ):
        raise ValueError("unregistered source")
    from backend.opensearch_stats import summarize

    methods = {
        "first": incumbent,
        "mean": lambda b, h: aggregate(b, h, "mean"),
        "max": lambda b, h: aggregate(b, h, "max"),
        "complete_max": lambda b, h: aggregate(b, h, "complete_max"),
        "candidate": summarize,
    }
    results = grade(methods, plan["seed"], plan["repeats"])
    print(
        json.dumps(
            {
                "protocol_sha256": digest(protocol),
                "results": results,
                "scope": "Synthetic snapshot contract only. Performance excludes parsing, I/O and event ingestion.",
                "production_accepted": False,
                "real_world_effect_authorized": False,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
