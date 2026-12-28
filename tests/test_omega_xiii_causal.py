"""Causal scorer controls and independent benchmark accounting, without service identity priors."""

import pytest

from backend.evaluation.causal_rca_engine import (
    CausalEngineConfig,
    _directional_peer_residual,
    rank_causal_case,
)
from scripts.qualify_omega_xiii_causal import measure, paired


def signals(entries):
    return {col: score for _, col, _, score, _ in _directional_peer_residual(entries)}


def row(svc, score, sign, sensor="a"):
    return svc, svc + "_" + sensor, "signal", score, 0, sign


def test_missing_and_opposite_peers_do_not_erase_real_root():
    assert signals([row("x", 10, 1), row("y", 7, 1)])["x_a"] == 10
    assert (
        signals([row("x", 10, 1), row("y", 9, -1), row("z", 8, -1), row("w", 7, -1)])[
            "x_a"
        ]
        == 10
    )
    assert (
        signals([row("x", 10, 1), row("y", 0, 0), row("z", 0, 0), row("w", 0, 0)])[
            "x_a"
        ]
        == 10
    )


def test_independent_directional_common_mode_is_bounded_and_not_self_voting():
    base = [row("a", 12, 1), row("b", 8, 1), row("c", 8, 1), row("d", 8, 1)]
    s = signals(base)
    assert 6 <= s["a_a"] < 12
    assert 4 <= s["b_a"] < 8
    # More aliases on one host are still a single peer entity.
    assert signals(base + [row("c", 8, 1, "b")])["a_a"] == s["a_a"]
    assert signals(list(reversed(base))) == s


def test_sensor_multiplicity_is_not_a_fleet_and_opposite_signs_are_retained():
    s = signals(
        [
            row("a", 11, 1),
            row("b", 10, 1, "one"),
            row("b", 9, 1, "two"),
            row("b", 8, 1, "three"),
        ]
    )
    assert s["a_a"] == 11


def test_v6_keeps_empty_evidence_uncertain_and_does_not_change_incumbents():
    assert not CausalEngineConfig.omega_xi_v4().enable_directional_peer_control
    assert not CausalEngineConfig.omega_xii_v5().enable_directional_peer_control
    assert CausalEngineConfig.omega_xiii_v6().enable_directional_peer_control
    r = rank_causal_case(
        candidates=["one", "two"],
        series_by_column={},
        config=CausalEngineConfig.omega_xiii_v6(),
    )
    assert r["abstain"] and r["confidence"] == 0


def test_accounting_abstains_are_not_hits():
    def r(rank, abstain):
        return {
            "rank": rank,
            "abstain": abstain,
            "confidence": 0.5,
            "in_candidates": True,
        }

    s = measure([r(1, True), r(2, True), r(1, False), r(3, False)])
    assert (
        s["forced_top1_hits"] == 2
        and s["actionable_top1_hits"] == 1
        and s["actionable_top3_hits"] == 2
    )
    assert (
        s["actionable_mrr_all_cases"] == pytest.approx((1 + 1 / 3) / 4)
        and s["coverage"] == 0.5
    )
    with pytest.raises(ValueError, match="duplicate"):
        paired([{"case_id": "a"}, {"case_id": "a"}], [{"case_id": "b"}])


@pytest.mark.parametrize(
    "input_value", [float("nan"), float("inf"), "3", True, 10**200]
)
def test_nonfinite_or_untrusted_metric_does_not_become_evidence(input_value):
    with pytest.raises(ValueError, match="finite"):
        rank_causal_case(
            candidates=["one"],
            series_by_column={"one_queue": ([1] * 5, [1] * 4 + [input_value])},
            config=CausalEngineConfig.omega_xiii_v6(),
        )


def test_duplicate_entities_and_precomputed_bypass_rejected():
    with pytest.raises(ValueError, match="duplicated"):
        rank_causal_case(
            candidates=["one", "one"],
            series_by_column={},
            config=CausalEngineConfig.omega_xiii_v6(),
        )
    with pytest.raises(ValueError, match="precomputed"):
        rank_causal_case(
            candidates=["one"],
            series_by_column={},
            precomputed_metrics=({}, {}),
            config=CausalEngineConfig.omega_xiii_v6(),
        )


