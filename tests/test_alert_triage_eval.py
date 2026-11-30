import pytest

from backend.evaluation.alert_triage_eval import canonical_digest, evaluate, read_json


def fixtures():
    expected = ["REVIEW_FIRING", "REVIEW_METRICS", "INSUFFICIENT_TELEMETRY", "NO_ACTIVE_ALERTS"]
    choices = ["REVIEW_FIRING", "NO_ACTIVE_ALERTS", "ABSTAIN", "NO_ACTIVE_ALERTS"]
    refs = ["REVIEW_FIRING", "NO_ACTIVE_ALERTS", "INSUFFICIENT_TELEMETRY", "NO_ACTIVE_ALERTS"]
    oracle, reports = [], []
    for i, (label, decision, reference) in enumerate(zip(expected, choices, refs, strict=True)):
        key = f"{i:064x}"
        oracle.append({"snapshot_sha256": key, "expected": label})
        reports.append({"schema_version": 1, "scope": "READ_ONLY_OPERATOR_TRIAGE", "snapshot_sha256": key,
                        "model": "test-model", "status": "FAILED_CLOSED" if i == 2 else "COMPLETED",
                        "decision": decision, "reference_decision": reference,
                        "reference_agreement": None if i == 2 else decision == reference})
    return oracle, reports


def test_independent_label_agreement_counts_false_reassurance_and_failures():
    oracle, reports = fixtures()
    result = evaluate(oracle, reports, canonical_digest(oracle))
    assert result["accuracy"] == 0.5 and result["reported_reference_accuracy"] == 0.75
    assert result["coverage"] == 0.75 and result["selective_accuracy"] == pytest.approx(2 / 3)
    assert result["counts"]["false_no_alerts"] == result["counts"]["failed"] == 1
    assert result["counts"]["reference_only_correct"] == 1
    assert result["promotion_eligible"] is False
    assert result["by_expected"]["REVIEW_METRICS"]["correct"] == 0


@pytest.mark.parametrize("change", ["oracle_changed", "missing", "duplicate", "unknown", "mixed_model",
                                    "failure_decision", "agreement", "oracle_duplicate", "oracle_extra"])
def test_invalid_evaluation_rejected(change):
    oracle, reports = fixtures()
    pin = canonical_digest(oracle)
    if change == "oracle_changed":
        oracle[0]["expected"] = "REVIEW_PENDING"
    elif change == "missing":
        reports.pop()
    elif change == "duplicate":
        reports[1] = reports[0]
    elif change == "unknown":
        reports[0]["snapshot_sha256"] = "f" * 64
    elif change == "mixed_model":
        reports[0]["model"] = "other"
    elif change == "failure_decision":
        reports[2]["decision"] = "NO_ACTIVE_ALERTS"
    elif change == "agreement":
        reports[0]["reference_agreement"] = False
    elif change == "oracle_duplicate":
        oracle[1] = oracle[0]
        pin = canonical_digest(oracle)
    else:
        oracle[0]["candidate_decision"] = "REVIEW_FIRING"
        pin = canonical_digest(oracle)
    with pytest.raises(ValueError):
        evaluate(oracle, reports, pin)


def test_total_abstention_not_perfect_accuracy():
    oracle, reports = fixtures()
    for row in reports:
        row.update(status="COMPLETED", decision="ABSTAIN", reference_agreement=False)
    result = evaluate(oracle, reports, canonical_digest(oracle))
    assert result["accuracy"] == result["coverage"] == 0
    assert result["selective_accuracy"] is None


def test_duplicate_json_keys_rejected(tmp_path):
    path = tmp_path / "input.json"
    path.write_text('{"expected":"REVIEW_FIRING","expected":"NO_ACTIVE_ALERTS"}')
    with pytest.raises(ValueError, match="duplicate"):
        read_json(path)
