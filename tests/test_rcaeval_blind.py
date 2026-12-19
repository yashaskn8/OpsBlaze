import hashlib
import json

import pytest

from backend.evaluation.rcaeval_blind import (
    extract_service_dependencies_from_traces,
    rank_case,
    run,
)

POLICY = {"window": 3, "horizon": 3, "persistence": 2,
          "threshold": 2.0, "relative_floor": 0.01, "floor": 0.1}
TASK = {"schema_version": 1, "case_id": "fixture-0001", "dataset": "fixture",
        "inject_time": 3, "standard_window": {"start": 0, "end": 6},
        "files": {"metrics": "metrics.csv"},
        "candidate_indicators": ["api_latency", "db_cpu", "db_mem"]}
RAW = b"time,api_latency-90,db_cpu,db_mem\n0,1,1,1\n1,1,1,1\n2,1,1,1\n3,1,5,1\n4,1,5,1\n5,1,5,1\n"


def test_indicator_ranks_from_all_declared_series():
    assert rank_case(TASK, RAW, POLICY) == (
        ["db_cpu"], {"unusable_indicators": 0, "candidate_indicators": 3})


def test_missing_grid_not_imputed():
    with pytest.raises(ValueError, match="incomplete"):
        rank_case(TASK, RAW.replace(b"4,1,5,1\n", b""), POLICY)


def test_nonfinite_indicator_omitted_not_zero_filled():
    ranks, coverage = rank_case(TASK, RAW.replace(b"4,1,5,1", b"4,1,5,nan"), POLICY)
    assert ranks == ["db_cpu"]
    assert coverage["unusable_indicators"] == 1


def test_blind_run_retains_missing_case_and_refuses_overwrite(tmp_path):
    root = tmp_path / "tasks"
    case = root / "cases" / TASK["case_id"]
    case.mkdir(parents=True)
    (case / "task.json").write_text(json.dumps(TASK), encoding="utf-8")
    (case / "metrics.csv").write_bytes(RAW)
    manifest = {"schema_version": 1, "dataset": "fixture", "n_cases": 2,
                "case_ids": [TASK["case_id"], "fixture-0002"]}
    raw = json.dumps(manifest).encode()
    (root / "manifest.json").write_bytes(raw)
    (tmp_path / "fixture.answers.jsonl").write_text("not used", encoding="utf-8")
    output = tmp_path / "predictions.jsonl"
    digest = hashlib.sha256(raw).hexdigest()
    run(root, output, digest, POLICY)
    rows = [json.loads(line) for line in output.read_text().splitlines()]
    assert [row["ranks"] for row in rows] == [["db_cpu"], []]
    assert json.loads(rows[1]["reasoning"])["state"] == "UNUSABLE_CASE"
    with pytest.raises(FileExistsError):
        run(root, output, digest, POLICY)


def test_bad_policy_rejected_before_task_reads(tmp_path):
    with pytest.raises(ValueError, match="window or horizon"):
        run(tmp_path, tmp_path / "out", "a" * 64, {**POLICY, "window": 10**12})
    assert not (tmp_path / "out").exists()


def test_sustained_shift_standard_window_handles_isolated_nan_without_zero_fill(tmp_path):
    rows = ["time,api_latency-90,db_cpu,missing_col"]
    for t in range(12):
        api_v = "1.0"
        db_v = "1.0" if t < 6 else "8.0"
        if t == 1:
            db_v = ""
        rows.append(f"{t},{api_v},{db_v},")
    raw = ("\n".join(rows) + "\n").encode()
    task = {
        "schema_version": 1, "case_id": "fixture-0002", "dataset": "fixture",
        "inject_time": 6, "standard_window": {"start": 0, "end": 11},
        "files": {"metrics": "metrics.csv"},
        "candidate_indicators": ["api_latency", "db_cpu", "missing_col"],
    }
    policy = {
        "strategy": "sustained_shift", "window_mode": "standard",
        "window": 6, "horizon": 6, "persistence": 3,
        "threshold": 3.5, "relative_floor": 0.05, "floor": 1e-6,
        "early_weight": 0.45, "early_horizon": 60,
    }
    ranks, cov = rank_case(task, raw, policy)
    assert ranks == ["db_cpu"]
    assert cov["unusable_indicators"] == 1
    root = tmp_path / "std"
    case = root / "cases" / "fixture-0002"
    case.mkdir(parents=True)
    (case / "task.json").write_text(json.dumps(task), encoding="utf-8")
    (case / "metrics.csv").write_bytes(raw)
    manifest = {"schema_version": 1, "dataset": "fixture", "n_cases": 1, "case_ids": ["fixture-0002"]}
    mraw = json.dumps(manifest).encode()
    (root / "manifest.json").write_bytes(mraw)
    out = tmp_path / "pred.jsonl"
    run(root, out, hashlib.sha256(mraw).hexdigest(), {**policy, "window": 6, "horizon": 6})
    entry = json.loads(out.read_text().strip())
    assert entry["model"] == "opsblaze-sustained-shift"
    assert entry["ranks"] == ["db_cpu"]


