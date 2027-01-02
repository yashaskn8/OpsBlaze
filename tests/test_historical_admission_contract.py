"""Pure data-contract tests: no source admission, network or response behavior."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta, timezone, tzinfo

import pytest

from backend.investigator.historical_admission import (
    build_historical_admission_receipt,
    project_historical_admission_receipt,
)

STATES = ("ADMITTED_FRESH", "STALE", "MISSING", "UNAVAILABLE", "CORRUPTED",
          "INVALID_ENVELOPE", "CONFLICTING_IDENTITY", "INVALID_IDENTITY", "UNCLASSIFIED")
ORIGINAL_EVALUATION = datetime(2027, 1, 2, 17, 10, 43, 629497, tzinfo=UTC)


def ledger(total=3, fresh=3, routed=0):
    counts = dict.fromkeys(STATES, 0)
    counts.update(ADMITTED_FRESH=fresh, STALE=total - fresh)
    return {
        "scope": "SUPPLIED_RECORD_ENVELOPES_ONLY_NOT_DIAGNOSTIC_COVERAGE",
        "counting_unit": "SUPPLIED_RECORDS_NOT_UNIQUE_OR_INDEPENDENT_OBSERVATIONS",
        "total_supplied_records": total,
        "admitted_fresh_records": fresh,
        "withheld_records": total - fresh,
        "exclusive_admission_counts": counts,
        "by_source_kind": {"timeseries_metrics": {"ADMITTED_FRESH": fresh}},
        "conflicting_rows_also_corrupted": 0,
        "ordinary_analysis_fresh_records": fresh - routed,
        "separately_routed_request_trace_records": routed,
        "admission_state": ("NO_RECORDS_SUPPLIED" if not total else
                            "NO_FRESH_ENVELOPE_ADMITTED" if not fresh else
                            "ALL_SUPPLIED_ENVELOPES_ADMITTED" if fresh == total else
                            "PARTIAL_ENVELOPE_ADMISSION"),
        "required_telemetry_coverage": "NOT_ESTABLISHED_BY_ADMISSION_LEDGER",
        "source_authenticity": "NOT_ESTABLISHED_BY_ADMISSION_LEDGER",
        "causal_certification": "NOT_ESTABLISHED_BY_ADMISSION_LEDGER",
    }


@pytest.mark.parametrize("total,fresh,routed", [(0, 0, 0), (3, 0, 0), (3, 3, 0),
                                               (4, 4, 0), (4, 3, 2), (1_000_000, 0, 0)])
def test_valid_aggregate_states_round_trip_without_raw_source_fields(total, fresh, routed):
    source = ledger(total, fresh, routed)
    result = build_historical_admission_receipt(source, ORIGINAL_EVALUATION)
    assert result is not None
    assert result == project_historical_admission_receipt(result)
    assert result["version"] == "historical-admission-v1"
    assert result["evaluated_at"] == "2027-01-02T17:10:43.629497+00:00"
    assert result["total_supplied_records"] == total
    assert result["admitted_fresh_records"] == fresh
    assert result["ordinary_analysis_fresh_records"] == fresh - routed
    assert result["separately_routed_request_trace_records"] == routed
    assert set(result) == ((set(source) - {
        "by_source_kind", "conflicting_rows_also_corrupted"}) | {"version", "evaluated_at"})
    source["exclusive_admission_counts"]["ADMITTED_FRESH"] = 123
    assert result["exclusive_admission_counts"]["ADMITTED_FRESH"] == fresh
    projected = project_historical_admission_receipt(result)
    result["exclusive_admission_counts"]["ADMITTED_FRESH"] = 321
    assert projected["exclusive_admission_counts"]["ADMITTED_FRESH"] == fresh


@pytest.mark.parametrize("field,value", [
    ("total_supplied_records", True),
    ("total_supplied_records", -1),
    ("total_supplied_records", 1_000_001),
    ("total_supplied_records", 4),
    ("admitted_fresh_records", 2),
    ("admitted_fresh_records", 3.0),
    ("withheld_records", 1),
    ("ordinary_analysis_fresh_records", 2),
    ("separately_routed_request_trace_records", 1),
    ("admission_state", "NO_FRESH_ENVELOPE_ADMITTED"),
    ("source_authenticity", "ESTABLISHED"),
    ("causal_certification", "ESTABLISHED"),
    ("required_telemetry_coverage", "ESTABLISHED"),
    ("counting_unit", "DISTINCT_EVIDENCE"),
    ("scope", "LIVE"),
])
def test_invalid_accounting_is_absent_on_build_and_projection(field, value):
    source = ledger()
    valid = build_historical_admission_receipt(source, ORIGINAL_EVALUATION)
    source[field] = value
    assert build_historical_admission_receipt(source, ORIGINAL_EVALUATION) is None
    valid[field] = value
    assert project_historical_admission_receipt(valid) is None


@pytest.mark.parametrize("change", [
    lambda c: c.pop("STALE"),
    lambda c: c.update(OTHER=0),
    lambda c: c.update(STALE=True),
    lambda c: c.update(STALE=-1),
    lambda c: c.update(STALE=1),
    lambda c: c.update(ADMITTED_FRESH=2, STALE=1),
])
def test_invalid_exclusive_category_accounting_rejected(change):
    source = ledger()
    valid = build_historical_admission_receipt(source, ORIGINAL_EVALUATION)
    change(source["exclusive_admission_counts"])
    assert build_historical_admission_receipt(source, ORIGINAL_EVALUATION) is None
    change(valid["exclusive_admission_counts"])
    assert project_historical_admission_receipt(valid) is None


class NoOffset(tzinfo):
    def utcoffset(self, dt):
        return None


@pytest.mark.parametrize("stamp", [None, "", 0, ORIGINAL_EVALUATION.replace(tzinfo=None),
                                   ORIGINAL_EVALUATION.replace(tzinfo=NoOffset())])
def test_explicit_real_evaluation_requires_aware_datetime(stamp):
    assert build_historical_admission_receipt(ledger(), stamp) is None


@pytest.mark.parametrize("stamp", ["2027-01-02T17:10:43.629497", "2027-01-02T17:10:43Z",
                                   "2027-01-02T22:40:43.629497+05:30",
                                   "2027-01-02 17:10:43.629497+00:00",
                                   "2027-01-02T17:10:43.000000+00:00", "bad", None, True])
def test_persisted_timestamp_must_be_canonical_utc(stamp):
    valid = build_historical_admission_receipt(ledger(), ORIGINAL_EVALUATION)
    valid["evaluated_at"] = stamp
    assert project_historical_admission_receipt(valid) is None


def test_explicit_offset_is_normalized_without_replacing_original_time():
    source = ORIGINAL_EVALUATION.astimezone(timezone(timedelta(hours=5, minutes=30)))
    assert build_historical_admission_receipt(ledger(), source) == (
        build_historical_admission_receipt(ledger(), ORIGINAL_EVALUATION))


def test_missing_legacy_unknown_version_and_extra_persisted_fields_remain_absent():
    assert project_historical_admission_receipt(None) is None
    assert project_historical_admission_receipt({}) is None
    assert build_historical_admission_receipt(None, ORIGINAL_EVALUATION) is None
    valid = build_historical_admission_receipt(ledger(), ORIGINAL_EVALUATION)
    assert project_historical_admission_receipt({**valid, "version": "historical-admission-v2"}) is None
    # Raw evidence (or a fabricated diagnostic assertion) cannot become part
    # of the passive model. Invalid stored schemas are not reconstructed.
    assert project_historical_admission_receipt({**valid, "private_details": "extra"}) is None
    partial = deepcopy(valid)
    del partial["ordinary_analysis_fresh_records"]
    assert project_historical_admission_receipt(partial) is None