def test_longest_delimited_owner_and_bounds():
    from backend.evaluation.causal_evidence_contract import (
        MAX_WINDOW,
        resolve_metric_entity,
    )

    assert resolve_metric_entity("app_blue_cpu", {"app", "app_blue"}) == "app_blue"
    assert resolve_metric_entity("app_blue", {"app", "app_blue"}) == "app_blue"
    assert resolve_metric_entity("app2_cpu", {"app"}) is None
    with pytest.raises(ValueError, match="window"):
        rank_causal_case(
            candidates=["one"],
            series_by_column={"one_queue": ([1] * (MAX_WINDOW + 1), [])},
            config=CausalEngineConfig.omega_xiii_v6(),
        )
    cyclic = {}
    cyclic["cycle"] = cyclic
    with pytest.raises(ValueError, match="budget"):
        rank_causal_case(
            candidates=["one"],
            series_by_column={},
            trace_v2=cyclic,
            config=CausalEngineConfig.omega_xiii_v6(),
        )


def test_pairwise_ranker_ignores_names_and_rejects_missing_truth():
    from backend.evaluation.relative_causal_ranker import (
        N_FEATURES,
        candidate_features,
        fit_ranker,
    )

    with pytest.raises(ValueError, match="training comparisons"):
        fit_ranker([({"a": (0.0,) * N_FEATURES}, "missing")])
    a = {"x_cpu": ([1] * 6, [9] * 6), "y_cpu": ([1] * 6, [1] * 6)}
    b = {"new_cpu": a["x_cpu"], "other_cpu": a["y_cpu"]}
    orig = candidate_features(["x", "y"], a, ["y", "x"])
    new = candidate_features(["new", "other"], b, ["other", "new"])
    assert orig["x"] == new["new"] and orig["y"] == new["other"]
    mdl = fit_ranker([(orig, "x"), (new, "new")])
    assert mdl.rank(orig, ["y", "x"])[0] == ["x", "y"]
    assert mdl.rank(new, ["other", "new"])[0] == ["new", "other"]
    assert mdl.rank({"x": (0.0,) * N_FEATURES, "y": (0.0,) * N_FEATURES}, ["y", "x"])[1]


def test_date_crossfit_never_trains_on_target_date():
    from backend.evaluation.relative_causal_ranker import N_FEATURES
    from scripts.replay_omega_xiii_causal import crossfit

    def ex(date):
        return {
            "case": {
                "case_id": date,
                "system": "fixture",
                "date": date,
                "fault": "unknown",
                "root": "a",
                "candidates": ["a", "b"],
                "telemetry_counts": {},
            },
            "incumbent": ["b", "a"],
            "features": {"a": (1.0,) * N_FEATURES, "b": (0.0,) * N_FEATURES},
        }

    rows, folds = crossfit([ex("first"), ex("second"), ex("third")])
    assert len(rows) == 3 and len(folds) == 3
    for fold in folds:
        assert fold["test_date"] not in fold["train_dates"]
        assert set(fold["test_case_ids"]).isdisjoint(fold["train_case_ids"])
    with pytest.raises(ValueError, match="repeated"):
        crossfit([ex("first"), ex("first")])


def test_unsupported_winner_abstains_without_reordering_incumbent():
    from backend.evaluation.relative_causal_ranker import (
        N_FEATURES,
        EvidenceRanker,
        candidate_features,
    )

    mdl = EvidenceRanker((-1.0,) + (0.0,) * (N_FEATURES - 1))
    observed = (0.8,) + (0.0,) * (N_FEATURES - 2) + (1.0,)
    missing = (0.0,) * N_FEATURES
    inc = ["observed", "missing"]
    assert mdl.rank({"observed": observed, "missing": missing}, inc) == (inc, True, 0.0)
    # Measured stability is distinguishable from no measurement; neither alone supports attribution.
    feats = candidate_features(inc, {"observed_cpu": ([1.0] * 6, [1.0] * 6)}, inc)
    assert feats["observed"][:-1] == feats["missing"][:-1]
    assert feats["observed"][-1] > feats["missing"][-1]
    negative_anchor = EvidenceRanker((0.0,) * (N_FEATURES - 1) + (-1.0,))
    assert negative_anchor.rank(feats, inc) == (inc, True, 0.0)


