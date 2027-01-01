"""Known-onset, exposed diagnostic. The original frozen ranks remain comparators."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from backend.investigator.multimodal_rca import (
    fuse_modalities_adaptive,
    merge_span_summaries,
    score_trace_decomposition,
)
from scripts.omega3_nezha_observations import CACHE
from scripts.titan_hardening_nezha_eval import (
    _load_day_metrics,
    _norm_svc,
    _parse_time_col,
    _robust_shift_features,
    _tie_aware_score,
)
from scripts.titan_omega2_nezha_edge_rtt import _rank_top
from scripts.titan_omega_nezha_multimodal import _score_log_diff

LAB = Path(".venv/o3")


def _contrast(a, b, n, m):
    """One-sided square-root binomial deviance for a change in conditional rate."""
    if min(n, m) == 0 or a * m <= b * n:
        return 0.0
    p = (a + b) / (n + m)
    return math.sqrt(
        max(
            0.0,
            2
            * sum(
                x * math.log(x / e)
                for x, e in ((a, n * p), (n - a, n * (1 - p)), (b, m * p), (m - b, m * (1 - p)))
                if x
            ),
        )
    )


def _origin(ref, inc):
    scores = defaultdict(float)
    for svc, key, op in inc:
        if key == "error":
            # Local structured error vs remote exceptions and propagated log volume.
            total = [sum(c[svc, k, ""] for k in ("line", "exception", "error", "remote")) for c in (inc, ref)]
            scores[svc] = _contrast(inc[svc, key, op], ref[svc, key, op], *total)
    for (svc, key, op), calls in inc.items():
        if key == "calls" and calls >= 3 and ref[svc, key, op] >= 3:
            # Conditional child continuation, not just a drop in request volume.
            drop = _contrast(ref[svc, "continued", op], inc[svc, "continued", op], ref[svc, key, op], calls)
            if inc[svc, "duration", op] / calls < ref[svc, "duration", op] / ref[svc, key, op]:
                scores[svc] = max(scores[svc], drop)
    return sorted(((s, v) for s, v in scores.items() if v > 0), key=lambda x: (-x[1], x[0]))


def _latency_hypothesis(edge):
    jumps = edge["edge_hypotheses"]
    return bool(jumps and jumps[0]["rtt_delta_ms"] >= 50)


def predict(ref, inc, edge, legacy):
    local = _origin(ref, inc)
    # A large shift on a matched edge is a latency hypothesis. Preserve a
    # competing self-time peak when it agrees with the legacy fusion.
    residual = _rank_top(edge["edge_rtt"])
    self_rank = legacy["trace_self_only"]
    old = legacy["adaptive_unsupervised"]
    if _latency_hypothesis(edge) and residual:
        if self_rank and old and self_rank[0][0] == old[0][0]:
            return old, local, residual
        return residual, local, residual
    if local and local[0][1] >= 3 and (len(local) == 1 or local[0][1] > local[1][1]):
        return local, local, residual
    return old, local, residual


def _legacy(windows):
    """Recreate the historical max-of-window tail ONLY for the frozen comparator."""
    out = merge_span_summaries(windows)
    for group, metric in (("svc", "self"), ("edges", "rtt")):
        for key, item in out[group].items():
            field = metric + "_p90"
            item[field] = max(w[group].get(key, {}).get(field, 0) for w in windows)
            item[metric + "_mean"] = round(item[metric + "_mean"] or 0, 2)
    return out


def _baseline(metrics, t0, log, edges, base, names):
    old = score_trace_decomposition(
        _legacy([edges[k]["summary"] for k in base]),
        _legacy([edges[k]["summary"] for k in names]),
        n_base_windows=len(base),
        n_inc_windows=len(names),
    )
    scores = {}
    for service, (ts, data, _) in metrics.items():
        _, score, count = _robust_shift_features(ts, data, t0)
        if count:
            scores[service] = score
    logs = _score_log_diff(
        [log[k.replace("_trace", "_log")] for k in base], [log[k.replace("_trace", "_log")] for k in names]
    )
    modalities = {
        "metrics": scores,
        "logs": logs,
        "trace_self": old["self_time"],
        "trace_edge_rtt": old["edge_rtt"],
        "trace_op_shift": old["op_shift"],
    }
    adaptive = fuse_modalities_adaptive(
        modalities,
        scale_floors={
            "metrics": 1.2,
            "logs": 0.35,
            "trace_self": 0.2,
            "trace_edge_rtt": 0.25,
            "trace_op_shift": 0.25,
        },
    )
    return {
        "adaptive_unsupervised": adaptive["ranked"],
        "logs_only": _rank_top(logs),
        "trace_self_only": _rank_top(old["self_time"]),
        "trace_edge_rtt_only": _rank_top(old["edge_rtt"]),
    }


def _corrected(name):
    file = LAB / "edges" / (name.replace("|", "-") + ".json")
    return json.loads(file.read_text(encoding="utf-8"))["summary"]


def replay_cases():
    logs = json.loads((CACHE / "nezha_multimodal_summaries.json").read_text(encoding="utf-8"))["logs"]
    edges = json.loads((CACHE / "nezha_edge_rtt_summaries.json").read_text())
    results, manifests = [], []
    audit = Counter()
    for path in sorted((CACHE / "nezha_rca").glob("*-fault_list.json")):
        day = path.name[:10]
        metrics, _ = _load_day_metrics(CACHE / "nezha_rca" / day)
        ref = Counter()
        entries = json.loads(path.read_text(encoding="utf-8"))
        for _, group in sorted(entries.items()):
            for event in group:
                t0 = _parse_time_col(event["inject_time"])
                times = [datetime.fromtimestamp(t0, UTC) + timedelta(minutes=j) for j in range(3)]
                inc = Counter()
                for dt in times:
                    for kind in ("trace", "log"):
                        name = dt.strftime("%Y-%m-%d-%H_%M") + f"_{kind}.csv.json"
                        record = json.loads((LAB / "minutes" / name).read_text(encoding="utf-8"))
                        manifests.append(record["sha256"])
                        for stamp, obs in record["observations"].items():
                            counts = ref if int(stamp) < t0 else inc
                            for s, k, op, n in obs:
                                counts[s, k, op] += n
                # Replay the historical trace comparison separately. Its first
                # minute is an exposed reference, never presumed healthy.
                names = [dt.strftime("%Y-%m-%d|%H_%M_trace.csv") for dt in times]
                historical = [
                    (times[0] - timedelta(minutes=j)).strftime("%Y-%m-%d|%H_%M_trace.csv") for j in (3, 2)
                ]
                base = [k for k in historical if k in edges]
                if not base:
                    audit["first_minute_fallback_all_cases"] += 1
                    base = [min(k for k in edges if k.startswith(day))]
                delta = score_trace_decomposition(
                    merge_span_summaries([edges[k]["summary"] for k in base]),
                    merge_span_summaries([edges[k]["summary"] for k in names]),
                    n_base_windows=len(base),
                    n_inc_windows=3,
                )
                case = _baseline(metrics, t0, logs, edges, base, names)
                corrected = score_trace_decomposition(
                    merge_span_summaries([_corrected(k) for k in base]),
                    merge_span_summaries([_corrected(k) for k in names]),
                    n_base_windows=len(base),
                    n_inc_windows=3,
                )
                rerank, _, fresh_edges = predict(ref, inc, corrected, case)
                # Post-hoc ablation. The legacy fusion already contains self-time.
                no_veto, _, selected_edges = predict(ref, inc, corrected, {**case, "trace_self_only": []})
                candidate, local, residual = predict(
                    ref, inc, delta, {key: case[key] for key in ("trace_self_only", "adaptive_unsupervised")}
                )
                # Answers become available only after every prediction for this window.
                gt = _norm_svc(event["inject_pod"])
                system = "online_boutique" if day.startswith("2022-") else "trainticket"
                if system == "trainticket" and event["inject_type"] == "exception":
                    audit["cases"] += 1
                    for name in ("error", "exception", "remote"):
                        audit["expected_service_with_" + name] += int(inc[gt, name, ""] > 0)
                        audit["another_service_with_" + name] += int(
                            any(k == name and s != gt and n for (s, k, _), n in inc.items())
                        )
                results.append(
                    {
                        **case,
                        "system": system,
                        "gt_svc": gt,
                        "fault_type": event["inject_type"],
                        "candidate": candidate,
                        "origin": local,
                        "residual": residual,
                        "corrected_candidate": rerank,
                        "corrected_edge": fresh_edges,
                        "posthoc_no_self_veto": no_veto,
                        "latency_selected": bool(selected_edges) and _latency_hypothesis(corrected),
                    }
                )
    assert len(results) == 101
    return results, manifests, audit


def main():
    results, manifests, audit = replay_cases()
    summary = {}
    for sys in ("all", "online_boutique", "trainticket"):
        subset = [c for c in results if sys == "all" or c["system"] == sys]
        summary[sys] = {
            k: _tie_aware_score(subset, k)
            for k in (
                "adaptive_unsupervised",
                "logs_only",
                "trace_edge_rtt_only",
                "residual",
                "origin",
                "candidate",
                "corrected_edge",
                "corrected_candidate",
                "posthoc_no_self_veto",
            )
        }
        for key, scores in summary[sys].items():
            print(sys, key, scores["top1"], scores["by_fault_type_top1"])
    summary["first_minute_fallbacks"] = audit.pop("first_minute_fallback_all_cases")
    summary["exception_observations"] = dict(audit)
    for method in ("candidate", "corrected_candidate", "corrected_edge", "posthoc_no_self_veto"):
        pairs = Counter()
        for c in results:
            orig = c["adaptive_unsupervised"]
            new = c[method]
            win = bool(new) and new[0][0] == c["gt_svc"]
            baseline = bool(orig) and orig[0][0] == c["gt_svc"]
            pairs["wins"] += int(win and not baseline)
            pairs["losses"] += int(baseline and not win)
        summary[method + "_paired_top1"] = dict(pairs)
        summary[method + "_hash"] = hashlib.sha256(
            json.dumps([c[method] for c in results]).encode()
        ).hexdigest()
    summary["observation_hash"] = hashlib.sha256("".join(manifests).encode()).hexdigest()
    (LAB / "replay.json").write_text(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
