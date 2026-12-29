"""Offline adapter for the RCAEval 1.12.3 blind-task protocol.

Reads only exported task metadata and metrics; never reads labels or raw
answer-bearing dataset paths. Reports indicator ranks for official scoring.
"""
import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import stat
import time
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from statistics import median

from backend.evaluation.benchmark_runner import (
    MAX_BYTES,
    MAX_CASES,
    parse_json,
    read_pinned,
)
from backend.evaluation.rca_network_counters import network_evidence
from backend.evaluation.telemetry_benchmark import (
    MAX_SAMPLES,
    MetricScoreOverflow,
    finite,
    sustained_shift_indicator_score,
    temporal_scores,
)

MAX_INDICATORS = 2048
MAX_REQUEST_TRACE_BYTES = 256 * 1024 * 1024
MAX_REQUEST_TRACE_ROWS = 1_000_000
REQUEST_STATUS = re.compile(r"([0-9]{1,3})(?:\.0+)?")
# RCAEval uses Jaeger microseconds (or milliseconds) alongside legacy seconds.
REQUEST_CLOCKS = {"startTime": 1_000_000, "startTimeMillis": 1_000, "time": 1}
CASE_ID = re.compile(r"[a-z0-9-]{1,80}")
METRIC_CLOCK = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
MAX_EXACT_SECOND = 2 ** 53 - 1


def confined_file(root, relative):
    relative = Path(relative)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("task path outside blind view")
    # Refuse aliases through *any* path component, not merely a leaf symlink.
    # Locally exported blind cases have distinct literal directories.
    path = root
    for part in relative.parts:
        path = path / part
        try:
            info = path.lstat()
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise ValueError("missing task file") from exc
        if stat.S_ISLNK(info.st_mode) or (
            os.name == "nt" and info.st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
        ):
            raise ValueError("task path outside blind view")
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("task path outside blind view")
    if not path.is_file():
        raise ValueError("missing task file")
    return path


def read_bounded(path):
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("task file exceeds byte limit")
    return raw


def metric_columns(header):
    columns = {}
    for i, name in enumerate(header):
        if name in ("time", "time.1") or name.endswith("_latency-50"):
            continue
        normalized = name.removesuffix("-90") if name.endswith("_latency-90") else name
        if normalized in columns:
            raise ValueError("ambiguous indicator identity")
        columns[normalized] = i
    return columns


def _trace_prefix_rows(raw_traces):
    # A byte limit can cut a service ID in half. Only pass fully terminated
    # physical lines to the CSV parser; a quoted record can span several.
    boundary = max(raw_traces.rfind(b"\n"), raw_traces.rfind(b"\r"))
    stream = io.StringIO(raw_traces[:boundary + 1].decode("utf-8-sig"), newline="")
    reached_end = False

    def lines():
        nonlocal reached_end
        yield from stream
        reached_end = True

    try:
        yield from csv.reader(lines(), strict=True)
    except csv.Error:
        if not reached_end:
            raise
        # The cut fell inside a quoted record. Earlier records were complete.


def extract_service_dependencies_from_traces(
    raw_traces: bytes,
    candidate_services: list[str] | None = None,
    *,
    max_rows: int = 200000,
    trace_complete: bool = True,
) -> list[list[str]]:
    """Extract unique directed [caller, dependency] service edges from traces.csv."""
    if not raw_traces:
        return []
    reader = (csv.reader(io.StringIO(raw_traces.decode("utf-8-sig"), newline=""), strict=True)
              if trace_complete else _trace_prefix_rows(raw_traces))
    header = next(reader, None)
    if not header:
        return []
    if any(header.count(field) > 1 for field in ("traceID", "spanID", "parentSpanID", "serviceName")):
        raise csv.Error("ambiguous trace identity")
    try:
        trace_idx = header.index("traceID")
        span_idx = header.index("spanID")
        parent_idx = header.index("parentSpanID")
        svc_idx = header.index("serviceName")
    except ValueError:
        return []
    allowed = set(candidate_services) if candidate_services else None
    spans: dict[tuple[str, str], tuple[str, str] | None] = {}
    width = max(trace_idx, span_idx, parent_idx, svc_idx) + 1
    for count, row in enumerate(reader):
        if count >= max_rows:
            break
        if len(row) < width:
            continue
        trace, span, service, parent = (row[i].strip() for i in (trace_idx, span_idx, svc_idx, parent_idx))
        if not trace or not span or not service:
            continue
        key = (trace, span)
        observation = (service, parent)
        if key not in spans:
            spans[key] = observation
        elif spans[key] != observation:
            # Conflicting copies cannot corroborate either endpoint of an edge.
            spans[key] = None
    edges: set[tuple[str, str]] = set()
    for (trace, span), child in spans.items():
        if child is None:
            continue
        callee, parent_id = child
        if not parent_id or parent_id == span:
            continue
        # Never stitch a missing parent to another trace with the same span ID.
        parent = spans.get((trace, parent_id))
        if parent is None:
            continue
        caller, _ = parent
        if caller != callee and (allowed is None or (caller in allowed and callee in allowed)):
            edges.add((caller, callee))
    return [[caller, callee] for caller, callee in sorted(edges)]