def test_typed_capacity_requires_unique_sustained_witness():
    from backend.evaluation.capacity_witness import (
        apply_capacity_witness,
        capacity_witnesses,
    )

    c = ["a", "b"]
    low = [10.0] * 15
    high = [93.0] * 10
    stable = [10.0] * 10
    data = {"a_cpu_percent": (low, stable), "b_cpu_percent": (low, high)}
    w = capacity_witnesses(c, data)
    assert apply_capacity_witness(c, w)[0] == ["b", "a"]
    assert w["b"].family == "explicit_percent"
    data["a_cpu_percent"] = (low, high)
    assert apply_capacity_witness(c, capacity_witnesses(c, data)) == (c, None)
    assert not capacity_witnesses(
        c, {"b_cpu_percent": (low, [98.0] + stable[:-1]), "a_cpu_used": (low, high)}
    )
    assert not capacity_witnesses(
        c, {"b_cpu_percent": (low[:-1], high), "a_cpu_percent": ([95.0] * 15, high)}
    )
    # Match each gauge to its own capacity, never to another entity, unit, or named sensor.
    used = {
        "a_Memory_Used": (low, high),
        "a_Memory_Total": ([100.0] * 15, [100.0] * 10),
    }
    assert capacity_witnesses(c, used)["a"].family == "matched_capacity_ratio"
    assert not capacity_witnesses(
        c, {"a_Memory_Used": (low, high), "b_Memory_Total": used["a_Memory_Total"]}
    )
    assert not capacity_witnesses(
        c,
        {
            "a_Memory_Used_bytes": (low, high),
            "a_Memory_Total_pages": used["a_Memory_Total"],
        },
    )


def test_guarded_shortlist_preserves_membership_and_refuses_unknown_or_abstaining_choice():
    from backend.evaluation.shortlist_policy import guarded_shortlist

    before = ["api", "cache", "db"]
    assert guarded_shortlist(before, "db", proposer_abstains=False) == (
        "db",
        "api",
        "cache",
    )
    assert guarded_shortlist(before, "db", proposer_abstains=True) == tuple(before)
    assert guarded_shortlist(before, "network", proposer_abstains=False) == tuple(
        before
    )
    assert before == ["api", "cache", "db"]
    with pytest.raises(ValueError):
        guarded_shortlist(["a", "a"], "a", proposer_abstains=False)
    with pytest.raises(ValueError):
        guarded_shortlist(["a"], None, proposer_abstains=1)


@pytest.mark.parametrize(
    "key,value",
    [
        ("rank", -1),
        ("rank", True),
        ("rank", 999),
        ("confidence", float("nan")),
        ("abstain", "false"),
    ],
)
def test_report_rejects_malformed_claims(key, value):
    from scripts.qualify_omega_xiii_causal import measure

    with pytest.raises(ValueError):
        measure(
            [
                {
                    "rank": 1,
                    "candidate_count": 2,
                    "confidence": 0.5,
                    "abstain": False,
                    "in_candidates": True,
                    key: value,
                }
            ]
        )


def test_exact_roster_hash_mismatch_is_not_paired_despite_same_size():
    from scripts.qualify_omega_xiii_causal import paired

    with pytest.raises(ValueError, match="candidate-set"):
        paired(
            [{"case_id": "one", "candidate_set_sha256": "a"}],
            [{"case_id": "one", "candidate_set_sha256": "b"}],
        )


def test_proof_builder_rejects_missing_source_digest_or_date_leak():
    import copy

    from scripts.report_omega_xiii_causal import (
        PROOFS,
        read,
        validate_source_population,
    )

    raw = read(PROOFS / "replay_metrics_all5.json")
    validate_source_population(raw)
    changed = copy.deepcopy(raw)
    changed["raw_input_sha256"].pop(next(iter(changed["raw_input_sha256"])))
    with pytest.raises(ValueError, match="digest"):
        validate_source_population(changed)
    changed = copy.deepcopy(raw)
    f = changed["pairwise_folds"][0]
    f["train_case_ids"].append(f["test_case_ids"][0])
    with pytest.raises(ValueError, match="leakage"):
        validate_source_population(changed)


def test_local_leaf_errors_outrank_a_larger_remote_symptom_storm():
    # Observational fixture; proves direction handling, not real causal identification.
    c = ["caller", "store"]
    root = {
        "novel_err_idf_score": 12,
        "novel_err_unique_count": 5,
        "local_internal_err_delta": 24,
    }
    remote = {
        "novel_err_idf_score": 18,
        "novel_err_unique_count": 1,
        "remote_client_err_delta": 100,
        "local_internal_err_delta": 0,
    }
    base = {"pre_spans": 120, "post_spans": 110, "local_leaf_pre_errors": 0}
    for names in (c, ["replacement_1", "replacement_2"]):
        caller, store = names
        out = rank_causal_case(
            candidates=names,
            series_by_column={},
            log_v2={caller: remote, store: root},
            trace_v2={
                "service_stats": {
                    store: {
                        **base,
                        "local_leaf_post_errors": 25,
                        "propagated_post_errors": 0,
                    },
                    caller: {
                        **base,
                        "local_leaf_post_errors": 0,
                        "propagated_post_errors": 25,
                    },
                }
            },
            config=CausalEngineConfig.omega_xiii_v6(),
        )
        assert out["ranking"] == [store, caller] and out["abstain"] is False


