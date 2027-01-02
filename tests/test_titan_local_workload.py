"""Measurement-contract tests; no claim about production precision or recall."""

import asyncio
from copy import deepcopy

import pytest

from scripts.titan_local_workload import (
    baseline,
    capture_case,
    contract,
    observation,
    score,
    summarize,
)


def test_each_truth_is_frozen_as_a_service_set_not_a_generic_anomaly():
    plan = contract()
    assert len(plan["aliases"]) * len(plan["cases"]) == 24
    assert len({row[0] for row in plan["cases"]}) == 12
    assert all(set(row[-1]) <= {0, 1} for row in plan["cases"])
    assert sum(len(row[-1]) for row in plan["cases"]) == 12


def test_abstention_is_not_a_correct_empty_prediction():
    def row(truth, roots, decision):
        return dict(truth=truth, roots=roots, decision=decision, ms=1)

    stats = summarize(
        [
            row([], [], "ABSTAIN"),
            row([], [], "NO_FAULT_CONFIRMED"),
            row(["db"], ["web"], "RECOMMEND_RECOVERY"),
        ]
    )
    assert (stats["n"], stats["exact"], stats["abstentions"]) == (3, 1, 1)
    assert (stats["TP"], stats["FP"], stats["FN"]) == (0, 1, 1)
    assert stats["f1"] == 0


@pytest.mark.parametrize(
    "family",
    ["missing_schema", "bad_data", "recovered_retry", "missing_db_observations"],
)
def test_runtime_oracle_is_separate_from_collected_inputs(family):
    plan = contract()
    names = plan["aliases"][0]
    row = next(r for r in plan["cases"] if r[0] == family)
    result = asyncio.run(capture_case(names, row, plan["timing_contract"]))
    inventory = {o["kind"]: o for o in result["records"] if o["target"] == names[0]}
    tariffs = {o["kind"]: o for o in result["records"] if o["target"] == names[1]}
    checkout = {o["kind"]: o for o in result["records"] if o["target"] == names[2]}
    if family == "missing_schema":
        assert inventory["runtime_diagnostics"]["payload"]["schema_present"] is False
        assert inventory["service_health"]["payload"]["status_code"] == 503
    elif family == "bad_data":
        assert inventory["service_health"]["payload"]["status_code"] == 200
        assert inventory["timeseries_metrics"]["payload"]["contract_failures"] == 3
    elif family == "recovered_retry":
        assert tariffs["application_logs"]["payload"]["error_count"] == 3
        assert result["request_count_by_service"][names[1]] == 6
        assert checkout["service_health"]["payload"]["status_code"] == 200
    else:
        assert set(inventory) == {"service_health"}
        assert inventory["service_health"]["availability"] == "MISSING"
        assert checkout["service_health"]["payload"]["status_code"] == 503
    assert all(not ({"case", "oracle_services"} & set(o)) for o in result["records"])


def test_baseline_cannot_locate_root_from_gateway_failure_alone():
    recs = [
        observation("service_dependencies", "web", {"edges": [["web", "db"]]}),
        observation("service_health", "web", {"status_code": 503}),
        observation("service_health", "db", {}, "MISSING"),
    ]
    assert baseline(recs) == ([], "ABSTAIN")


def test_score_rejects_incomplete_population_even_when_caller_resigns_the_hash():
    from scripts.titan_local_workload import CONTRACT_SHA, digest

    rows = []
    data = {
        "contract": CONTRACT_SHA,
        "cases": deepcopy(rows),
        "cases_sha256": digest(rows),
    }
    with pytest.raises(ValueError, match="population"):
        score(data)