def trace_request_summary(raw, services, *, request_window, max_rows=200000):
    """Compare failure fractions on the same validated caller/callee edge."""
    _, edges, covered, support = _read_request_bytes(raw, services, request_window, max_rows)
    return edges, covered, support


def _request_failed(raw_status: str) -> bool | None:
    # Integral CSV values are exact, not rounded; blanks are not successes.
    match = REQUEST_STATUS.fullmatch(raw_status)
    if match is None:
        return None
    code = int(match[1])
    if code == 0 or 200 <= code <= 299:
        return False
    if 1 <= code <= 16 or 400 <= code <= 599:
        return True
    return None


def _read_request_rows(reader, services, request_window, max_rows, diagnostics=None, *, latency=False):
    header = next(reader, [])
    base_fields = ("traceID", "spanID", "serviceName", "parentSpanID")
    # Without an operation column, older exports only support edge-level
    # comparison. When supplied, do not mix distinct request populations.
    by_operation = latency or "operationName" in header
    signal_fields = ("duration" if latency else "statusCode",)
    if by_operation:
        signal_fields += ("operationName",)
    clock = next((name for name in REQUEST_CLOCKS if name in header), None)
    if not services or clock is None or any(header.count(field) != 1 for field in (*base_fields, clock, *signal_fields)):
        return "unsupported_schema", [], 0, set()
    indices = [header.index(field) for field in (*base_fields, clock, *signal_fields)]
    scale = REQUEST_CLOCKS[clock]
    allowed = set(services)
    spans = {}
    for n, row in enumerate(reader):
        if n >= max_rows:
            if diagnostics is not None:
                diagnostics["budget_limit"] = "rows"
            return "over_budget", [], 0, set()
        if len(row) != len(header):
            return "invalid_csv", [], 0, set()
        trace, span, *value = (row[i].strip() for i in indices)
        if trace and span and value[0]:
            key = (trace, span)
            value = tuple(value)
            if key not in spans:
                spans[key] = value
            elif spans[key] != value:
                spans[key] = None
    start, onset, end = request_window
    totals = defaultdict(lambda: [[0, 0], [0, 0]])
    durations = defaultdict(lambda: ([], []))
    edges = set()
    linked_count = status_count = in_window_count = usable_count = 0
    blank_count = unsupported_count = 0
    for (trace, span), child in spans.items():
        if child is None:
            continue
        callee, parent_id, raw_time, raw_signal, *operation = child
        parent = spans.get((trace, parent_id))
        if parent_id == span or parent is None:
            continue
        caller = parent[0]
        if caller == callee or caller not in allowed or callee not in allowed:
            continue
        edge = (caller, callee)
        edges.add(edge)
        linked_count += 1
        try:
            stamp = float(raw_time) / scale
        except ValueError:
            stamp = math.nan
        in_window = start <= stamp <= end
        in_window_count += in_window
        if latency:
            if not in_window or not operation[0]:
                continue
            try:
                milliseconds = float(raw_signal) / 1000.0  # Jaeger exports microseconds.
            except ValueError:
                continue
            if not math.isfinite(milliseconds) or milliseconds <= 0:
                continue
            boundary = onset if stamp < onset else end
            if milliseconds / 1000.0 > boundary - stamp:
                continue
            durations[(*edge, operation[0])][stamp >= onset].append(milliseconds)
            usable_count += 1
            continue
        failed = _request_failed(raw_signal)
        status_count += failed is not None
        blank_count += not raw_signal
        unsupported_count += bool(raw_signal) and failed is None
        if failed is None or not in_window or (by_operation and not operation[0]):
            continue
        usable_count += 1
        operation_name = operation[0] if by_operation else None
        counts = totals[(*edge, operation_name)][stamp >= onset]
        counts[0] += 1
        counts[1] += failed
    covered_failure_edges = set()
    support = set()
    for (caller, callee, _), ((pre_n, pre_failed), (post_n, post_failed)) in totals.items():
        if min(pre_n, post_n) < 10:
            continue
        covered_failure_edges.add((caller, callee))
        before, after = pre_failed / pre_n, post_failed / post_n
        if post_failed >= 3 and after >= 2 * before and after - before >= 0.15:
            support.add(callee)
    covered = len(covered_failure_edges)
    for (_, callee, _), (pre, post) in durations.items():
        if min(len(pre), len(post)) < 10:
            continue
        covered += 1
        before, after = median(pre), median(post)
        noise = median(abs(value - before) for value in pre)
        if after - before >= max(5.0, 0.5 * before, 6.0 * noise):
            support.add(callee)
    if diagnostics is not None:
        diagnostics.update(
            linked_spans=linked_count, known_status_spans=status_count,
            in_window_spans=in_window_count, usable_spans=usable_count,
            blank_status_spans=blank_count, unsupported_status_spans=unsupported_count,
        )
    return "complete", [list(edge) for edge in sorted(edges)], covered, support


