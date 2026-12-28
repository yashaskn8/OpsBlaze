"""Outcome-free controls for lossless redundant metric-clock admission."""
import csv
import hashlib
import json

import pytest

from backend.evaluation.rcaeval_blind import rank_case, run

TASK = {
    "schema_version": 1,
    "case_id": "fixture-clock",
    "dataset": "fixture",
    "inject_time": 3,
    "standard_window": {"start": 0, "end": 5},
    "files": {"metrics": "metrics.csv"},
    "candidate_indicators": ["api_cpu", "db_cpu"],
}
POLICY = {
    "window": 3, "horizon": 3, "persistence": 2,
    "threshold": 2.0, "relative_floor": 0.01, "floor": 0.1,
}
STANDARD = {**POLICY, "strategy": "sustained_shift", "window_mode": "standard"}
GAP_AWARE = {**STANDARD, "respect_sample_gaps": True}


def _metric_table(clock=str, *, duplicate=True, primary=str, count=6, values=None):
    values = values or (lambda i: 1 if i < 3 else 8)
    if duplicate:
        lines = ["time,api_cpu,time,db_cpu"]
        lines.extend(f"{primary(i)},1,{clock(i)},{values(i)}" for i in range(count))
    else:
        lines = ["time,api_cpu,db_cpu"]
        lines.extend(f"{primary(i)},1,{values(i)}" for i in range(count))
    return ("\n".join(lines) + "\n").encode()


def _same_legacy_output(actual, expected):
    ranks, meta = actual
    assert ranks == expected[0]
    diagnostics = meta["metric_clock_diagnostics"]
    assert {k: v for k, v in meta.items() if k != "metric_clock_diagnostics"} == expected[1]
    return diagnostics


@pytest.mark.parametrize("strategy,window_mode", [
    ("temporal", "fixed"),
    ("sustained_shift", "standard"),
    ("sustained_shift", "fixed"),
])
@pytest.mark.parametrize("alias", [False, True])
def test_exact_redundant_clocks_preserve_metric_ranking_and_coverage(strategy, window_mode, alias):
    policy = {**POLICY, "strategy": strategy, "window_mode": window_mode}
    expected = rank_case(TASK, _metric_table(duplicate=False), policy)
    raw = _metric_table(lambda i: str(i) + ".000000")
    if alias:
        raw = raw.replace(b"time,api_cpu,time,db_cpu", b"time,api_cpu,time.1,db_cpu")
    diagnostics = _same_legacy_output(rank_case(TASK, raw, policy), expected)
    assert expected[0] == ["db_cpu"]
    assert diagnostics["row_counts"] == {
        "equal": 6, "primary_only": 0, "missing_primary": 0,
        "both_missing": 0, "conflict": 0,
    }
    assert diagnostics["admitted_window_rows"] == 6
    assert diagnostics["quarantined_rows"] == []
    assert diagnostics["forced_gap_aware"] is False
    expected_receipt = "".join(f"{i + 1}:equal:1\n" for i in range(6)).encode()
    assert diagnostics["row_receipt_sha256"] == hashlib.sha256(expected_receipt).hexdigest()


@pytest.mark.parametrize("policy", [POLICY, STANDARD, GAP_AWARE])
def test_absent_redundant_coordinate_admits_observed_primary_clock(policy):
    raw = _metric_table(lambda i: "" if i == 3 else str(i))
    expected = rank_case(TASK, _metric_table(duplicate=False), policy)
    d = _same_legacy_output(rank_case(TASK, raw, policy), expected)
    assert d["row_counts"]["primary_only"] == 1
    assert d["row_counts"]["equal"] == 5
    assert d["quarantined_rows"] == []
    assert d["admitted_window_rows"] == 6