def test_dependency_sustained_shift_uses_source_bound_traces_and_abstains(tmp_path):
    traces = (
        b"time,traceID,spanID,serviceName,methodName,operationName,startTimeMillis,startTime,duration,statusCode,parentSpanID\n"
        b"1,t1,s1,front-end,GET,op,1000,1000,50,200,\n"
        b"2,t1,s2,carts-db,query,op,1001,1001,40,500,s1\n"
    )
    assert extract_service_dependencies_from_traces(traces, ["front-end", "carts-db", "orders"]) == [
        ["front-end", "carts-db"],
    ]
    rows = ["time,front-end_latency,carts-db_cpu,orders_cpu"]
    for t in range(12):
        fe = "10.0" if t < 6 else "25.0"
        db = "10.0" if t < 6 else "22.0"
        orders = "10.0"
        rows.append(f"{t},{fe},{db},{orders}")
    raw = ("\n".join(rows) + "\n").encode()
    task = {
        "schema_version": 1, "case_id": "dep-0001", "dataset": "fixture",
        "inject_time": 6, "standard_window": {"start": 0, "end": 11},
        "files": {"metrics": "metrics.csv", "traces": "traces.csv"},
        "candidate_services": ["front-end", "carts-db", "orders"],
        "candidate_indicators": ["front-end_latency", "carts-db_cpu", "orders_cpu"],
    }
    policy = {
        "strategy": "dependency_sustained_shift", "window_mode": "standard",
        "window": 6, "horizon": 6, "persistence": 3,
        "threshold": 3.5, "relative_floor": 0.05, "floor": 1e-6,
        "early_weight": 0.80, "early_horizon": 30, "dep_weight": 0.35,
    }
    ranks, cov = rank_case(task, raw, policy, traces_raw=traces)
    assert ranks[0] == "carts-db_cpu"
    assert cov["trace_edges"] == 1
    # High min_score enforces fail-closed abstention -> zero unsupported conclusions.
    abs_ranks, _ = rank_case(task, raw, {**policy, "min_score": 1e6}, traces_raw=traces)
    assert abs_ranks == []
    root = tmp_path / "dep"
    case = root / "cases" / "dep-0001"
    case.mkdir(parents=True)
    (case / "task.json").write_text(json.dumps(task), encoding="utf-8")
    (case / "metrics.csv").write_bytes(raw)
    (case / "traces.csv").write_bytes(traces)
    manifest = {"schema_version": 1, "dataset": "fixture", "n_cases": 1, "case_ids": ["dep-0001"]}
    mraw = json.dumps(manifest).encode()
    (root / "manifest.json").write_bytes(mraw)
    out = tmp_path / "dep-pred.jsonl"
    run(root, out, hashlib.sha256(mraw).hexdigest(), policy)
    pred = json.loads(out.read_text().strip())
    assert pred["model"] == "opsblaze-dep-sustained-shift"
    assert pred["ranks"][0] == "carts-db_cpu"


def test_partial_traces_cannot_invent_a_dependency_or_demote_fault_origin():
    task = {
        **TASK,
        "inject_time": 6,
        "standard_window": {"start": 0, "end": 11},
        "candidate_services": ["caller", "origin"],
        "candidate_indicators": ["caller_latency", "origin_latency"],
    }
    policy = {
        **POLICY,
        "strategy": "dependency_sustained_shift",
        "window_mode": "standard",
        "window": 6,
        "horizon": 6,
        "persistence": 3,
    }
    raw = "time,caller_latency,origin_latency\n" + "".join(
        f"{t},{10 if t < 6 else 24},{10 if t < 6 else 25}\n" for t in range(12)
    )
    # The parent in trace t2 was not sampled. Its ID happens to occur in t1.
    traces = (b"traceID,spanID,parentSpanID,serviceName\n"
              b"t1,p,,origin\n"
              b"t2,c,p,caller\n")
    ranks, metadata = rank_case(task, raw.encode(), policy, traces_raw=traces)
    assert (ranks[0], metadata["trace_edges"]) == ("origin_latency", 0)


def test_trace_local_identity_and_conflicting_span_observations():
    header = b"traceID,spanID,parentSpanID,serviceName\n"
    rows = (b"one,p,,caller\n", b"one,c,p,origin\n",
            b"two,p,,different\n", b"two,c,p,other\n")
    expected = [["caller", "origin"], ["different", "other"]]
    assert extract_service_dependencies_from_traces(header + b"".join(rows)) == expected
    assert extract_service_dependencies_from_traces(header + b"".join(reversed(rows))) == expected
    assert extract_service_dependencies_from_traces(
        header + b"".join(rows) + b"one,p,,different\n"
    ) == [["different", "other"]]
    assert extract_service_dependencies_from_traces(
        header + b"".join(rows) + b"one,c,p,different\n"
    ) == [["different", "other"]]
    assert extract_service_dependencies_from_traces(
        b"spanID,parentSpanID,serviceName\np,,caller\nc,p,origin\n"
    ) == []