def _read_request_bytes(raw, services, window, max_rows, diagnostics=None, *, latency=False):
    """Apply the same CSV validation to complete in-memory and file exports."""
    try:
        reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        return _read_request_rows(reader, services, window, max_rows, diagnostics, latency=latency)
    except (UnicodeError, csv.Error):
        return "invalid_csv", [], 0, set()


class _TraceByteLimit(Exception):
    pass


class _RequestTraceStream(io.RawIOBase):
    """Hash and cap the actual stream consumed by the request CSV reader."""

    def __init__(self, stream, max_bytes):
        super().__init__()
        self.stream = stream
        self.remaining = max_bytes
        self.digest = hashlib.sha256()

    def readable(self):
        return True

    def readinto(self, buffer):
        view = memoryview(buffer)[:self.remaining + 1]
        size = self.stream.readinto(view)
        if size > self.remaining:
            raise _TraceByteLimit
        self.remaining -= size
        self.digest.update(view[:size])
        return size


def _read_full_request_trace(path, services, window, diagnostics, *, latency=False):
    """Read the full export without changing the legacy prefix dependency graph."""
    try:
        if path.stat().st_size > MAX_REQUEST_TRACE_BYTES:
            raise _TraceByteLimit
        with path.open("rb", buffering=0) as source:
            tracked = _RequestTraceStream(source, MAX_REQUEST_TRACE_BYTES)
            with io.TextIOWrapper(io.BufferedReader(tracked), encoding="utf-8-sig", newline="") as stream:
                result = _read_request_rows(
                    csv.reader(stream, strict=True), services, window, MAX_REQUEST_TRACE_ROWS,
                    diagnostics, latency=latency,
                )
            if result[0] == "complete":
                diagnostics["input_sha256"] = tracked.digest.hexdigest()
            return result
    except _TraceByteLimit:
        diagnostics["budget_limit"] = "bytes"
        return "over_budget", [], 0, set()
    except (UnicodeError, csv.Error):
        return "invalid_csv", [], 0, set()
    except OSError:
        return "unreadable", [], 0, set()


def _indicator_service(name: str, candidate_services: list[str] | None = None) -> str:
    if candidate_services:
        for svc in sorted(candidate_services, key=len, reverse=True):
            if name == svc or name.startswith(svc + "_"):
                return svc
    return name.rsplit("_", 1)[0] if "_" in name else name


def _metric_timestamp(raw: str) -> int:
    token = raw.strip()
    if len(token) > 64 or not METRIC_CLOCK.fullmatch(token):
        raise ValueError("invalid metric timestamp")
    try:
        stamp = Decimal(token)
        if -MAX_EXACT_SECOND <= stamp <= MAX_EXACT_SECOND and stamp == stamp.to_integral_value():
            return int(stamp)
    except InvalidOperation:
        pass
    raise ValueError("invalid metric timestamp")


class MetricClockGridError(ValueError):
    """A required fixed grid has no defensible clock coordinates."""

    def __init__(self, diagnostics):
        super().__init__("conflicting metric timestamp or incomplete analysis time grid")
        self.diagnostics = diagnostics


def _metric_clock_indices(header):
    # CSV exports may retain a redundant literal time header (or its standard
    # CSV-reader disambiguated alias). The first literal time is authoritative
    # only while observed and uncontradicted; never infer time from its alias.
    if len(header) > MAX_INDICATORS + 3:
        raise ValueError("invalid metrics header")
    primary = [i for i, name in enumerate(header) if name == "time"]
    aliases = [i for i, name in enumerate(header) if name == "time.1"]
    if not 1 <= len(primary) <= 2 or len(primary) + len(aliases) > 2:
        raise ValueError("invalid metrics header")
    return primary + aliases