@pytest.mark.parametrize("primary,secondary,reason", [
    ("3", "6", "conflict"), ("", "3", "missing_primary"), ("", "", "both_missing"),
])
def test_fixed_grid_rejects_unusable_coordinates_without_imputation(primary, secondary, reason):
    raw = _metric_table(
        lambda i: secondary if i == 3 else str(i),
        primary=lambda i: primary if i == 3 else str(i),
    )
    for strategy in ("temporal", "sustained_shift"):
        with pytest.raises(ValueError, match="timestamp|time grid") as err:
            rank_case(TASK, raw, {**POLICY, "strategy": strategy})
        d = err.value.diagnostics
        assert d["row_counts"][reason] == 1
        assert d["quarantined_rows"] == [{"row": 4, "reason": reason}]
        assert d["admitted_window_rows"] == 5
        assert d["required_grid_uncertain"] is True


@pytest.mark.parametrize("primary,secondary,reason", [
    ("4", "999", "conflict"), ("", "4", "missing_primary"), ("", "", "both_missing"),
])
@pytest.mark.parametrize("explicit_gaps", [False, True])
def test_standard_quarantines_rows_and_never_bridges_episodes(primary, secondary, reason, explicit_gaps):
    # Shift requires two consecutive observations. Only t=3 and t=5 are
    # elevated; the corrupted t=4 row is not accepted as evidence. A clean
    # physical clock can independently produce a true persistent shift.
    task = {**TASK, "standard_window": {"start": 0, "end": 6}}
    values = lambda i: 8 if i in (3, 4, 5) else 1
    raw = _metric_table(
        lambda i: secondary if i == 4 else str(i),
        primary=lambda i: primary if i == 4 else str(i),
        count=7, values=values,
    )
    policy = {**STANDARD, "respect_sample_gaps": explicit_gaps}
    single = _metric_table(duplicate=False, count=7, values=values)
    clean = rank_case(task, single, policy)
    assert clean[0] == ["db_cpu"]
    omitted = b"\n".join(line for line in single.splitlines() if not line.startswith(b"4,")) + b"\n"
    expected = rank_case(task, omitted, GAP_AWARE)
    assert expected[0] == []
    actual = rank_case(task, raw, policy)
    d = _same_legacy_output(actual, expected)
    assert d["row_counts"][reason] == 1
    assert d["quarantined_rows"] == [{"row": 5, "reason": reason}]
    assert d["admitted_window_rows"] == 6
    assert d["forced_gap_aware"] is not explicit_gaps
    # No inference from duplicate coordinate or corrupted observation.


def test_gap_aware_rank_retains_legitimate_consecutive_shift_after_conflict():
    # Invalid row is quarantined, but positive consecutive evidence persists.
    task = {**TASK, "standard_window": {"start": 0, "end": 8}}
    raw = _metric_table(lambda i: "999" if i == 4 else str(i), count=9)
    single = _metric_table(duplicate=False, count=9)
    omitted = b"\n".join(line for line in single.splitlines() if not line.startswith(b"4,")) + b"\n"
    expected = rank_case(task, omitted, GAP_AWARE)
    actual = rank_case(task, raw, STANDARD)
    assert expected[0] == ["db_cpu"]
    assert _same_legacy_output(actual, expected)["forced_gap_aware"] is True


@pytest.mark.parametrize("bad_clock", [
    "NaN", "Inf", "3.0000000000000000001", "2.9999999999999999999",
    "3.1", "1e99999999999999999999",
])
@pytest.mark.parametrize("mode", ["fixed", "standard"])
@pytest.mark.parametrize("primary_only", [False, True])
def test_malformed_observed_clock_rejects_table_even_if_other_coordinate_missing(bad_clock, mode, primary_only):
    raw = _metric_table(
        lambda i: ("" if primary_only else bad_clock) if i == 3 else str(i),
        primary=lambda i: (bad_clock if primary_only else "") if i == 3 else str(i),
    )
    with pytest.raises(ValueError, match="invalid metric timestamp"):
        rank_case(TASK, raw, {**POLICY, "strategy": "sustained_shift", "window_mode": mode})


def test_equal_duplicate_clocks_accept_exponents_but_never_round_fractional_seconds():
    exact = _metric_table(lambda i: f"{i}e0")
    _same_legacy_output(rank_case(TASK, exact, POLICY), rank_case(TASK, _metric_table(duplicate=False), POLICY))
    fractional = exact.replace(b"3,1,3e0,8", b"3,1,3.00000000000000000001,8")
    with pytest.raises(ValueError, match="invalid metric timestamp"):
        rank_case(TASK, fractional, POLICY)