def test_sparse_symptoms_are_not_mistaken_for_a_sustained_origin():
    task = {
        **TASK,
        "inject_time": 6,
        "standard_window": {"start": 0, "end": 23},
        "candidate_indicators": ["caller_latency", "origin_latency"],
    }
    policy = {**POLICY, "strategy": "sustained_shift", "window_mode": "standard",
              "window": 6, "horizon": 18, "persistence": 3, "early_horizon": 6}
    rows = ["time,caller_latency,origin_latency"]
    for t in range(24):
        caller = 10 if t < 6 else (900 if t in (9, 13, 17, 21) else "")
        origin = 10 if t < 6 else 14
        rows.append(f"{t},{caller},{origin}")
    raw = ("\n".join(rows) + "\n").encode()
    assert rank_case(task, raw, policy)[0][0] == "caller_latency"
    assert rank_case(task, raw, {**policy, "respect_sample_gaps": True})[0] == ["origin_latency"]


def test_directional_shift_keeps_oscillating_symptom_from_outranking_origin():
    # Both metrics are sampled regularly. The symptom changes sharply but never
    # stays on either side of its original level for the persistence period.
    task = {
        "candidate_indicators": ["symptom_latency", "origin_throughput"],
        "inject_time": 6,
        "standard_window": {"start": 0, "end": 13},
    }
    raw = ("time,symptom_latency,origin_throughput\n" + "".join(
        f"{i},{(100 if i < 6 else (400 if i % 2 == 0 else 35))},"
        f"{(100 if i < 6 else 72)}\n" for i in range(14)
    )).encode()
    policy = {**POLICY, "strategy": "sustained_shift", "window_mode": "standard",
              "persistence": 3, "respect_sample_gaps": True}
    assert rank_case(task, raw, policy)[0][0] == "symptom_latency"
    assert rank_case(task, raw, {**policy, "directional_shift": True})[0] == ["origin_throughput"]


def test_onset_window_does_not_confuse_large_late_symptoms_with_initial_change():
    task = {
        "candidate_indicators": ["origin_latency", "symptom_latency"],
        "inject_time": 6,
        "standard_window": {"start": 0, "end": 35},
    }
    raw = ("time,origin_latency,symptom_latency\n" + "".join(
        f"{i},{145 if 6 <= i < 12 else 100},{900 if i >= 17 else 100}\n"
        for i in range(36)
    )).encode()
    policy = {**POLICY, "strategy": "sustained_shift", "window_mode": "standard",
              "horizon": 6, "persistence": 3, "respect_sample_gaps": True}
    assert rank_case(task, raw, policy)[0][0] == "symptom_latency"
    rank, coverage = rank_case(task, raw, {**policy, "onset_window": True})
    assert rank[0] == "origin_latency"
    assert rank == ["origin_latency", "symptom_latency"]
    assert coverage["onset_window_indicators"] == 1


def test_onset_window_falls_back_to_full_window_if_early_samples_give_no_evidence():
    task = {
        "candidate_indicators": ["origin_latency"],
        "inject_time": 6,
        "standard_window": {"start": 0, "end": 23},
    }
    raw = ("time,origin_latency\n" + "".join(
        f"{i},{100 if i < 16 else 200}\n" for i in range(24)
    )).encode()
    policy = {**POLICY, "strategy": "sustained_shift", "window_mode": "standard",
              "horizon": 6, "persistence": 3, "respect_sample_gaps": True, "onset_window": True}
    rank, coverage = rank_case(task, raw, policy)
    assert rank == ["origin_latency"]
    assert coverage["onset_window_indicators"] == 0


def test_packet_loss_counters_corroborate_only_the_bound_anomalous_service():
    task = {
        "candidate_indicators": ["origin_latency", "symptom_latency"],
        "candidate_services": ["origin", "symptom", "quiet"],
        "inject_time": 6,
        "standard_window": {"start": 0, "end": 17},
    }
    raw = ("time,origin_latency,symptom_latency\n" + "".join(
        f"{i},{145 if i >= 6 else 100},{150 if i >= 6 else 100}\n"
        for i in range(18)
    )).encode()
    policy = {**POLICY, "strategy": "sustained_shift", "window_mode": "standard",
              "persistence": 3, "respect_sample_gaps": True}
    view = {"pairs": [
        {"service": service, "direction": "receive",
         "samples": [[i, i * 100, max(0, i - 6) * 20] for i in range(18)]}
        for service in ("origin", "quiet")
    ]}
    assert rank_case(task, raw, policy)[0] == ["symptom_latency", "origin_latency"]
    ranked, meta = rank_case(task, raw, {**policy, "packet_counters": True}, counter_view=view)
    assert ranked == ["origin_latency", "symptom_latency"]
    assert meta["usable_counter_pairs"] == 2
    assert meta["counter_supported_services"] == 1
    assert rank_case(task, raw, {**policy, "packet_counters": True})[0] == [
        "symptom_latency", "origin_latency",
    ]


