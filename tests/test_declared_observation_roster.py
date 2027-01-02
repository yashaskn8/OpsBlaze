"""Declared scope is current source-bound local evidence, not global clearance."""

from datetime import timedelta
from types import SimpleNamespace

import pytest

from backend.investigator.adaptive_robust import _certify_root_causes
from backend.investigator.evidence_model import build_evidence_record
from tests.test_required_functional_probes import NOW, RUNNERS, H, K, Once, T, trace

Q = "resource_queue_metrics"
M = "timeseries_metrics"
C = "deployment_config_change"


def row(
    kind,
    service,
    payload,
    *,
    source=None,
    version="collector-v1",
    revision="r1",
    obs=0,
    ingest=0,
    availability="OBSERVED",
    ident=None,
):
    return build_evidence_record(
        source_kind=kind,
        target_service=service,
        source_id=source or kind,
        source_version=version,
        target_version=revision,
        payload=payload,
        observed_at=NOW - timedelta(seconds=obs),
        ingested_at=NOW - timedelta(seconds=ingest),
        availability=availability,
        evidence_id=ident or kind + service,
    )


def declaration(service, kind, measurement, *, source=None, revision="r1"):
    return service, source or kind, "collector-v1", revision, measurement


def run(runner, menu, roster, *, required=None, max_cost=8, max_probes=8, costs=None):
    meter = Once(menu)
    tariffs = costs or dict.fromkeys(menu, 1)
    out = runner(
        available_probes=meter,
        now=NOW,
        observation_roster=roster,
        required_probes=required,
        probe_costs=tariffs,
        max_cost_units=max_cost,
        max_probes=max_probes,
    )
    assert meter.read == out["probed_kinds"]
    assert out["probe_cost_units"] == sum(tariffs[k] for k in meter.read) <= max_cost
    assert not out["report"].recommendations
    assert not out["report"].evidence_summary["root_set_complete"]
    assert out["report"].decision != "NO_FAULT_CONFIRMED"
    return out


def status(out):
    return out["report"].evidence_summary["observation_roster_status"]


def queue_payload(failed=False):
    return {
        "queue_capacity": 2,
        "enqueue_attempt_count": 2,
        "blocked_enqueue_count": int(failed),
        "failed_enqueue_count": int(failed),
        "queue_depth": 2 if failed else 0,
        "queue_wait_ms": 25 if failed else 0,
        "saturated": failed,
    }


def arithmetic(actual=3, *, source=M, kind=M, inner=False):
    sample = {
        "trial_id": "op",
        "operation": "minimum",
        "expected": 3,
        "actual": actual,
        "equality_contract": {"operator": "minimum", "operands": [8, 3, 5]},
    }
    execution = {
        "trial_id": "op",
        "operation": "minimum",
        "outcome": "RETURNED",
        "dependency_attempts": [],
    }
    if inner:
        binding = {
            "trace_id": "req",
            "span_id": "outer",
            "started_ns": 2,
            "ended_ns": 3,
        }
        sample["enclosing_span"] = binding
        execution["enclosing_span"] = binding
    return row(
        kind,
        "compute",
        {
            "functional_observations": [sample],
            "execution_observations": [execution],
            "completed_sample_count": 1,
            "attempted_sample_count": 1,
            "contract_failures": int(actual != 3),
        },
        source=source,
    )


@pytest.mark.parametrize("runner", RUNNERS)
def test_exact_declared_clean_scope_no_whole_incident_clear(runner):
    roster = {
        H: (declaration("queue", H, ("transport_health",)),),
        Q: (declaration("queue", Q, ("queue_admission",)),),
        M: (declaration("compute", M, ("integer_operation",)),),
    }
    req = {M: (("compute", "minimum", "minimum", (8, 3, 5)),)}
    out = run(
        runner,
        {
            H: [row(H, "queue", {"healthy": True, "status_code": 200})],
            Q: [row(Q, "queue", queue_payload())],
            M: [arithmetic()],
        },
        roster,
        required=req,
    )
    assert status(out) == "OBSERVED_SCOPE_CLEAN"
    assert out["report"].evidence_summary["observation_roster_complete"]
    assert out["report"].decision == "ABSTAIN"
    assert not out["certifiable_root_causes"]