def test_duplicate_clock_does_not_relax_other_metric_identity_or_csv_validation():
    equal = _metric_table()
    duplicate_feature = equal.replace(b"db_cpu", b"api_cpu")
    with pytest.raises(ValueError, match="identity"):
        rank_case(TASK, duplicate_feature, POLICY)
    invalid_csv = equal.replace(b"3,1,3,8", b'3,1,3,"8"x')
    with pytest.raises(csv.Error):
        rank_case(TASK, invalid_csv, POLICY)
    triple = equal.replace(b"time,api_cpu,time,db_cpu", b"time,api_cpu,time,db_cpu,time.1")
    with pytest.raises(ValueError, match="header"):
        rank_case(TASK, triple, POLICY)


@pytest.mark.parametrize("raw", [
    _metric_table().replace(b"4,1,4,8", b"3,1,3,8"),
    _metric_table().replace(b"4,1,4,8", b"3,1,999,8"),
    _metric_table().replace(b"3,1,3,8", b"3,1,999,8").replace(b"4,1,4,8", b"3,1,3,8"),
])
def test_duplicate_primary_timestamp_rejected_even_in_quarantined_row(raw):
    with pytest.raises(ValueError, match="duplicate timestamp"):
        rank_case(TASK, raw, STANDARD)


def test_reordered_exact_duplicate_clock_rows_use_timestamp_not_file_order():
    raw = _metric_table()
    lines = raw.splitlines()
    reordered = b"\n".join([lines[0], *reversed(lines[1:])]) + b"\n"
    expected = rank_case(TASK, _metric_table(duplicate=False), POLICY)
    _same_legacy_output(rank_case(TASK, reordered, POLICY), expected)


def test_runner_preserves_every_case_and_fixed_grid_quarantine_receipt(tmp_path):
    ids = ["fixture-clock", "fixture-fixed"]
    manifest = json.dumps({
        "schema_version": 1, "dataset": "fixture", "case_ids": ids, "n_cases": 2,
    }).encode()
    (tmp_path / "manifest.json").write_bytes(manifest)
    for i, cid in enumerate(ids):
        path = tmp_path / "cases" / cid
        path.mkdir(parents=True)
        (path / "task.json").write_text(json.dumps({**TASK, "case_id": cid}))
        (path / "metrics.csv").write_bytes(_metric_table(lambda j, i=i: "999" if i == 0 and j == 3 else str(j)))
    out = tmp_path / "predictions.jsonl"
    run(tmp_path, out, hashlib.sha256(manifest).hexdigest(), POLICY)
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    assert [row["case_id"] for row in rows] == ids
    assert rows[0]["ranks"] == []
    bad = json.loads(rows[0]["reasoning"])
    assert bad["state"] == "UNUSABLE_CASE"
    assert bad["metric_clock_diagnostics"]["row_counts"]["conflict"] == 1
    assert bad["metric_clock_diagnostics"]["quarantined_rows"] == [{"row": 4, "reason": "conflict"}]
    assert rows[1]["ranks"] == ["db_cpu"]
    assert json.loads(rows[1]["reasoning"])["state"] == "RANKED"


def test_fixed_irrelevant_conflict_does_not_change_admitted_grid_scoring():
    task = {**TASK, "standard_window": {"start": 0, "end": 7}}
    raw = _metric_table(lambda i: "999" if i == 7 else str(i), count=8)
    policy = {**POLICY, "strategy": "sustained_shift"}
    expected = rank_case(task, _metric_table(duplicate=False, count=8), policy)
    actual = rank_case(task, raw, policy)
    d = _same_legacy_output(actual, expected)
    assert d["quarantined_rows"] == [{"row": 8, "reason": "conflict"}]
    assert d["required_grid_uncertain"] is False
    assert d["forced_gap_aware"] is False


def test_full_redundant_table_cannot_hide_duplicate_clock_outside_requested_grid():
    raw = _metric_table(count=8).replace(b"7,1,7,8", b"6,1,999,8")
    with pytest.raises(ValueError, match="duplicate timestamp"):
        rank_case(TASK, raw, POLICY)