def test_request_failures_need_a_matched_edge_and_pre_post_denominators():
    from backend.evaluation.rcaeval_blind import trace_request_summary

    rows = ["time,traceID,spanID,serviceName,parentSpanID,statusCode"]
    for i in range(24):
        rows += [
            f"{i},t{i},p,frontend,,0",
            f"{i},t{i},c,orders,p,{14 if i >= 12 else 0}",
            f"{i},t{i},orphan,unrelated,missing,14",
        ]
    raw = ("\n".join(rows) + "\n").encode()
    edges, covered, support = trace_request_summary(
        raw, ["frontend", "orders", "unrelated"], request_window=(0, 12, 23),
    )
    assert edges == [["frontend", "orders"]]
    assert covered == 1
    assert support == {"orders"}
    assert trace_request_summary(
        raw, ["frontend", "orders"], request_window=(0, 12, 23), max_rows=65,
    )[1:] == (0, set())


def test_request_failures_do_not_treat_unknown_status_or_conflicting_duplicates_as_success():
    from backend.evaluation.rcaeval_blind import trace_request_summary

    rows = ["time,traceID,spanID,serviceName,parentSpanID,statusCode"]
    for i in range(24):
        rows += [f"{i},t{i},p,frontend,,0", f"{i},t{i},c,orders,p,{14 if i >= 12 else ''}"]
        if i >= 12:
            rows.append(f"{i},t{i},c,orders,p,0")
    raw = ("\n".join(rows) + "\n").encode()
    assert trace_request_summary(raw, ["frontend", "orders"], request_window=(0, 12, 23))[1:] == (0, set())


def test_request_failure_support_is_opt_in_and_ignored_for_truncated_trace():
    task = {"candidate_indicators": ["orders_latency", "cache_latency"],
            "candidate_services": ["frontend", "orders", "cache"],
            "inject_time": 12, "standard_window": {"start": 0, "end": 23}}
    raw = ("time,orders_latency,cache_latency\n" + "".join(
        f"{i},{150 if i >= 12 else 100},{154 if i >= 12 else 100}\n" for i in range(24)
    )).encode()
    traces = ["time,traceID,spanID,serviceName,parentSpanID,statusCode"]
    for i in range(24):
        traces.extend([f"{i},t{i},p,frontend,,0", f"{i},t{i},c,orders,p,{14 if i >= 12 else 0}"])
    trace_raw = ("\n".join(traces) + "\n").encode()
    policy = {**POLICY, "strategy": "dependency_sustained_shift", "window_mode": "standard"}
    baseline = rank_case(task, raw, policy, traces_raw=trace_raw)[0]
    assert baseline == ["cache_latency", "orders_latency"]
    options = {**policy, "trace_failures": True}
    ranks, coverage = rank_case(task, raw, options, traces_raw=trace_raw)
    assert ranks == ["orders_latency", "cache_latency"]
    assert coverage["trace_request_supported_services"] == 1
    assert rank_case(task, raw, options, traces_raw=trace_raw, trace_complete=False)[0] == baseline