def test_forward_holdout_checks_length_and_content_for_git_and_lfs(tmp_path):
    import hashlib

    from scripts.forward_omega_xiii_causal import verified_held_sha

    file = tmp_path / "metric.csv"
    data = b"ts,value\n0,1\n"
    file.write_bytes(data)
    size = len(data)
    strong = hashlib.sha256(data).hexdigest()
    git = hashlib.sha1(
        b"blob " + str(size).encode() + b"\0" + data, usedforsecurity=False
    ).hexdigest()
    assert (
        verified_held_sha(
            file, {"bytes": size, "sha256": strong, "git_blob_oid": "pointer-not-raw"}
        )
        == strong
    )
    assert (
        verified_held_sha(file, {"bytes": size, "sha256": None, "git_blob_oid": git})
        == strong
    )
    for k, bad in (("bytes", size + 1), ("git_blob_oid", "other")):
        receipt = {"bytes": size, "sha256": None, "git_blob_oid": git, k: bad}
        with pytest.raises(ValueError):
            verified_held_sha(file, receipt)


def test_baseline_without_calibrator_does_not_get_a_zero_confidently_wrong_claim():
    from scripts.qualify_omega_xiii_causal import measure
    from scripts.report_omega_xiii_causal import PROOFS, compact, read

    o = compact(read(PROOFS / "replay_metrics_all5.json"))
    assert measure(o["per_case"]["baro_style"])["confidently_wrong_at_0_8"] is None


@pytest.mark.parametrize(
    "row",
    [
        {"log_drop_ratio": "NaN"},
        {"novel_err_unique_count": True},
        {"anomalous_traffic_drop": "false"},
        {"first_novel_err_onset_s": "Infinity"},
    ],
)
def test_text_and_booleans_are_never_coerced_to_ranking_evidence(row):
    with pytest.raises(ValueError, match="RCA evidence"):
        rank_causal_case(
            candidates=["a"],
            series_by_column={},
            log_v2={"a": row},
            config=CausalEngineConfig.omega_xiii_v6(),
        )


def test_unbound_change_cannot_be_used_as_correlated_local_evidence():
    with pytest.raises(ValueError, match="outside candidate"):
        rank_causal_case(
            candidates=["a"],
            series_by_column={},
            change_services={"absent"},
            config=CausalEngineConfig.omega_xiii_v6(),
        )


def test_json_exponent_overflow_is_rejected_not_qualified(tmp_path):
    from scripts.report_omega_xiii_causal import read

    p = tmp_path / "bad.json"
    p.write_text('{"weight":1e9999}')
    with pytest.raises(ValueError, match="finite"):
        read(p)


def test_negative_span_count_is_not_evidence():
    with pytest.raises(ValueError, match="evidence count"):
        rank_causal_case(
            candidates=["a"],
            series_by_column={},
            trace_v2={"service_stats": {"a": {"post_spans": -1}}},
            config=CausalEngineConfig.omega_xiii_v6(),
        )


def test_frozen_download_rejects_truncation_and_misreported_digest_without_overwriting(
    tmp_path, monkeypatch
):
    import hashlib

    from scripts import openrca_input_integrity as io

    expected = b"complete"
    sha = hashlib.sha256(expected).hexdigest()
    monkeypatch.setattr(
        io, "_known", lambda: {"fixture": {"sha256": sha, "bytes": len(expected)}}
    )
    url = io.PREFIX + "fixture"
    dest = tmp_path / "metric.csv"
    dest.write_bytes(b"previous")
    for body, reported in ((b"short", sha), (b"wrong!!!", sha), (expected, "wrong")):

        def fetch(_url, path, content=body, claim=reported):
            path.write_bytes(content)
            return claim

        with pytest.raises(io.OpenRCAInputError):
            io.checked_fetch(fetch, url, dest)
        assert dest.read_bytes() == b"previous" and list(tmp_path.iterdir()) == [dest]

    def complete(_url, path):
        path.write_bytes(expected)
        return sha

    assert (
        io.checked_fetch(complete, url, dest) == sha and dest.read_bytes() == expected
    )


def test_frozen_telecom_day_never_swallows_missing_source_and_record_cache_is_checked(
    tmp_path,
):
    from scripts.openrca_input_integrity import OpenRCAInputError
    from scripts.run_titan_omega_xi_openrca import (
        _extract_telecom_date_cases,
        _load_records_for_date,
    )

    def unavailable(_url, _path):
        raise OSError("temporarily missing")

    with pytest.raises(OpenRCAInputError, match="unavailable"):
        _extract_telecom_date_cases("2020_05_22", [], tmp_path, fetch=unavailable)
    (tmp_path / "Telecom_record.csv").write_text("header,only\n")
    with pytest.raises(OpenRCAInputError, match="length"):
        _load_records_for_date("Telecom", "2020_05_22", tmp_path)


