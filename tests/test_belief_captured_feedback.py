"""The feedback planner cannot count unmeasured cells or reopen a charged read."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from backend.investigator.belief_investigator import run_belief_state_investigation
from backend.investigator.evidence_model import build_evidence_record

NOW = datetime(2027, 1, 2, 12, tzinfo=UTC)


def record(kind, svc, ident, *, age=2, availability="OBSERVED", **payload):
    return build_evidence_record(
        source_kind=kind,
        source_id=kind,
        target_service=svc,
        evidence_id=ident,
        observed_at=NOW - timedelta(seconds=age),
        ingested_at=NOW,
        availability=availability,
        payload=payload,
    )


def queue(svc="a", ident="q", **payload):
    return record("resource_queue_metrics", svc, ident, **payload)


def run(batch):
    menu = {
        "service_health": [
            record(
                "service_health",
                svc,
                f"health-{svc}",
                healthy=False,
                status_code=503,
                body_fields={"error": "queue overload"},
            )
            for svc in ("a", "b")
        ],
        "resource_queue_metrics": batch,
    }

    class Once(dict):
        selected = 0

        def get(self, name, default=None):
            if name == "resource_queue_metrics":
                self.selected += 1
                assert self.selected == 1, (
                    "must use the captured observation, not a second read"
                )
            return super().get(name, default)

    out = run_belief_state_investigation(
        available_probes=Once(menu),
        probe_costs={key: 1 for key in menu},
        max_probes=2,
        max_cost_units=2,
        now=NOW,
    )
    assert out["probe_cost_units"] == 2
    assert out["probed_kinds"] == ["service_health", "resource_queue_metrics"]
    return out


@pytest.mark.parametrize(
    "batch",
    [
        [],
        [queue(age=600, saturated=False)],
        [queue(availability="MISSING")],
        [queue(availability="UNAVAILABLE")],
        [replace(queue(saturated=False), sha256="0" * 64)],
        [replace(queue(saturated=False), source_id="")],
        [
            record(
                "deployment_config_change",
                "a",
                "other",
                config_mismatch=False,
                change_detected=False,
            )
        ],
        [queue(svc="other", saturated=False)],
        [queue()],
        [queue(queue_depth=20)],
    ],
)
def test_unobservable_cell_cannot_update_hint(batch):
    out = run(batch)
    assert (
        out["hint_hits"],
        out["hint_contradictions"],
        out["shared_mechanism_posterior"],
    ) == (0.0, 0.0, 0.14)
    assert not out["certifiable_root_causes"]


def test_genuine_positive_and_counterevidence_are_preserved():
    out = run([queue("a", "q-a", saturated=True), queue("b", "q-b", saturated=False)])
    assert out["observation_states"]["resource_queue_metrics"] == {
        "a": "OBSERVED_POSITIVE",
        "b": "MISLEADING_HINT",
    }
    assert (out["hint_hits"], out["hint_contradictions"]) == (1.0, 1.0)
    assert [root["service"] for root in out["certifiable_root_causes"]] == ["a"]


def test_conflicting_batch_is_neutral():
    out = run([queue("a", "q-a1", saturated=True), queue("a", "q-a2", saturated=False)])
    assert (out["hint_hits"], out["hint_contradictions"]) == (0.0, 0.0)
    assert not out["certifiable_root_causes"]


def test_partial_receipts_not_counted_as_global_contradiction():
    out = run(
        [
            queue("a", "q-a1", saturated=False),
            queue("a", "q-a2", availability="MISSING"),
            queue("b", "q-b", saturated=False),
        ]
    )
    assert out["observation_states"]["resource_queue_metrics"] == {
        "a": "UNAVAILABLE",
        "b": "MISLEADING_HINT",
    }
    assert (
        out["hint_hits"],
        out["hint_contradictions"],
        out["shared_mechanism_posterior"],
    ) == (0.0, 1.0, 0.14)