def test_full_trace_request_ingestion_preserves_baseline_prefix_and_handles_jaeger_time(tmp_path, monkeypatch):
    import backend.evaluation.rcaeval_blind as blind

    root = tmp_path / "tasks"
    case = root / "cases" / TASK["case_id"]
    case.mkdir(parents=True)
    epoch = 1_700_000_000
    task = {
        **TASK, "inject_time": epoch + 12, "standard_window": {"start": epoch, "end": epoch + 23},
        "candidate_indicators": ["orders_latency", "cache_latency"],
        "candidate_services": ["frontend", "orders", "cache"],
        "files": {"metrics": "metrics.csv", "traces": "traces.csv"},
    }
    (case / "task.json").write_text(json.dumps(task))
    (case / "metrics.csv").write_text("time,orders_latency,cache_latency\n" + "".join(
        f"{epoch+i},{150 if i >= 12 else 100},{154 if i >= 12 else 100}\n" for i in range(24)
    ))
    rows = ["time,traceID,spanID,serviceName,parentSpanID,startTime,statusCode"]
    for i in range(24):
        # The non-authoritative 'time' is not aligned with the metrics clock.
        stamp = (epoch+i)*1_000_000
        rows.extend([f"{i},t{i},p,frontend,,{stamp},0", f"{i},t{i},c,orders,p,{stamp},{14 if i >= 12 else 0}"])
    trace = ("\n".join(rows) + "\n").encode()
    (case / "traces.csv").write_bytes(trace)
    manifest = json.dumps({"schema_version": 1, "dataset": "fixture", "n_cases": 1,
                           "case_ids": [TASK["case_id"]]}).encode()
    (root / "manifest.json").write_bytes(manifest)
    monkeypatch.setattr(blind, "MAX_BYTES", 1024)
    assert len(trace) > blind.MAX_BYTES
    policy = {**POLICY, "strategy": "dependency_sustained_shift", "window_mode": "standard"}

    def replay(name, **kwargs):
        out = tmp_path / name
        blind.run(root, out, hashlib.sha256(manifest).hexdigest(), {**policy, **kwargs})
        row = json.loads(out.read_text())
        return row["ranks"], json.loads(row["reasoning"])

    baseline, base_meta = replay("baseline")
    after, after_meta = replay("candidate", trace_failures=True)
    assert baseline[0] == "cache_latency"
    assert after[0] == "orders_latency"
    assert after_meta["trace_request_input_state"] == "complete"
    assert after_meta["trace_request_edges"] == 1
    assert after_meta["trace_input_sha256"] == base_meta["trace_input_sha256"]
    assert after_meta["trace_input_complete"] is False

    # The baseline prefix is unchanged, but request scoring consumes the
    # rest of the export too. Its evidence receipt must identify those bytes.
    boundary = trace.index(b"\n", blind.MAX_BYTES) + 1
    modified = trace[:boundary] + trace[boundary:].replace(b",14\n", b",0\n")
    (case / "traces.csv").write_bytes(modified)
    tail_ranks, tail_meta = replay("different-tail", trace_failures=True)
    assert tail_ranks == baseline
    assert tail_meta["trace_input_sha256"] == after_meta["trace_input_sha256"]
    assert after_meta["trace_request_diagnostics"]["input_sha256"] == hashlib.sha256(trace).hexdigest()
    assert tail_meta["trace_request_diagnostics"]["input_sha256"] == hashlib.sha256(modified).hexdigest()
    (case / "traces.csv").write_bytes(trace)

    for limit, setting, cutoff in (
        ("bytes", "MAX_REQUEST_TRACE_BYTES", 1024),
        ("rows", "MAX_REQUEST_TRACE_ROWS", len(rows) - 2),
    ):
        with monkeypatch.context() as limits:
            limits.setattr(blind, setting, cutoff)
            fallback, fallback_meta = replay(f"over-budget-{limit}", trace_failures=True)
        assert fallback == baseline
        assert fallback_meta["trace_request_input_state"] == "over_budget"
        assert fallback_meta["trace_request_diagnostics"] == {"budget_limit": limit}


@pytest.mark.parametrize(
    ("parent", "offset", "status", "expected"),
    [("other", 0, "14", [0, 0, 0, 0, 0, 0]), ("p", 50, "14", [1, 1, 0, 0, 0, 0]),
     ("p", 0, "", [1, 0, 1, 0, 1, 0]), ("p", 0, "14", [1, 1, 1, 1, 0, 0]),
     ("p", 0, "NaN", [1, 0, 1, 0, 0, 1])],
)
def test_request_coverage_distinguishes_link_clock_and_status(parent, offset, status, expected):
    task = {"candidate_indicators": ["orders_latency"],
            "candidate_services": ["frontend", "orders"],
            "inject_time": 3, "standard_window": {"start": 0, "end": 6}}
    metrics = b"time,orders_latency\n0,1\n1,1\n2,1\n3,5\n4,5\n5,5\n"
    trace = ("time,traceID,spanID,serviceName,parentSpanID,statusCode\n"
             f"{2+offset},t,p,frontend,,0\n{3+offset},t,c,orders,{parent},{status}\n").encode()
    policy = {**POLICY, "strategy": "dependency_sustained_shift", "window_mode": "standard"}
    baseline = rank_case(task, metrics, policy, traces_raw=trace)[0]
    ranks, meta = rank_case(task, metrics, {**policy, "trace_failures": True}, traces_raw=trace)
    assert ranks == baseline
    assert meta["trace_request_edges"] == 0
    assert meta["trace_request_diagnostics"] == dict(zip(
        ("linked_spans", "known_status_spans", "in_window_spans", "usable_spans",
         "blank_status_spans", "unsupported_status_spans"), expected, strict=True,
    ))