@pytest.mark.parametrize(
    "trace",
    [
        {"edges_v2": [True]},
        {"edges_v2": {}},
        {"edges": [("a",)]},
        {"edges": [({}, "b")]},
        {"edges_v2": [{"caller": "a", "callee": False}]},
        {"edges_v2": [{"caller": "a", "callee": "b", "lat_ratio": "hot"}]},
        {"edges_v2": [{"caller": "a", "callee": "b", "lat_ratio": -1}]},
        {"edges_v2": [{"caller": "a", "callee": "b", "call_drop_ratio": 1.1}]},
        {"edges_v2": [{"caller": "a", "callee": "b", "post_err_calls": True}]},
        {
            "edges_v2": [
                {"caller": "a", "callee": "b", "post_err_calls": 2, "post_calls": 1}
            ]
        },
        {
            "edges_v2": [
                {"caller": "a", "callee": "b", "post_calls": 1},
                {"caller": "a", "callee": "b", "post_calls": 3},
            ]
        },
        {"service_stats": {"a": {"pre_p90_us": "100"}}},
        {"service_stats": {"a": {"post_p90_us": -1}}},
    ],
)
def test_research_scorer_rejects_ambiguous_directed_telemetry(trace):
    with pytest.raises(ValueError, match="RCA"):
        rank_causal_case(
            candidates=["a", "b"],
            series_by_column={},
            trace_summary=trace,
            config=CausalEngineConfig.omega_xiii_v6(),
        )


def test_research_scorer_preserves_repeated_trace_and_real_postincident_growth():
    import copy

    edge = {
        "caller": "a",
        "callee": "external",
        "post_calls": 9,
        "pre_calls": 3,
        "call_drop_ratio": -2,
    }
    trace = {
        "service_stats": {"a": {"pre_p90_us": 0.0, "post_p90_us": 2}},
        "edges": [["a", "external"]],
        "edges_v2": [edge],
    }

    def rank(x):
        return rank_causal_case(
            candidates=["a"],
            series_by_column={},
            trace_v2=x,
            config=CausalEngineConfig.omega_xiii_v6(),
        )

    twice = copy.deepcopy(trace)
    twice["edges_v2"].append(dict(edge))
    original = copy.deepcopy(twice)
    assert rank(trace)["ranking"] == rank(twice)["ranking"]
    assert twice == original
    with pytest.raises(ValueError, match="count"):
        rank_causal_case(
            candidates=["a"],
            series_by_column={},
            log_summary={"a": {"novel_post_error_samples": "3"}},
            config=CausalEngineConfig.omega_xiii_v6(),
        )


def test_deployment_witness_requires_independent_siblings_and_a_measured_source():
    from backend.evaluation.deployment_witness import reorder

    for host, one, two in (("host", "one", "two"), ("renamed_7", "x_0", "y_0")):
        edges = [(host, one), (host, two)]
        hot = ([10.0] * 8, [30.0] * 8)
        quiet = ([10.0] * 8, [10.0] * 8)
        three = [one, host, two]
        x = {key + "_latency": hot for key in (host, one, two)}
        assert reorder(three, x, edges)[0] == [host, one, two]
        x.pop(host + "_latency")
        assert reorder(three, x, edges) == (three, None)
        x[host + "_latency"] = quiet
        x[two + "_latency"] = quiet
        assert reorder([host, one, two], x, edges)[0] == [one, host, two]
        x.pop(two + "_latency")
        assert reorder([host, one, two], x, edges) == ([host, one, two], None)
        with pytest.raises(ValueError, match="ownership"):
            reorder(three, x, [*edges, ("ambiguous", one)])
        with pytest.raises(ValueError, match="layer"):
            reorder(three, x, [*edges, (one, "deeper")])


def test_shortlist_qualification_rejects_same_cardinality_membership_drift(
    tmp_path, monkeypatch
):
    import json

    from scripts import report_omega_xiii_causal as report

    path = report.PROOFS / "shortlist_exposed_metric_43.json"
    obj = report.read(path)
    monkeypatch.setattr(report, "ROOT", tmp_path)
    p = tmp_path / "study.json"
    row = obj["per_case"]["baro_guarded"][0]
    row["top3"] = [*row["top3"][:-1], "different-observed-or-unobserved-entity"]
    p.write_text(json.dumps(obj))
    with pytest.raises(ValueError, match="conserved"):
        report.qualify_shortlist(p, "exposed_metric_43", 43)
