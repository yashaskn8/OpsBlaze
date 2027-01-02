"""Exact registered, current source-bound PostgreSQL terminal scopes."""

import pytest

from tests.test_declared_observation_roster import (
    RUNNERS,
    K,
    declaration,
    row,
)
from tests.test_proof_aware_observation_roster import run


def pg_payload(
    *, outcome="RETURNED", state=None, exception=None, tid="native-pg", typed=False
):
    payload = {
        "database_engine": "postgres",
        "postgres_terminal_observation_available": True,
        "postgres_terminal_trial_id": tid,
        "postgres_terminal_operation": "update_reservation",
        "postgres_terminal_outcome": outcome,
        "postgres_terminal_sqlstate": state,
        "postgres_terminal_exception_type": exception,
    }
    if typed:
        payload.update(
            attempted_sample_count=1,
            completed_sample_count=0,
            contract_failures=0,
            functional_observations=[],
            execution_observations=[
                {
                    "trial_id": tid,
                    "operation": "update_reservation",
                    "outcome": outcome,
                    "exception_type": exception,
                    "dependency_attempts": [],
                    "database_engine": "postgres",
                    "sqlstate": state,
                }
            ],
        )
    return payload


def pg_receipt(payload, **kw):
    return row(K, "db", payload, source="ops.runtime", **kw)


def pg_roster():
    return {
        K: (
            declaration(
                "db",
                K,
                ("postgres_terminal", "update_reservation"),
                source="ops.runtime",
            ),
        )
    }


def scope(out):
    return out["report"].evidence_summary["observation_roster_assessment"][0]


@pytest.mark.parametrize("runner", RUNNERS)
def test_native_postgresql_terminal_return_is_only_observed_invocation(runner):
    out = run(
        runner, {K: [pg_receipt(pg_payload())]}, pg_roster(), None, None, {K: 2}, 2, 1
    )
    assert scope(out)["status"] == "OBSERVED_MATCH"
    assert scope(out)["observation_complete"]
    assert (
        out["report"].evidence_summary["observation_roster_status"]
        == "OBSERVED_SCOPE_CLEAN"
    )
    assert not out["report"].root_causes
    assert not out["certifiable_root_causes"]


@pytest.mark.parametrize("runner", RUNNERS)
def test_known_postgresql_exception_requires_shared_actual_native_witness(runner):
    receipt = pg_receipt(
        pg_payload(
            outcome="EXCEPTION",
            state="55P03",
            exception="LockNotAvailableError",
            typed=True,
        )
    )
    out = run(runner, {K: [receipt]}, pg_roster(), None, None, {K: 2}, 2, 1)
    cell = scope(out)
    assert cell["status"] == "OBSERVED_MISMATCH"
    assert cell["terminal_trials"] == [
        {
            "trial_id": "native-pg",
            "status": "OBSERVED_MISMATCH",
            "fault_class": "database_contention",
            "sqlstate": "55P03",
        }
    ]
    assert cell["supporting_evidence_ids"] == [receipt.evidence_id]
    assert not out["certifiable_root_causes"]


@pytest.mark.parametrize("runner", RUNNERS)
def test_ambiguous_wrong_or_unclassified_terminal_does_not_clear(runner):
    wrong = pg_payload(
        outcome="EXCEPTION",
        state="55P03",
        exception="LockNotAvailableError",
        typed=True,
    )
    wrong["execution_observations"][0]["sqlstate"] = "40P01"
    absent = pg_payload()
    absent.pop("postgres_terminal_sqlstate")
    wrong_scope = pg_payload()
    wrong_scope["postgres_terminal_operation"] = "other"
    guards = [
        pg_receipt(wrong),
        pg_receipt(absent),
        pg_receipt(wrong_scope),
        pg_receipt(
            pg_payload(
                outcome="EXCEPTION", state="55P03", exception="LockNotAvailableError"
            )
        ),
        pg_receipt(
            pg_payload(
                outcome="EXCEPTION",
                state="23505",
                exception="UniqueViolationError",
                typed=True,
            )
        ),
        pg_receipt(pg_payload(), revision="r2"),
        pg_receipt(pg_payload(), version="wrong"),
    ]
    for guard in guards:
        out = run(runner, {K: [guard]}, pg_roster(), None, None, {K: 2}, 2, 1)
        assert scope(out)["status"] == "UNOBSERVED"
        assert not scope(out)["observation_complete"]
        assert not out["report"].root_causes


@pytest.mark.parametrize("runner", RUNNERS)
def test_newer_unavailable_native_pg_head_and_cross_engine_alias_block_completion(
    runner,
):
    good = pg_receipt(pg_payload(), obs=5, ingest=5, ident="old-good")
    unavailable = pg_receipt(
        {}, obs=10, ingest=0, availability="UNAVAILABLE", ident="late-missing"
    )
    alias = row(
        K,
        "sqlite",
        {"database_engine": "sqlite", "sqlite_terminal_trial_id": "native-pg"},
        source="ops.runtime",
    )
    for receipt in (unavailable, alias):
        out = run(runner, {K: [good, receipt]}, pg_roster(), None, None, {K: 2}, 2, 1)
        assert scope(out)["status"] == "UNOBSERVED"