@pytest.mark.parametrize(("healthy", "failed"), [("200", "503"), ("0.0", "14.0"), ("204.00", "502.0")])
def test_request_evidence_preserves_explicit_http_success_and_integral_csv_codes(healthy, failed):
    from backend.evaluation.rcaeval_blind import trace_request_summary

    rows = ["time,traceID,spanID,serviceName,parentSpanID,statusCode"]
    for i in range(24):
        status = failed if i >= 12 else healthy
        rows.extend([f"{i},t{i},p,frontend,,", f"{i},t{i},c,orders,p,{status}"])
    raw = ("\n".join(rows) + "\n").encode()
    assert trace_request_summary(raw, ["frontend", "orders"], request_window=(0, 12, 23))[1:] == (
        1, {"orders"},
    )


@pytest.mark.parametrize("unknown", ["", "-1", "200.1", "200.00000000000000001", "2e2", "NaN", "302"])
def test_request_evidence_does_not_guess_unknown_status(unknown):
    from backend.evaluation.rcaeval_blind import trace_request_summary

    rows = ["time,traceID,spanID,serviceName,parentSpanID,statusCode"]
    for i in range(24):
        status = "503" if i >= 12 else unknown
        rows.extend([f"{i},t{i},p,frontend,,", f"{i},t{i},c,orders,p,{status}"])
    raw = ("\n".join(rows) + "\n").encode()
    assert trace_request_summary(raw, ["frontend", "orders"], request_window=(0, 12, 23))[1:] == (0, set())


@pytest.mark.parametrize(("scenario", "comparable", "winner"), [
    ("persistent_shift", 1, "orders_latency"),
    ("operation_mix", 0, "cache_latency"),
    ("singleton_spike", 1, "cache_latency"),
    ("outside_window", 0, "cache_latency"),
    ("truncated_quote", 0, "cache_latency"),
    ("invalid_utf8", 0, "cache_latency"),
])
def test_trace_latency_requires_same_operation_and_completed_observations(scenario, comparable, winner):
    task = {"candidate_indicators": ["orders_latency", "cache_latency"],
            "candidate_services": ["frontend", "orders", "cache"],
            "inject_time": 12, "standard_window": {"start": 0, "end": 23}}
    metrics = ("time,orders_latency,cache_latency\n" + "".join(
        f"{i},{150 if i >= 12 else 100},{154 if i >= 12 else 100}\n" for i in range(24)
    )).encode()
    rows = ["time,traceID,spanID,serviceName,parentSpanID,duration,operationName"]
    for i in range(24):
        operation = "checkout" if i < 12 or scenario != "operation_mix" else "refund"
        duration = 10_000 if i < 12 else {
            "persistent_shift": 30_000, "operation_mix": 30_000,
            "singleton_spike": 90_000 if i == 12 else 10_000,
            "outside_window": 24_000_000, "truncated_quote": 30_000, "invalid_utf8": 30_000,
        }[scenario]
        rows.extend([f"{i},t{i},p,frontend,,1,root", f"{i},t{i},c,orders,p,{duration},{operation}"])
    raw = ("\n".join(rows) + "\n").encode()
    policy = {**POLICY, "strategy": "dependency_sustained_shift", "window_mode": "standard"}
    assert rank_case(task, metrics, policy, traces_raw=raw)[0][0] == "cache_latency"
    invalid_tail = {
        "truncated_quote": b'55,last,p,frontend,,1,"unfinished',
        "invalid_utf8": b"55,last,p,frontend,,1,\xff\n",
    }.get(scenario)
    if invalid_tail:
        raw += invalid_tail
    ranks, meta = rank_case(task, metrics, {**policy, "trace_latency": True}, traces_raw=raw)
    assert ranks[0] == winner
    if invalid_tail:
        assert meta["trace_request_input_state"] == "invalid_csv"
        assert meta["trace_request_supported_services"] == 0
    assert meta["trace_request_edges"] == comparable


def test_persistence_mask_prevents_isolated_spikes_from_inflating_weak_run():
    task = {"candidate_indicators": ["weak_latency", "steady_latency"], "inject_time": 10,
            "standard_window": {"start": 0, "end": 49}}
    lines = ["time,weak_latency,steady_latency"]
    for t in range(50):
        weak = 12 if 10 <= t < 15 else (10_000 if t >= 16 and t % 2 == 0 else 10)
        steady = 15 if t >= 10 else 10
        lines.append(f"{t},{weak},{steady}")
    metrics = ("\n".join(lines) + "\n").encode()
    policy = {**POLICY, "persistence": 5, "strategy": "sustained_shift", "window_mode": "standard",
              "respect_sample_gaps": True}
    assert rank_case(task, metrics, policy)[0][0] == "weak_latency"
    assert rank_case(task, metrics, {**policy, "persistence_mask": True})[0][0] == "steady_latency"