@pytest.mark.parametrize("runner", RUNNERS)
def test_typed_positive_preserved_even_when_other_declared_cells_missing(runner):
    roster = {
        Q: (declaration("queue", Q, ("queue_admission",)),),
        H: (declaration("other", H, ("transport_health",)),),
    }
    out = run(runner, {Q: [row(Q, "queue", queue_payload(True))]}, roster)
    s = out["report"].evidence_summary
    assert status(out) == "OBSERVED_SCOPE_FAULT"
    assert not s["observation_roster_complete"]
    assert [
        (f["service"], f["fault_class"]) for f in s["observation_roster_findings"]
    ] == [("queue", "resource_pressure")]
    assert out["certification_status"] in {
        "PARTIALLY_CERTIFIED_DIRECT",
        "ABSTAINED",
        "TENTATIVE_UNCORROBORATED",
    }
    assert out["probe_cost_units"] == 1


@pytest.mark.parametrize("runner", RUNNERS)
def test_wrong_source_revision_and_legacy_flags_cannot_prove_declared_scope(runner):
    roster = {Q: (declaration("queue", Q, ("queue_admission",)),)}
    for r in (
        row(Q, "queue", queue_payload(True), revision="r2"),
        row(Q, "queue", queue_payload(True), source="other-collector"),
        row(Q, "queue", {"saturated": False}),
    ):
        out = run(runner, {Q: [r]}, roster)
        assert status(out) == "OBSERVED_SCOPE_INCOMPLETE"
        assert not out["report"].root_causes
        assert not out["certifiable_root_causes"]


@pytest.mark.parametrize("runner", RUNNERS)
def test_later_failed_collection_blocks_older_good_receipt_but_delayed_old_valid_does_not(
    runner,
):
    roster = {Q: (declaration("queue", Q, ("queue_admission",)),)}
    good = row(Q, "queue", queue_payload(), obs=5, ingest=5, ident="good")
    old = row(Q, "queue", queue_payload(), obs=15, ingest=0, ident="delayed")
    out = run(runner, {Q: [good, old]}, roster)
    assert status(out) == "OBSERVED_SCOPE_CLEAN"
    for newer in (
        row(Q, "queue", {}, obs=15, ingest=0, ident="miss", availability="MISSING"),
        row(
            Q, "queue", queue_payload(), obs=15, ingest=0, ident="wrong", revision="r2"
        ),
        row(
            Q,
            "queue",
            queue_payload(),
            obs=15,
            ingest=0,
            ident="invalid",
            version="bad",
        ),
    ):
        assert (
            status(run(runner, {Q: [good, newer]}, roster))
            == "OBSERVED_SCOPE_INCOMPLETE"
        )


@pytest.mark.parametrize("runner", RUNNERS)
def test_config_version_is_independent_prospective_expected_value(runner):
    roster = {C: (declaration("config", C, ("config_version", "v1")),)}
    wrong = row(
        C,
        "config",
        {"expected_version": "v7", "observed_version": "v7", "config_mismatch": False},
    )
    assert status(run(runner, {C: [wrong]}, roster)) == "OBSERVED_SCOPE_INCOMPLETE"
    actual = row(
        C,
        "config",
        {"expected_version": "v1", "observed_version": "v2", "config_mismatch": True},
    )
    assert status(run(runner, {C: [actual]}, roster)) == "OBSERVED_SCOPE_FAULT"


def compact_terminal(**extra):
    return row(
        K,
        "db",
        {
            "database_engine": "sqlite",
            "sqlite_terminal_observation_available": True,
            "sqlite_terminal_trial_id": "actual",
            "sqlite_terminal_operation": "write",
            "sqlite_terminal_outcome": "RETURNED",
            "sqlite_terminal_code": None,
            "sqlite_terminal_exception_type": None,
            **extra,
        },
        source="ops.runtime",
    )