def _metric_rows(reader, header, clock_indices, win_start, win_end, window_mode):
    redundant = len(clock_indices) == 2
    rows, seen = {}, set()
    diagnostics = {}
    if redundant:
        receipt = hashlib.sha256()
        counts = {
            "equal": 0, "primary_only": 0, "missing_primary": 0,
            "both_missing": 0, "conflict": 0,
        }
        quarantined = []
        required_grid_uncertain = False
    for index, row in enumerate(reader):
        if index >= MAX_SAMPLES or len(row) != len(header):
            raise ValueError("invalid or oversized metrics table")
        raw_time = row[clock_indices[0]]
        if not redundant:
            if window_mode == "standard" and not raw_time:
                continue
            stamp = _metric_timestamp(raw_time)
            admitted = True
        else:
            other_raw = row[clock_indices[1]]
            # Even if the other coordinate is absent or contradictory, reject
            # any observed malformed, fractional or nonfinite coordinate.
            stamp = _metric_timestamp(raw_time) if raw_time else None
            other = _metric_timestamp(other_raw) if other_raw else None
            if stamp is None:
                reason = "both_missing" if other is None else "missing_primary"
            elif other is None:
                reason = "primary_only"
            elif stamp == other:
                reason = "equal"
            else:
                reason = "conflict"
            counts[reason] += 1
            admitted = reason in ("equal", "primary_only")
            if not admitted:
                quarantined.append({"row": index + 1, "reason": reason})
                # Missing primary cannot be assigned to a window at all. A
                # contradictory coordinate on either side of the fixed grid
                # also cannot be used as evidence for grid completeness.
                if (stamp is None or win_start <= stamp <= win_end
                        or (other is not None and win_start <= other <= win_end)):
                    required_grid_uncertain = True
            in_window = stamp is not None and win_start <= stamp <= win_end
            receipt.update(f"{index + 1}:{reason}:{int(admitted and in_window)}\n".encode("ascii"))
        if stamp is not None:
            in_window = win_start <= stamp <= win_end
            # Quarantine is not permission to hide a duplicate measurement at
            # a known primary time. Legitimate unsorted rows remain sortable.
            if redundant or in_window:
                if stamp in seen:
                    raise ValueError("duplicate timestamp in metrics table")
                seen.add(stamp)
            if in_window and admitted:
                rows[stamp] = row
    if redundant:
        diagnostics = {
            "clock_columns": 2,
            "row_counts": counts,
            "admitted_window_rows": len(rows),
            "quarantined_rows": quarantined,
            "row_receipt_sha256": receipt.hexdigest(),
            "required_grid_uncertain": required_grid_uncertain,
        }
        if window_mode == "fixed" and required_grid_uncertain:
            raise MetricClockGridError(diagnostics)
    return rows, diagnostics