def test_finite_overflow_on_one_metric_does_not_discard_other_evidence():
    task = {"candidate_indicators": ["bad_latency", "orders_latency"], "inject_time": 6,
            "standard_window": {"start": 0, "end": 12}}
    metrics = ("time,bad_latency,orders_latency\n" + "".join(
        f"{i},{'1e308' if i >= 6 else '0'},{'30' if i >= 6 else '10'}\n" for i in range(13)
    )).encode()
    policy = {**POLICY, "strategy": "sustained_shift", "window_mode": "standard",
              "respect_sample_gaps": True, "floor": 1e-6}
    ranks, coverage = rank_case(task, metrics, policy)
    assert ranks == ["orders_latency"]
    assert coverage["unusable_indicators"] == 1


@pytest.mark.parametrize("sidecar", [None, b"{invalid", b"null", b'{"pairs":[null]}'])
@pytest.mark.parametrize("enabled", [False, True])
def test_invalid_optional_packet_evidence_does_not_discard_primary_metrics(tmp_path, sidecar, enabled):
    root = tmp_path / "tasks"
    case = root / "cases" / TASK["case_id"]
    case.mkdir(parents=True)
    task = {**TASK, "candidate_services": ["api", "db"],
            "files": {"metrics": "metrics.csv", "network_counters": "network_counters.json"}}
    (case / "task.json").write_text(json.dumps(task))
    (case / "metrics.csv").write_bytes(RAW)
    if sidecar is not None:
        (case / "network_counters.json").write_bytes(sidecar)
    manifest = json.dumps({"schema_version": 1, "dataset": "fixture", "n_cases": 1,
                           "case_ids": [TASK["case_id"]]}).encode()
    (root / "manifest.json").write_bytes(manifest)
    output = tmp_path / "predictions.jsonl"
    policy = {**POLICY, "strategy": "sustained_shift", "window_mode": "standard",
              "respect_sample_gaps": True, "packet_counters": enabled}
    run(root, output, hashlib.sha256(manifest).hexdigest(), policy)
    row = json.loads(output.read_text())
    assert row["ranks"] == ["db_cpu"]
    evidence = json.loads(row["reasoning"])
    assert evidence["state"] == "RANKED"
    if enabled:
        assert evidence["counter_input_state"] == "unusable"
        assert evidence["usable_counter_pairs"] == 0


@pytest.mark.parametrize("mode", [None, "trace_failures", "trace_latency"])
@pytest.mark.parametrize("problem", ["missing", "wrong_type", "oversized_field"])
def test_unusable_optional_traces_preserve_valid_metrics(tmp_path, mode, problem):
    root = tmp_path / "tasks"
    case = root / "cases" / TASK["case_id"]
    case.mkdir(parents=True)
    task = {**TASK, "candidate_services": ["api", "db"],
            "files": {"metrics": "metrics.csv", "traces": 42 if problem == "wrong_type" else "traces.csv"}}
    (case / "task.json").write_text(json.dumps(task))
    (case / "metrics.csv").write_bytes(RAW)
    if problem == "oversized_field":
        (case / "traces.csv").write_bytes(
            b"traceID,spanID,parentSpanID,serviceName\nt1,s1,," + b"x" * 200_000 + b"\n"
        )
    manifest = json.dumps({"schema_version": 1, "dataset": "fixture", "n_cases": 1,
                           "case_ids": [TASK["case_id"]]}).encode()
    (root / "manifest.json").write_bytes(manifest)
    output = tmp_path / "predictions.jsonl"
    policy = {**POLICY, "strategy": "dependency_sustained_shift", "window_mode": "standard"}
    if mode:
        policy[mode] = True
    run(root, output, hashlib.sha256(manifest).hexdigest(), policy)
    row = json.loads(output.read_text())
    assert row["ranks"] == ["db_cpu"]
    evidence = json.loads(row["reasoning"])
    assert evidence["state"] == "RANKED"
    assert evidence["trace_edges"] == 0
    expected = "invalid_csv" if problem == "oversized_field" else "unusable"
    assert evidence["trace_input_state"] == expected
    if mode:
        assert evidence["trace_request_input_state"] == expected
        assert evidence["trace_request_edges"] == 0
        assert evidence["trace_request_supported_services"] == 0

    (case / "metrics.csv").unlink()
    rejected = tmp_path / "missing-metrics.jsonl"
    run(root, rejected, hashlib.sha256(manifest).hexdigest(), policy)
    invalid_row = json.loads(rejected.read_text())
    assert invalid_row["ranks"] == []
    assert json.loads(invalid_row["reasoning"])["state"] == "UNUSABLE_CASE"


@pytest.mark.parametrize("base", ["0", "-1e308"])
def test_temporal_overflow_isolated_to_one_metric(base):
    raw = b"time,api_latency-90,db_cpu,db_mem\n" + "".join(
        f"{t},1,{5 if t >= 3 else 1},{'1e308' if t >= 3 else base}\n" for t in range(6)
    ).encode()
    assert rank_case(TASK, raw, POLICY) == (
        ["db_cpu"], {"unusable_indicators": 1, "candidate_indicators": 3},
    )


