"""Research-only observer for the owner-controlled fixture.

A checked local instrumentation contract, not a production trace parser; a
digest identifies supplied evidence, not source authenticity. No causal
certificates. Uses native interval union and compares native ranking separately.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from itertools import pairwise
from typing import Any

from bench_env import SOURCE

from backend.investigator.multimodal_fusion import (
    TraceSpanInterval,
    interval_union_self_durations,
)
from backend.investigator.multimodal_rca import (
    SpanSample,
    fuse_modalities_adaptive,
    score_trace_decomposition,
    summarize_spans,
)

CLOCK = "same-process-monotonic-perf_counter_ns"
MAX_CALLS = 256
MAX_NS = 5_000_000_000


@dataclass(frozen=True)
class FixtureTopology:
    """Explicit owner-controlled synchronous bounded star, not discovered topology."""

    root: str
    children: tuple[str, ...]
    layout: str
    status_contract: str = "http_502_for_any_child_5xx"

    def __post_init__(self):
        if type(self.children) is not tuple or not 1 <= len(self.children) <= 7:
            raise ValueError("1-7 explicitly specified direct child services required")
        names = (self.root, *self.children)
        if (
            any(
                type(n) is not str
                or n == "root"
                or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", n)
                for n in names
            )
            or len(set(names)) != len(names)
            or self.layout not in ("serial", "parallel")
            or self.status_contract != "http_502_for_any_child_5xx"
        ):
            raise ValueError("invalid or unsupported owner-approved topology")


def _quantile(samples: list[float], q: float) -> float:
    vals = sorted(samples)
    pos = (len(vals) - 1) * q
    i = int(pos)
    return vals[i] + (vals[min(i + 1, len(vals) - 1)] - vals[i]) * (pos - i)


def _identity(records: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            records, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def _parse(
    records: Any,
    *,
    expected_calls: int,
    topology: FixtureTopology,
    clock_scope: str,
    trusted_local_fixture: bool,
) -> tuple[list[TraceSpanInterval], list[SpanSample], dict[str, int], str]:
    if trusted_local_fixture is not True or clock_scope != CLOCK:
        raise ValueError("same-clock owner-controlled fixture admission required")
    if type(expected_calls) is not int or not 2 <= expected_calls <= MAX_CALLS:
        raise ValueError("invalid independent expected request count")
    if not isinstance(topology, FixtureTopology):
        raise TypeError("explicit approved fixture topology required")
    ROOT, CHILDREN, layout = topology.root, topology.children, topology.layout
    SERVICES = (ROOT, *CHILDREN)
    if type(records) is not list or len(records) != expected_calls:
        raise ValueError("incomplete expected request population")
    # First validate fields and exact declared topology, never parse unknown kinds.
    parse_spans = []
    native = []
    errors = {k: 0 for k in SERVICES}
    previous_end = 0
    for index, row in enumerate(records):
        if not isinstance(row, dict) or row.get("service") != ROOT:
            raise ValueError("missing root span")
        body = row.get("body")
        if not isinstance(body, dict):
            raise TypeError("missing root response")
        children = body.get("children")
        if (
            type(children) is not list
            or len(children) != len(CHILDREN)
            or any(not isinstance(c, dict) for c in children)
        ):
            raise ValueError("incomplete expected child calls")
        # Parallel exporters may serialize siblings in completion order. Index
        # by explicit span identity, not array position. Serial order remains
        # part of the declared execution contract.
        if layout == "parallel":
            by_service = {child.get("service"): child for child in children}
            if set(by_service) != set(CHILDREN):
                raise ValueError("wrong or duplicate parallel child identity")
            children = [by_service[name] for name in CHILDREN]
        elif tuple(c.get("service") for c in children) != CHILDREN:
            raise ValueError("wrong, duplicate or reordered serial child identity")
        stamps = []
        trace_id = f"fixture-{index}"
        for r in [row, *children]:
            start, end, status = (
                r.get("span_start_ns"),
                r.get("span_end_ns"),
                r.get("status"),
            )
            if (
                type(start) is not int
                or type(end) is not int
                or not 0 < start < end <= 2**63 - 1
                or end - start > MAX_NS
                or type(status) is not int
                or not 100 <= status <= 599
            ):
                raise ValueError("invalid span timing or HTTP status")
            elapsed = r.get("elapsed_ms")
            if (
                type(elapsed) not in (float, int)
                or not math.isfinite(elapsed)
                or elapsed < 0
                or elapsed > (end - start) / 1e6 + 0.01
            ):
                raise ValueError("nested timer contradiction")
            service = r["service"]
            parent = None if service == ROOT else ROOT
            stamps.append((start, end, status))
            parse_spans.append(
                TraceSpanInterval(
                    trace_id,
                    service,
                    parent,
                    service,
                    start / 1e3,
                    (end - start) / 1e3,
                    status >= 500,
                )
            )
            native.append(
                SpanSample(
                    trace_id,
                    service,
                    parent or "root",
                    service,
                    "fixture-http",
                    start,
                    end,
                    (end - start) / 1e3,
                    status >= 500,
                    clock_id=CLOCK,
                    asynchronous=False,
                )
            )
        p0, p1, ps = stamps[0]
        if p0 < previous_end:
            raise ValueError("ambiguous root request overlap or chronology")
        previous_end = p1
        for c0, c1, _ in stamps[1:]:
            if not p0 <= c0 < c1 <= p1:
                raise ValueError("child timing outside common-clock parent")
        if layout == "serial" and any(a[1] > b[0] for a, b in pairwise(stamps[1:])):
            raise ValueError("observed overlap contradicts serial topology")
        # This instrumented fixture's routing contract forwards exactly one 502
        # when any child fails, after both calls have returned.
        if ps != (502 if any(s >= 500 for _, _, s in stamps[1:]) else 200):
            raise ValueError("root status contradicts declared propagation contract")
        for service, (_, _, status) in zip(SERVICES, stamps):
            if service != ROOT and status >= 500:
                errors[service] += 1
    return parse_spans, native, errors, _identity(records)


def qualify(
    records: Any,
    *,
    expected_calls: int,
    topology: FixtureTopology,
    clock_scope: str = CLOCK,
    trusted_local_fixture: bool = False,
    latency_limit_ms: float = 100.0,
    error_fraction_limit: float = 0.10,
) -> dict[str, Any]:
    withheld = {
        "status": "ABSTAIN",
        "proposed_investigation_sites": [],
        "causal_certifications": [],
        "scope": "RESEARCH_ONLY_FIXTURE_OBSERVED_SHORT_WINDOW",
        "source_identity": SOURCE,
    }
    try:
        if (
            type(latency_limit_ms) not in (int, float)
            or not math.isfinite(latency_limit_ms)
            or latency_limit_ms <= 0
            or type(error_fraction_limit) not in (int, float)
            or not math.isfinite(error_fraction_limit)
            or not 0 <= error_fraction_limit <= 1
        ):
            raise ValueError("invalid predeclared observation thresholds")
        spans, native, errors, digest = _parse(
            records,
            expected_calls=expected_calls,
            topology=topology,
            clock_scope=clock_scope,
            trusted_local_fixture=trusted_local_fixture,
        )
        durations, proof = interval_union_self_durations(spans)
        SERVICES = (topology.root, *topology.children)
        expected_span_count = len(SERVICES) * expected_calls
        if (
            len(durations) != expected_span_count
            or proof["unique_spans"] != expected_span_count
            or proof["linked_parent_ratio"] != 1
            or any(
                proof[k]
                for k in (
                    "invalid_spans_ignored",
                    "duplicate_spans_ignored",
                    "orphan_non_root_spans",
                    "clock_skew_clipped_links",
                )
            )
        ):
            raise ValueError("native interval union lacks complete timing evidence")
        by_service = {
            s: [durations[(f"fixture-{i}", s)] / 1000 for i in range(expected_calls)]
            for s in SERVICES
        }
        p95 = {s: _quantile(values, 0.95) for s, values in by_service.items()}
        e = {s: count / expected_calls for s, count in errors.items()}
        proposed = {
            s
            for s in SERVICES
            if p95[s] > latency_limit_ms or e[s] > error_fraction_limit
        }
        # Rank only actual supported observations; absolute threshold exceedance
        # is NOT a proof of an exclusive causal root.
        ranking = sorted(
            proposed,
            key=lambda s: (
                -max(
                    p95[s] / latency_limit_ms,
                    e[s] / error_fraction_limit
                    if error_fraction_limit
                    else float(e[s] > 0),
                ),
                s,
            ),
        )
        return {
            **withheld,
            "status": "OBSERVED_CANDIDATE_SITES",
            "proposed_investigation_sites": ranking,
            "clock_scope": clock_scope,
            "topology": {
                "root": topology.root,
                "children": topology.children,
                "layout": topology.layout,
                "status_contract": topology.status_contract,
            },
            "observation_sha256": digest,
            "complete_expected_calls": expected_calls,
            "p95_exclusive_ms": p95,
            "direct_error_fraction": e,
            "trace_completeness": proof,
            "limits": {
                "latency_ms": latency_limit_ms,
                "error_fraction": error_fraction_limit,
            },
            "native_span_summary": summarize_spans(native),
        }
    except (ValueError, TypeError, OverflowError, KeyError) as exc:
        return {**withheld, "reason": str(exc)}


def matched_native_rank(baseline: dict, incident: dict) -> dict:
    """Native statistical ranking, no invented root-set cutoff."""
    if any(
        row.get("status") != "OBSERVED_CANDIDATE_SITES" for row in (baseline, incident)
    ):
        return {
            "ranked": [],
            "abstained": True,
            "reason": "adapter boundary denied trace inputs",
            "causal_certifications": [],
        }
    evidence = score_trace_decomposition(
        baseline["native_span_summary"], incident["native_span_summary"]
    )
    ranked = fuse_modalities_adaptive(
        {
            name: evidence[name]
            for name in ("self_time", "edge_rtt", "tot_adj", "op_shift", "err_jump")
        }
    )
    return {
        "ranked": ranked["ranked"],
        "abstained": ranked["abstained"],
        "causal_certifications": ranked["causal_certifications"],
    }