def rank_case(task, raw, policy, *, traces_raw: bytes | None = None, counter_view=None, trace_complete=True,
              request_trace_path=None):
    indicators = task["candidate_indicators"]
    if (not isinstance(indicators, list) or not 1 <= len(indicators) <= MAX_INDICATORS
            or any(not isinstance(name, str) or not name for name in indicators)
            or len(set(indicators)) != len(indicators)):
        raise ValueError("invalid candidate vocabulary")
    onset = task["inject_time"]
    strategy = policy.get("strategy", "temporal")
    window_mode = policy.get("window_mode", "fixed")
    standard = task["standard_window"]
    if type(onset) is not int or type(standard["start"]) is not int or type(standard["end"]) is not int:
        raise ValueError("invalid declared observation window")
    if window_mode == "standard":
        win_start, win_end = standard["start"], standard["end"]
        if not win_start < onset <= win_end or win_end - win_start + 1 > MAX_SAMPLES:
            raise ValueError("requested policy outside declared observation window")
    elif window_mode == "fixed":
        window, horizon = policy["window"], policy["horizon"]
        win_start, win_end = onset - window, onset + horizon - 1
        if win_start < standard["start"] or win_end > standard["end"]:
            raise ValueError("requested policy outside declared observation window")
    else:
        raise ValueError("unsupported window mode")

    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    header = next(reader)
    clock_indices = _metric_clock_indices(header)
    columns = metric_columns(header)
    if set(indicators) != set(columns):
        raise ValueError("metrics disagree with declared indicator vocabulary")
    rows, clock_diagnostics = _metric_rows(reader, header, clock_indices, win_start, win_end, window_mode)
    # A rejected coordinate must never compress elapsed time into an apparent
    # consecutive post-onset episode. This holds even for legacy standard-mode
    # policies without explicit gap awareness. Clean exports retain their
    # exact original scoring semantics.
    clock_gap_aware = window_mode == "standard" and bool(clock_diagnostics.get("quarantined_rows"))
    if clock_diagnostics:
        clock_diagnostics["forced_gap_aware"] = (
            window_mode == "standard" and clock_gap_aware
            and not (policy.get("respect_sample_gaps") or policy.get("directional_shift"))
        )
    clock_meta = {"metric_clock_diagnostics": clock_diagnostics} if clock_diagnostics else {}

    scores = {}
    onset_scores = {}
    onset_window = policy.get("onset_window", False)
    missing = 0
    if strategy == "temporal" and window_mode == "fixed":
        window, horizon = policy["window"], policy["horizon"]
        if set(rows) != set(range(onset - window, onset + horizon)):
            if clock_diagnostics:
                raise MetricClockGridError(clock_diagnostics)
            raise ValueError("incomplete analysis time grid")
        temporal_policy = {k: policy[k] for k in ("window", "horizon", "persistence", "threshold", "relative_floor", "floor")}
        for name in indicators:
            try:
                values = [float(rows[stamp][columns[name]])
                          for stamp in range(onset - window, onset + horizon)]
            except ValueError:
                missing += 1
                continue
            if not all(finite(value) for value in values):
                missing += 1
                continue
            try:
                scores.update(temporal_scores({name: values}, onset=window, **temporal_policy))
            except MetricScoreOverflow:
                missing += 1
        ranks = sorted(scores, key=lambda name: (-scores[name][0], scores[name][1], name))
        return ranks, {"unusable_indicators": missing, "candidate_indicators": len(indicators), **clock_meta}

    if strategy not in ("sustained_shift", "dependency_sustained_shift"):
        raise ValueError("unsupported ranking strategy")
    ordered_stamps = sorted(rows)
    if not ordered_stamps:
        if clock_diagnostics:
            raise MetricClockGridError(clock_diagnostics)
        raise ValueError("empty analysis window")
    if window_mode == "fixed" and set(rows) != set(range(win_start, win_end + 1)):
        if clock_diagnostics:
            raise MetricClockGridError(clock_diagnostics)
        raise ValueError("incomplete analysis time grid")
    min_pre = max(3, min(10, policy["window"] // 2))
    min_post = max(1, min(3, policy["horizon"]))
    shift_policy = {
        "persistence": policy.get("persistence", 5),
        "threshold": policy.get("threshold", 3.5),
        "relative_floor": policy.get("relative_floor", 0.05),
        "floor": policy.get("floor", 1e-6),
        "early_weight": policy.get("early_weight", 0.45),
        "early_horizon": policy.get("early_horizon", 60),
        "directional_shift": policy.get("directional_shift", False),
        "persistence_mask": policy.get("persistence_mask", False),
    }
    for name in indicators:
        col = columns[name]
        pre, post, post_offsets = [], [], []
        for stamp in ordered_stamps:
            raw_cell = rows[stamp][col]
            if not raw_cell:
                continue
            try:
                value = float(raw_cell)
            except ValueError:
                continue
            if not finite(value):
                continue
            if stamp < onset:
                pre.append(value)
            else:
                post.append(value)
                post_offsets.append(stamp - onset)
        if len(pre) < min_pre or len(post) < min_post:
            missing += 1
            continue
        offsets = post_offsets if (
            clock_gap_aware or policy.get("respect_sample_gaps") or shift_policy["directional_shift"]
        ) else None
        try:
            score = sustained_shift_indicator_score(pre, post, post_offsets=offsets, **shift_policy)
        except MetricScoreOverflow:
            # Unrepresentable values in one indicator must not discard other evidence.
            missing += 1
            continue
        if score[0] > 0.0:
            scores[name] = score
        if onset_window:
            early_count = sum(offset < policy["horizon"] for offset in post_offsets)
            if early_count >= shift_policy["persistence"]:
                try:
                    early_score = sustained_shift_indicator_score(
                        pre, post[:early_count], post_offsets=post_offsets[:early_count], **shift_policy,
                    )
                except MetricScoreOverflow:
                    continue
                if early_score[0] > 0.0:
                    onset_scores[name] = early_score

    edge_count = 0
    trace_csv_invalid = False
    if strategy == "dependency_sustained_shift" and scores:
        cand_svcs = task.get("candidate_services")
        try:
            edges = extract_service_dependencies_from_traces(
                traces_raw or b"", cand_svcs, trace_complete=trace_complete,
            )
        except (UnicodeError, csv.Error):
            # A failed optional parse cannot corroborate any dependency.
            edges = []
            trace_csv_invalid = True
        edge_count = len(edges)
        if edges:
            svc_best: dict[str, tuple[float, int]] = {}
            for name, (sc, fi) in scores.items():
                svc = _indicator_service(name, cand_svcs)
                prev = svc_best.get(svc)
                if prev is None or sc > prev[0] or (sc == prev[0] and fi < prev[1]):
                    svc_best[svc] = (sc, fi)
            peak_svc = max(sc for sc, _ in svc_best.values()) or 1.0
            callers: dict[str, set[str]] = {}
            callees: dict[str, set[str]] = {}
            for caller, callee in edges:
                callers.setdefault(callee, set()).add(caller)
                callees.setdefault(caller, set()).add(callee)
            dep_weight = float(policy.get("dep_weight", 0.35))
            boosted: dict[str, tuple[float, int]] = {}
            for name, (sc, fi) in scores.items():
                svc = _indicator_service(name, cand_svcs)
                _, svc_first = svc_best[svc]
                corroborations = [
                    (svc_best[c][0] / peak_svc) * (1.0 if svc_first <= svc_best[c][1] + 2 else 0.75)
                    for c in callers.get(svc, ())
                    if c in svc_best
                ]
                support = min(1.5, max(corroborations) + 0.2 * (len(corroborations) - 1)) if corroborations else 0.0
                explained = [
                    (svc_best[d][0] / peak_svc) * (1.0 if svc_best[d][1] <= svc_first + 2 else 0.5)
                    for d in callees.get(svc, ())
                    if d in svc_best
                ]
                penalty = 0.25 * dep_weight * max(explained) if explained else 0.0
                adj = max(1e-9, sc + (dep_weight * support - penalty) * peak_svc)
                boosted[name] = (adj, fi)
            scores = boosted

    usable_counter_pairs = 0
    counter_supported_services = set()
    counter_input_state = "missing"
    if counter_view is not None and policy.get("packet_counters"):
        candidate_services = task.get("candidate_services", [])
        try:
            usable_counter_pairs, supported = network_evidence(
                counter_view, candidate_services, onset=onset, start=win_start, end=win_end,
            )
        except ValueError:
            counter_input_state = "unusable"
        else:
            counter_input_state = "complete"
            for name, (score, first) in scores.items():
                service = _indicator_service(name, candidate_services)
                if service in supported:
                    counter_supported_services.add(service)
                    scores[name] = (score * 1.25, first)

    request_edges = 0
    applied_request_support = set()
    request_state = "missing"
    request_diagnostics = {}
    latency = policy.get("trace_latency", False)
    if policy.get("trace_failures") or latency:
        candidate_services = task.get("candidate_services", [])
        request_support = set()
        request_window = (win_start, onset, win_end)
        if trace_csv_invalid:
            request_state = "invalid_csv"
        elif request_trace_path is not None:
            request_state, _, request_edges, request_support = _read_full_request_trace(
                request_trace_path, candidate_services, request_window, request_diagnostics, latency=latency,
            )
        elif traces_raw is not None:
            request_state = "over_budget"
            if trace_complete:
                request_state, _, request_edges, request_support = _read_request_bytes(
                    traces_raw, candidate_services, request_window, MAX_REQUEST_TRACE_ROWS, request_diagnostics,
                    latency=latency,
                )
        for name, (score, first) in scores.items():
            service = _indicator_service(name, candidate_services)
            if service in request_support:
                applied_request_support.add(service)
                scores[name] = (score * 1.20, first)

    min_score = float(policy.get("min_score", 0.0))
    preferred = onset_scores or scores
    if preferred and min_score > 0.0 and max(sc for sc, _ in preferred.values()) < min_score:
        ranks = []
    else:
        ranks = sorted(onset_scores, key=lambda name: (-onset_scores[name][0], onset_scores[name][1], name))
        ranks.extend(sorted(
            scores.keys() - onset_scores.keys(),
            key=lambda name: (-scores[name][0], scores[name][1], name),
        ))
    top_margin = None
    if len(ranks) >= 2 and ranks[0] in preferred and ranks[1] in preferred:
        first, second = preferred[ranks[0]][0], preferred[ranks[1]][0]
        top_margin = round((first - second) / first, 4)
    meta = {
        "unusable_indicators": missing,
        "candidate_indicators": len(indicators),
        "top_margin": top_margin,
        **clock_meta,
    }
    if strategy == "dependency_sustained_shift":
        meta["trace_edges"] = edge_count
        if trace_csv_invalid:
            meta["trace_input_state"] = "invalid_csv"
    if onset_window:
        meta["onset_window_indicators"] = len(onset_scores)
    if policy.get("trace_failures") or latency:
        meta["trace_request_input_state"] = request_state
        meta["trace_request_diagnostics"] = request_diagnostics
        meta["trace_request_edges"] = request_edges
        meta["trace_request_supported_services"] = len(applied_request_support)
    if policy.get("packet_counters"):
        meta["counter_input_state"] = counter_input_state
        meta["usable_counter_pairs"] = usable_counter_pairs
        meta["counter_supported_services"] = len(counter_supported_services)
    return ranks, meta


def _check_task_depth(value, remaining=32):
    """Bound container depth consistently even when the JSON decoder accepts more."""
    if isinstance(value, (list, dict)):
        if not remaining:
            raise ValueError("task metadata exceeds JSON nesting limit")
        for child in value.values() if isinstance(value, dict) else value:
            _check_task_depth(child, remaining - 1)


def run(root, output, manifest_sha256, policy):
    strategy = policy.get("strategy", "temporal")
    window_mode = policy.get("window_mode", "fixed")
    # Bound dimensions before allocating the validation series.
    if (strategy not in ("temporal", "sustained_shift", "dependency_sustained_shift")
            or window_mode not in ("fixed", "standard")
            or type(policy["window"]) is not int or not 3 <= policy["window"] <= 256
            or type(policy["horizon"]) is not int or not 1 <= policy["horizon"] <= 256):
        raise ValueError("invalid ranking window or horizon")
    onset_window = policy.get("onset_window", False)
    if type(onset_window) is not bool or (onset_window and (
            strategy != "sustained_shift" or window_mode != "standard"
            or not policy.get("respect_sample_gaps") or policy.get("directional_shift")
            or not 1 <= policy["persistence"] <= policy["horizon"])):
        raise ValueError("onset window requires gap-aware standard sustained-shift scoring")
    persistence_mask = policy.get("persistence_mask", False)
    if type(persistence_mask) is not bool or (persistence_mask and (
            strategy != "sustained_shift" or window_mode != "standard"
            or not policy.get("respect_sample_gaps") or policy.get("directional_shift")
            or onset_window or policy.get("packet_counters"))):
        raise ValueError("persistence mask requires gap-aware standard sustained-shift scoring")
    packet_counters = policy.get("packet_counters", False)
    if type(packet_counters) is not bool or (packet_counters and (
            strategy != "sustained_shift" or window_mode != "standard" or onset_window
            or policy.get("directional_shift") or not policy.get("respect_sample_gaps"))):
        raise ValueError("packet counters require gap-aware standard sustained-shift scoring")
    trace_failures = policy.get("trace_failures", False)
    trace_latency = policy.get("trace_latency", False)
    if (type(trace_failures) is not bool or type(trace_latency) is not bool
            or (trace_failures and trace_latency)
            or ((trace_failures or trace_latency)
                and (strategy != "dependency_sustained_shift" or window_mode != "standard"))):
        raise ValueError("select one trace signal with standard dependency-based scoring")
    dep_weight = policy.get("dep_weight", 0.35)
    min_score = policy.get("min_score", 0.0)
    if not finite(dep_weight) or not 0.0 <= dep_weight <= 2.0 or not finite(min_score) or min_score < 0.0:
        raise ValueError("invalid dependency or abstention policy")
    # Validate the complete policy before any case is scored or output created.
    if strategy == "temporal":
        if window_mode != "fixed" or policy.get("directional_shift"):
            raise ValueError("temporal strategy requires fixed window mode without directional shift")
        temporal_policy = {k: policy[k] for k in ("window", "horizon", "persistence", "threshold", "relative_floor", "floor")}
        temporal_scores({"validation": [1.] * (policy["window"] + policy["horizon"])},
                        onset=policy["window"], **temporal_policy)
    else:
        sustained_shift_indicator_score(
            [1.] * 10, [2.] * 5,
            persistence=policy["persistence"], threshold=policy["threshold"],
            relative_floor=policy["relative_floor"], floor=policy["floor"],
            early_weight=policy.get("early_weight", 0.45),
            early_horizon=policy.get("early_horizon", 60),
            directional_shift=policy.get("directional_shift", False),
        )
    root = Path(root).resolve()
    manifest = parse_json(read_pinned(confined_file(root, "manifest.json"), manifest_sha256))
    ids = manifest["case_ids"]
    if (manifest["schema_version"] != 1 or not isinstance(ids, list)
            or not 1 <= len(ids) <= MAX_CASES
            or any(not isinstance(cid, str) or not CASE_ID.fullmatch(cid) for cid in ids)
            or len(set(ids)) != len(ids) or manifest["n_cases"] != len(ids)):
        raise ValueError("invalid blind task manifest")
    model_name = (
        "opsblaze-temporal" if strategy == "temporal"
        else ("opsblaze-dep-sustained-shift" if strategy == "dependency_sustained_shift" else "opsblaze-sustained-shift")
    )
    if policy.get("directional_shift"):
        model_name += "-directional"
    if onset_window:
        model_name += "-onset-window"
    if persistence_mask:
        model_name += "-persistence-mask"
    if packet_counters:
        model_name += "-packet-counters"
    if trace_failures:
        model_name += "-trace-failures"
    if trace_latency:
        model_name += "-trace-latency"
    with Path(output).open("x", encoding="utf-8", newline="\n") as stream:
        for cid in ids:
            started = time.perf_counter()
            evidence = {"manifest_sha256": manifest_sha256, "policy": policy}
            try:
                task_bytes = read_bounded(confined_file(root, f"cases/{cid}/task.json"))
                try:
                    task = parse_json(task_bytes)
                except RecursionError as exc:
                    raise ValueError("task metadata exceeds JSON nesting limit") from exc
                _check_task_depth(task)
                if (task["schema_version"] != 1 or task["case_id"] != cid
                        or task["dataset"] != manifest["dataset"] or task["files"]["metrics"] != "metrics.csv"):
                    raise ValueError("case metadata mismatch")
                raw = read_bounded(confined_file(root, f"cases/{cid}/metrics.csv"))
                evidence["metrics_sha256"] = hashlib.sha256(raw).hexdigest()
                traces_raw = None
                trace_complete = True
                traces_path = None
                trace_unusable = False
                if strategy == "dependency_sustained_shift" and "traces" in task["files"]:
                    try:
                        traces_rel = task["files"]["traces"]
                        if traces_rel != "traces.csv":
                            raise ValueError("invalid trace source")
                        path = confined_file(root, f"cases/{cid}/{traces_rel}")
                        with path.open("rb") as tf:
                            prefix = tf.read(MAX_BYTES + 1)
                    except (OSError, ValueError, TypeError):
                        trace_unusable = True
                    else:
                        traces_path = path
                        trace_complete = len(prefix) <= MAX_BYTES
                        traces_raw = prefix[:MAX_BYTES]
                        evidence["trace_input_sha256"] = hashlib.sha256(traces_raw).hexdigest()
                        evidence["trace_input_complete"] = trace_complete
                counter_view = None
                counter_unreadable = False
                if "network_counters" in task["files"]:
                    try:
                        if task["files"]["network_counters"] != "network_counters.json":
                            raise ValueError("invalid packet-counter source")
                        counter_raw = read_bounded(confined_file(root, f"cases/{cid}/network_counters.json"))
                        evidence["network_counters_sha256"] = hashlib.sha256(counter_raw).hexdigest()
                        if packet_counters:
                            counter_view = parse_json(counter_raw)
                            if counter_view is None:
                                counter_unreadable = True
                    except (OSError, ValueError, RecursionError):
                        counter_unreadable = True
                ranks, coverage = rank_case(
                    task, raw, policy, traces_raw=traces_raw, counter_view=counter_view,
                    trace_complete=trace_complete, request_trace_path=traces_path,
                )
                evidence.update(coverage)
                if trace_unusable:
                    evidence["trace_input_state"] = "unusable"
                    if trace_failures or trace_latency:
                        evidence["trace_request_input_state"] = "unusable"
                if packet_counters and counter_unreadable:
                    evidence["counter_input_state"] = "unusable"
            except MetricClockGridError as exc:
                ranks = []
                evidence["metric_clock_diagnostics"] = exc.diagnostics
                evidence["state"] = "UNUSABLE_CASE"
            except (OSError, ValueError, TypeError, KeyError, IndexError, StopIteration, OverflowError, csv.Error):
                ranks = []
                evidence["state"] = "UNUSABLE_CASE"
            else:
                evidence["state"] = "RANKED" if ranks else "ABSTAINED"
            line = {"case_id": cid, "ranks": ranks, "model": model_name,
                    "reasoning": json.dumps(evidence, sort_keys=True, allow_nan=False),
                    "usage": {"wall_time_s": time.perf_counter() - started}}
            stream.write(json.dumps(line, allow_nan=False) + "\n")
            stream.flush()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks", required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--strategy", choices=("temporal", "sustained_shift", "dependency_sustained_shift"), default="temporal")
    parser.add_argument("--window-mode", choices=("fixed", "standard"), default="fixed")
    for name in ("window", "horizon", "persistence"):
        parser.add_argument("--" + name, type=int, required=True)
    for name in ("threshold", "relative-floor", "floor"):
        parser.add_argument("--" + name, type=float, required=True)
    parser.add_argument("--respect-sample-gaps", action="store_true",
                        help="candidate: require consecutive one-second observations for sustained shifts")
    parser.add_argument("--directional-shift", action="store_true",
                        help="require consecutive deviations on one side of the baseline")
    parser.add_argument("--onset-window", action="store_true",
                        help="rank sustained evidence in the declared onset horizon before later changes")
    parser.add_argument("--persistence-mask", action="store_true")
    parser.add_argument("--packet-counters", action="store_true",
                        help="corroborate anomalous services with measured packet-drop fractions")
    trace_group = parser.add_mutually_exclusive_group()
    trace_group.add_argument("--trace-failures", action="store_true")
    trace_group.add_argument("--trace-latency", action="store_true")
    parser.add_argument("--early-weight", type=float, default=0.45)
    parser.add_argument("--early-horizon", type=int, default=60)
    parser.add_argument("--dep-weight", type=float, default=0.35)
    parser.add_argument("--min-score", type=float, default=0.0)
    args = parser.parse_args()
    policy = {key: getattr(args, key) for key in
              ("window", "horizon", "persistence", "threshold", "relative_floor", "floor")}
    if args.strategy != "temporal" or args.window_mode != "fixed":
        policy.update(
            strategy=args.strategy, window_mode=args.window_mode,
            early_weight=args.early_weight, early_horizon=args.early_horizon,
        )
    if args.respect_sample_gaps:
        if args.strategy == "temporal":
            parser.error("--respect-sample-gaps requires a sustained-shift strategy")
        policy["respect_sample_gaps"] = True
    if args.directional_shift:
        if args.strategy == "temporal":
            parser.error("--directional-shift requires a sustained-shift strategy")
        policy["directional_shift"] = True
    if args.onset_window:
        policy["onset_window"] = True
    if args.persistence_mask:
        policy["persistence_mask"] = True
    if args.packet_counters:
        policy["packet_counters"] = True
    if args.trace_failures:
        policy["trace_failures"] = True
    if args.trace_latency:
        policy["trace_latency"] = True
    if args.strategy == "dependency_sustained_shift" or args.min_score > 0.0:
        policy.update(dep_weight=args.dep_weight, min_score=args.min_score)
    run(args.tasks, args.output, args.manifest_sha256, policy)


if __name__ == "__main__":
    main()
