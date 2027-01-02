"""Local-only nested call workload. Ground truth never enters the span exporter."""

from __future__ import annotations

import json
import random
import tomllib
import xml.etree.ElementTree as xml
from contextlib import contextmanager
from unittest.mock import patch

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_ON

from backend import telemetry

GROUPS = ("plain", "handled", "cleanup", "partial", "rare", "stable", "shift")
SEED = 7013821182
REPEATS = 40


@contextmanager
def capture():
    """Use only an in-memory SDK in a dedicated benchmark process."""
    collector = InMemorySpanExporter()
    provider = TracerProvider(sampler=ALWAYS_ON)
    provider.add_span_processor(SimpleSpanProcessor(collector))
    try:
        with patch.object(telemetry, "TRACER", provider.get_tracer("local")):
            yield collector
    finally:
        provider.shutdown()


def _parse(kind, broken):
    if kind == 0:
        return json.loads("[" if broken else "[]")
    if kind == 1:
        return tomllib.loads("n =" if broken else "n = 1")
    return xml.fromstring("<n>" if broken else "<n/>")


def _rows(collector, rng, prefix, drop):
    # Relabel identifiers by observed completion order, without using the
    # placement of failures. Preserve parent identity even for missing rows.
    spans = collector.get_finished_spans()
    ids = {s.context.span_id: str(i) for i, s in enumerate(spans)}
    traces = {}
    rows = []
    origin = min(s.start_time for s in spans)
    for s in spans:
        tid = traces.setdefault(s.context.trace_id, prefix + str(len(traces)))
        parent = ids[s.parent.span_id] if s.parent else None
        if drop and parent and rng.random() < 0.1:
            continue
        rows.append(
            (
                tid,
                ids[s.context.span_id],
                parent,
                s.name,
                "call",
                (s.start_time - origin) / 1e9,
                (s.end_time - s.start_time) / 1000,
                s.status.status_code.name,
            )
        )
    collector.clear()
    rng.shuffle(rows)
    return rows


def trial(collector, seed, group):
    rng = random.Random(seed)
    roster = sorted(telemetry.OPERATIONS)
    rng.shuffle(roster)
    depth = rng.randint(3, 6)
    path = roster[:depth]
    side, cleanup = roster[-2:]
    target = rng.randrange(depth)
    kind = rng.randrange(3)
    primary = rng.uniform(0.07, 0.18) if group == "rare" else rng.uniform(0.33, 0.75)
    control = group in ("stable", "shift")
    windows = []
    escaped = 0

    def recover(name, rate):
        try:
            with telemetry.trace_operation(name):
                _parse((kind + 1) % 3, rng.random() < rate)
        except (ValueError, xml.ParseError):
            return

    def invoke(index, fail, noise, finalizer):
        with telemetry.trace_operation(path[index]):
            if index == 0:
                recover(side, noise)
            try:
                if index + 1 < depth:
                    invoke(index + 1, fail, noise, finalizer)
                _parse(kind, fail and index == target)
            finally:
                if index == 1:
                    recover(cleanup, finalizer)

    for incident in (False, True):
        noisy = incident and group in ("handled", "partial", "cleanup", "shift")
        finalizer = incident and group in ("cleanup", "partial", "shift")
        for _ in range(96):
            try:
                invoke(
                    0,
                    incident and not control and rng.random() < primary,
                    0.80 if noisy else 0.10,
                    0.85 if finalizer else 0.05,
                )
            except (ValueError, xml.ParseError):
                escaped += 1
        windows.append(
            _rows(collector, rng, "b" if incident else "a", group == "partial")
        )
    if bool(escaped) == control:
        raise RuntimeError("unexpected intervention coverage")
    return windows, None if control else path[target], escaped
