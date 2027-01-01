"""Actual adaptive investigation: missing modality cells are not negatives."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from backend.investigator.adaptive_robust import run_robust_adaptive_investigation
from backend.investigator.evidence_model import build_evidence_record

NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)


def record(kind, svc, ident, *, age=2, availability="OBSERVED", **payload):
    return build_evidence_record(
        source_kind=kind,
        target_service=svc,
        source_id=kind,
        evidence_id=ident,
        observed_at=NOW - timedelta(seconds=age),
        ingested_at=NOW,
        availability=availability,
        payload=payload,
    )


def health():
    return [
        record(
            "service_health",
            s,
            "h-" + s,
            healthy=False,
            status_code=503,
            body_fields={"error": "queue overload"},
        )
        for s in ("svc-a", "svc-b")
    ]


def investigate(responses, impl=run_robust_adaptive_investigation):
    return impl(
        available_probes={
            "service_health": health(),
            "resource_queue_metrics": responses,
        },
        probe_costs={"service_health": 1, "resource_queue_metrics": 1},
        max_probes=2,
        max_cost_units=2,
        now=NOW,
    )


def negative(svc="svc-a", ident="q", **kw):
    return record("resource_queue_metrics", svc, ident, saturated=False, **kw)


def positive(svc="svc-a", ident="q"):
    return record(
        "resource_queue_metrics",
        svc,
        ident,
        saturated=True,
        queue_depth=500,
        cpu_pct=96.0,
    )


@pytest.mark.parametrize(
    "response",
    [
        [],
        [negative(age=500)],
        [negative(availability="MISSING")],
        [negative(availability="UNAVAILABLE")],
        [replace(negative(), sha256="0" * 64)],
        [replace(negative(), source_id="")],
        [replace(negative(), evidence_id=" invalid ")],
        [
            record(
                "application_logs",
                "svc-a",
                "wrong",
                total_lines=10,
                error_count=0,
                error_ratio=0.0,
            )
        ],
        [negative(svc="unrelated")],
        [record("resource_queue_metrics", "svc-a", "empty")],
    ],
)
def test_unobserved_or_invalid_probe_cells_never_update_beliefs(response):
    out = investigate(response)
    assert out["probed_kinds"] == ["service_health", "resource_queue_metrics"]
    assert out["probe_cost_units"] == 2
    assert (
        out["hint_hits"],
        out["hint_misses"],
        out["shared_mechanism_posterior"],
    ) == (0.0, 0.0, 0.14)
    assert all(
        c["service"] not in {"svc-a", "svc-b"} for c in out["certifiable_root_causes"]
    )


def test_partial_batch_counts_only_fresh_owned_returned_cells():
    result = investigate([negative()])
    assert (
        result["hint_hits"],
        result["hint_misses"],
        result["shared_mechanism_posterior"],
    ) == (0.0, 1.0, 0.14)
    hit = investigate([positive()])
    assert (
        hit["hint_hits"],
        hit["hint_misses"],
        hit["shared_mechanism_posterior"],
    ) == (1.0, 0.0, 0.14)
    assert [r["service"] for r in hit["certifiable_root_causes"]] == ["svc-a"]


def test_full_measured_batch_keeps_genuine_updates():
    full = investigate([negative("svc-a", "qa"), negative("svc-b", "qb")])
    assert (
        full["hint_hits"],
        full["hint_misses"],
        full["shared_mechanism_posterior"],
    ) == (0.0, 2.0, 0.65)
    mixed = investigate([positive("svc-a", "qa"), negative("svc-b", "qb")])
    assert (
        mixed["hint_hits"],
        mixed["hint_misses"],
        mixed["shared_mechanism_posterior"],
    ) == (1.0, 1.0, 0.14245)
    assert [r["service"] for r in mixed["certifiable_root_causes"]] == ["svc-a"]
    both = investigate([positive("svc-a", "qa"), positive("svc-b", "qb")])
    assert (both["hint_hits"], both["hint_misses"]) == (2.0, 0.0)
    assert {r["service"] for r in both["certifiable_root_causes"]} == {"svc-a", "svc-b"}


def test_duplicate_measurement_is_one_service_and_unavailable_cells_are_conservative():
    duplicate = investigate([negative("svc-a", "qa"), negative("svc-a", "qa2")])
    assert (
        duplicate["hint_hits"],
        duplicate["hint_misses"],
        duplicate["shared_mechanism_posterior"],
    ) == (0.0, 1.0, 0.14)
    partial = investigate(
        [
            negative("svc-a", "qa"),
            negative("svc-a", "missing", availability="MISSING"),
            negative("svc-b", "qb"),
        ]
    )
    assert (
        partial["hint_hits"],
        partial["hint_misses"],
        partial["shared_mechanism_posterior"],
    ) == (0.0, 1.0, 0.14)


class ReadOnce(dict):
    count = 0

    def get(self, k, default=None):
        if k == "resource_queue_metrics":
            self.count += 1
            assert self.count == 1, "Do not re-read the menu to infer a response."
        return super().get(k, default)


def test_belief_update_uses_actually_collected_batch_without_probe_reread():
    menu = ReadOnce(service_health=health(), resource_queue_metrics=[negative()])
    out = run_robust_adaptive_investigation(
        available_probes=menu,
        probe_costs={"service_health": 1, "resource_queue_metrics": 1},
        max_probes=2,
        max_cost_units=2,
        now=NOW,
    )
    assert menu.count == 1
    assert out["hint_misses"] == 1.0