def test_temporal_relative_floor_avoids_irrelevant_peak_baseline_overflow():
    raw = b"time,api_latency-90,db_cpu,db_mem\n" + "".join(
        f"{t},1,{5 if t >= 3 else 1},{'1e308' if t >= 3 else '1e307'}\n" for t in range(6)
    ).encode()
    assert rank_case(TASK, raw, POLICY) == (
        ["db_mem", "db_cpu"], {"unusable_indicators": 0, "candidate_indicators": 3},
    )


@pytest.mark.parametrize(("post_operation", "expected", "comparable"), [
    ("checkout", "orders_latency", 1),
    ("refund", "cache_latency", 0),
    ("", "cache_latency", 0),
])
def test_request_failure_evidence_compares_like_operations(post_operation, expected, comparable):
    task = {"candidate_indicators": ["orders_latency", "cache_latency"],
            "candidate_services": ["frontend", "orders", "cache"],
            "inject_time": 12, "standard_window": {"start": 0, "end": 23}}
    metrics = ("time,orders_latency,cache_latency\n" + "".join(
        f"{i},{150 if i >= 12 else 100},{154 if i >= 12 else 100}\n" for i in range(24)
    )).encode()
    rows = ["time,traceID,spanID,serviceName,parentSpanID,statusCode,operationName"]
    for i in range(24):
        status, operation = ("0", "checkout") if i < 12 else ("14", post_operation)
        rows.extend([f"{i},t{i},p,frontend,,0,root", f"{i},t{i},c,orders,p,{status},{operation}"])
    raw = ("\n".join(rows) + "\n").encode()
    policy = {**POLICY, "strategy": "dependency_sustained_shift", "window_mode": "standard"}
    assert rank_case(task, metrics, policy, traces_raw=raw)[0][0] == "cache_latency"
    ranks, evidence = rank_case(task, metrics, {**policy, "trace_failures": True}, traces_raw=raw)
    assert ranks[0] == expected
    assert evidence["trace_request_edges"] == comparable


def test_truncated_trace_service_name_does_not_change_the_primary_rank():
    task = {"candidate_indicators": ["orders_latency", "cache_latency"],
            "candidate_services": ["frontend", "orders", "cache"],
            "inject_time": 12, "standard_window": {"start": 0, "end": 23}}
    metrics = ("time,orders_latency,cache_latency\n" + "".join(
        f"{i},{150 if i >= 12 else 100},{154 if i >= 12 else 100}\n" for i in range(24)
    )).encode()
    policy = {**POLICY, "strategy": "dependency_sustained_shift", "window_mode": "standard"}
    trace_prefix = b"traceID,spanID,parentSpanID,serviceName\nt1,p,,cache\nt1,c,p,orders"

    # The prefix cuts through the service token orders-worker.
    whole = trace_prefix + b"-worker\n"
    baseline, _ = rank_case(task, metrics, policy, traces_raw=whole)
    assert baseline[0] == "cache_latency"
    prefix_ranks, meta = rank_case(task, metrics, policy, traces_raw=trace_prefix, trace_complete=False)
    assert prefix_ranks == baseline
    assert meta["trace_edges"] == 0

    # A complete CSV may legally omit the final newline.
    complete_ranks, meta = rank_case(task, metrics, policy, traces_raw=trace_prefix)
    assert complete_ranks[0] == "orders_latency"
    assert meta["trace_edges"] == 1


def test_trace_prefix_keeps_earlier_records_but_omits_unfinished_multiline_record():
    header = b"traceID,spanID,parentSpanID,serviceName\r\n"
    raw = header + b't1,p,,frontend\r\nt1,c,p,cache\r\nt1,d,p,"orders\r\n'
    assert extract_service_dependencies_from_traces(raw, trace_complete=False) == [["frontend", "cache"]]


def test_request_stream_enforces_byte_budget_beyond_initial_size(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import backend.evaluation.rcaeval_blind as blind

    source = tmp_path / "traces.csv"
    source.write_bytes(b"time,traceID,spanID,serviceName,parentSpanID,statusCode\nt1,a,b,api,,0\n")
    # Model a file whose contents outgrew the earlier size observation.
    observed = SimpleNamespace(stat=lambda: SimpleNamespace(st_size=64), open=source.open)
    monkeypatch.setattr(blind, "MAX_REQUEST_TRACE_BYTES", 64)
    diagnostics = {}
    assert blind._read_full_request_trace(observed, ["api"], (0, 1, 2), diagnostics) == (
        "over_budget", [], 0, set(),
    )
    assert diagnostics == {"budget_limit": "bytes"}
