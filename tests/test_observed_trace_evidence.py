import math
from itertools import permutations

import pytest

from backend.evaluation.enriched_rca_features import (
    extract_enriched_trace_features,
    extract_observed_trace_features,
)
from backend.evaluation.observed_spans import MAX_ROWS, observe_spans


def row(sid, pid, start, dur, status=200, *, tid="req", svc=None):
    return (tid, sid, pid, svc or sid, "op", start, dur, status)


def test_measured_union_bounds_residual_and_preserves_legacy_replay():
    # 10ms parent, 2–7ms and 4–8ms direct children: union is 6ms, not 9ms.
    rows = [row("p", None, 1, 10000), row("a", "p", 1.002, 5000),
            row("b", "p", 1.004, 4000)]
    old = extract_enriched_trace_features(rows, inject_time=0)
    assert old["service_stats"]["p"]["post_self_med_us"] == 1000
    for perm in permutations(rows):
        got = extract_observed_trace_features(perm, inject_time=0)
        assert got["service_stats"]["p"]["post_self_med_us"] == 4000
        assert got["edges"] == [["p", "a"], ["p", "b"]]


def test_partial_overlap_clips_and_later_async_error_does_not_refute_parent_failure():
    rows = [row("p", None, 1, 10000, 500), row("a", "p", 0.998, 5000),
            row("b", "p", 1.020, 16000, 500)]
    got = extract_observed_trace_features(rows, inject_time=0)
    parent = got["service_stats"]["p"]
    assert parent["post_self_med_us"] == 7000
    assert parent["local_leaf_post_errors"] == 1
    assert parent["propagated_post_errors"] == 0
    assert got["observation_counts"]["nonoverlapping_parent_links"] == 1
    assert ["p", "b"] in got["edges"]  # A real, but asynchronous, parent link.
    assert not any(edge["callee"] == "b" for edge in got["edges_v2"])


def test_replayed_rows_do_not_inflate_status_coverage_or_claim_remote_failure():
    p = row("p", None, 1, 10)
    rows = [p] * 20 + [row("x", None, 2, 11, "UNSET"),
                        row("q", None, 2, 11, 1)]
    got = extract_observed_trace_features(rows, inject_time=0)
    assert got["total_spans_processed"] == 3
    assert got["status_code_coverage"] == round(1 / 3, 4)
    assert not got["service_stats"]["q"]["post_errors"]
    assert got["observation_counts"]["identical_replays"] == 19


def test_conflicting_or_cyclic_origin_is_never_attributed():
    rows = [row("p", None, 1, 90, svc="a"), row("p", None, 1, 90, svc="b"),
            row("c", "p", 1, 40), row("u", "v", 1, 2), row("v", "u", 1, 2),
            row("self", "self", 1, 80), row("p", None, 1, 90, svc="other", tid="two")]
    for perm in (rows, list(reversed(rows))):
        got = extract_observed_trace_features(perm, inject_time=0)
        assert set(got["service_stats"]) == {"c", "other"}
        assert got["edges"] == []
        assert got["observation_counts"]["conflicting_identities"] == 1
        assert got["observation_counts"]["cyclic_identities"] == 3


def test_invalid_and_missing_duration_are_not_interpreted_as_fast_successes():
    vals = (math.inf, math.nan, -1, None, True, "0", 10**600)
    rows = [row(str(i), None, 1, value) for i, value in enumerate(vals)]
    got = extract_observed_trace_features(rows, inject_time=0)
    assert got["observation_counts"]["invalid_rows"] == len(rows)
    assert got["service_stats"] == {}
    assert got["status_code_coverage"] == 0


@pytest.mark.parametrize("budget", [True, 0, -3, 1.0, MAX_ROWS + 1])
def test_bad_row_budget_fails_before_touching_iterator(budget):
    def untouched():
        raise AssertionError("read past contract")
        yield
    with pytest.raises(ValueError):
        observe_spans(untouched(), max_rows=budget)


def test_row_budget_does_not_consume_an_extra_observation():
    def one():
        yield row("p", None, 1, 0)
        raise AssertionError("consumed unbudgeted row")
    counts = observe_spans(one(), max_rows=1).counts
    assert counts["rows_read"] == counts["row_budget_reached"] == 1
    assert observe_spans([], max_rows=1).counts["row_budget_reached"] == 0


def test_observed_empty_or_missing_graph_does_not_invent_peer():
    p = row("p", "missing", 1, 3500, 500, svc="client")
    got = extract_observed_trace_features([p], inject_time=1, candidate_services={"client", "db"})
    assert not got["edges"] and set(got["service_stats"]) == {"client"}
    assert got["service_stats"]["client"]["post_self_med_us"] == 3500


def test_telecom_csv_entry_point_does_not_turn_client_peer_into_measured_error(tmp_path):
    from scripts.run_titan_omega_xi_openrca import _extract_telecom_date_cases

    # Offline reader contract, not benchmark accuracy. The same source is fed to both views.
    metric = "cmdb_id,timestamp,value,name,itemid\nclient,1,1,cpu,1\n"
    for name in ("container", "middleware", "node", "service"):
        (tmp_path / f"metric_{name}.csv").write_text(metric)
    (tmp_path / "trace_span.csv").write_text(
        "startTime,elapsedTime,cmdb_id,traceId,id,pid,serviceName,dsName,success\n"
        "1,10,client,t,p,,req,db,false\n"
        "2,,client,t,empty,,req,db,false\n"
        "2,5,worker,t,real:peer,p,req,,true\n"
    )
    [case], _ = _extract_telecom_date_cases(
        "fixture", [{"inject_time": 1}], tmp_path,
        fetch=lambda url, path: "offline contract", include_observed_traces=True,
    )
    assert case["trace_v2"]["service_stats"]["db"]["post_errors"] == 2
    assert case["candidates"] == ["client", "db", "worker"]  # Identical candidate opportunity.
    observed = case["observed_trace"]
    assert observed["total_spans_processed"] == 2
    assert set(observed["service_stats"]) == {"client", "worker"}
    assert observed["service_stats"]["client"]["post_errors"] == 1
    assert observed["service_stats"]["worker"]["post_spans"] == 1


def test_blind_replay_rejects_unregistered_catalogue_before_telemetry(tmp_path):
    from scripts.replay_observed_trace_rca import predict

    path = tmp_path / "catalogue.json"
    path.write_text('[{"root":"secret label"}]')
    with pytest.raises(ValueError, match="catalogue mismatch"):
        predict(tmp_path, path, "Bank")