@pytest.mark.parametrize("runner", RUNNERS)
def test_registered_terminal_return_is_measured_not_fabricated_arithmetic(runner):
    roster = {
        K: (declaration("db", K, ("sqlite_terminal", "write"), source="ops.runtime"),)
    }
    out = run(runner, {K: [compact_terminal()]}, roster)
    assert status(out) == "OBSERVED_SCOPE_CLEAN"
    invalids = [
        compact_terminal(database_engine="postgres"),
        compact_terminal(sqlite_terminal_operation="other"),
        compact_terminal(sqlite_terminal_outcome="EXCEPTION", sqlite_terminal_code=17),
    ]
    for invalid in invalids:
        assert (
            status(run(runner, {K: [invalid]}, roster)) == "OBSERVED_SCOPE_INCOMPLETE"
        )


@pytest.mark.parametrize("runner", RUNNERS)
def test_generic_actual_sqlite_terminal_return_is_not_arithmetic_clear(runner):
    roster = {M: (declaration("db", M, ("sqlite_terminal", "write")),)}
    # Real terminal RETURNED contract can be measured even when no independent
    # integer equality has been supplied; do not fabricate output proof.
    evidence = row(
        M,
        "db",
        {
            "functional_observations": [
                {
                    "trial_id": "dbtrial",
                    "operation": "write",
                    "expected": None,
                    "actual": None,
                }
            ],
            "execution_observations": [
                {
                    "trial_id": "dbtrial",
                    "operation": "write",
                    "outcome": "RETURNED",
                    "database_engine": "sqlite",
                    "dependency_attempts": [],
                }
            ],
            "attempted_sample_count": 1,
            "completed_sample_count": 1,
            "contract_failures": 0,
        },
    )
    out = run(runner, {M: [evidence]}, roster)
    assert status(out) == "OBSERVED_SCOPE_CLEAN"
    assert not out["report"].root_causes


@pytest.mark.parametrize("runner", RUNNERS)
def test_exact_inner_operation_requires_paid_trace_before_scope_completion(runner):
    roster = {M: (declaration("compute", M, ("integer_operation",)),)}
    req = {M: (("compute", "minimum", "minimum", (8, 3, 5)),)}
    menu = {M: [arithmetic(4, inner=True)], T: [trace()]}
    out = run(runner, menu, roster, required=req, costs={M: 2, T: 3}, max_cost=4)
    assert out["probed_kinds"] == [M]
    assert status(out) == "OBSERVED_SCOPE_INCOMPLETE"
    out = run(runner, menu, roster, required=req, costs={M: 2, T: 3}, max_cost=5)
    assert out["probed_kinds"] == [M, T]
    assert status(out) == "OBSERVED_SCOPE_FAULT"
    assert out["report"].evidence_summary["observation_roster_findings"]
    assert not out["certifiable_root_causes"]


@pytest.mark.parametrize("runner", RUNNERS)
def test_invalid_roster_declaration_does_not_acquire_anything(runner):
    meter = Once({Q: [row(Q, "queue", queue_payload())]})
    with pytest.raises(ValueError):
        runner(
            available_probes=meter,
            now=NOW,
            observation_roster={Q: (declaration("queue", Q, ("integer_operation",)),)},
        )
    assert not meter.read


def test_unresolved_direct_transition_not_certified_complete():
    receipt = row(Q, "queue", queue_payload(True))
    root = {
        "service": "queue",
        "fault_class": "resource_pressure",
        "supporting_evidence_ids": [receipt.evidence_id],
    }
    report = SimpleNamespace(
        decision="RECOMMEND_RECOVERY",
        root_causes=(root,),
        hypotheses=(),
        abstention_reasons=(),
        evidence_summary={
            "root_set_scope": "observed_direct_transition_incomplete_cause"
        },
    )
    cert, _, status_code = _certify_root_causes(report, [receipt], NOW)
    assert cert == (root,)
    assert status_code == "PARTIALLY_CERTIFIED_DIRECT"
