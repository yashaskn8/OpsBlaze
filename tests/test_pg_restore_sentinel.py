"""G3 restore regression: a pending Temporal intent must remain replayable."""

from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

import pytest

from backend.workers.dispatcher import workflow_id
from scripts.pg_restore_smoke import require_clean_restored_start, validate_pending_restore, verify


def pending_fixture():
    tenant = "ci-pending-sentinel"
    incident_id = uuid4()
    available = datetime.now(timezone.utc).replace(microsecond=0)
    expected = {
        "outbox_id": 42,
        "incident_id": str(incident_id),
        "available_at": available.isoformat(),
        "workflow_id": workflow_id(tenant, incident_id),
    }
    found = (
        42, incident_id, "START_WORKFLOW", 2, None, None, None,
        available, expected["workflow_id"],
    )
    return found, expected


def test_pending_intent_stays_replayable_and_stable_after_restore():
    found, expected = pending_fixture()
    validate_pending_restore(found, expected)


@pytest.mark.parametrize("failure", [
    "lost_row", "changed_id", "changed_incident", "changed_kind",
    "retry_reset", "retry_increased", "boolean_retry", "premature_delivery",
    "dead_lettered", "invented_signal_payload", "missing_eligibility",
    "naive_timestamp", "changed_eligibility", "changed_workflow_id",
    "changed_expected_workflow",
])
def test_restore_sentinel_rejects_corrupt_or_prematurely_replayed_outbox(failure):
    found, expected = pending_fixture()
    values = list(found)
    if failure == "lost_row":
        found = None
    elif failure == "changed_id":
        values[0] = 43
    elif failure == "changed_incident":
        values[1] = uuid4()
    elif failure == "changed_kind":
        values[2] = "PROJECT_EXPERIENCE"
    elif failure == "retry_reset":
        values[3] = 0
    elif failure == "retry_increased":
        values[3] = 3
    elif failure == "boolean_retry":
        values[3] = True
    elif failure == "premature_delivery":
        values[4] = datetime.now(timezone.utc)
    elif failure == "dead_lettered":
        values[5] = datetime.now(timezone.utc)
    elif failure == "invented_signal_payload":
        values[6] = {"approved": True}
    elif failure == "missing_eligibility":
        values[7] = None
    elif failure == "naive_timestamp":
        values[7] = values[7].replace(tzinfo=None)
    elif failure == "changed_eligibility":
        values[7] = values[7] + timedelta(minutes=30)
    elif failure == "changed_workflow_id":
        values[8] = "opsblaze/wrong/" + expected["incident_id"]
    else:
        expected["workflow_id"] = "opsblaze/forged/" + expected["incident_id"]
    if found is not None:
        found = tuple(values)
    with pytest.raises(AssertionError, match="pending outbox replay state"):
        validate_pending_restore(found, expected)


def test_restore_check_does_not_mutate_any_record():
    row, expected = pending_fixture()
    saved = (row, dict(expected))
    validate_pending_restore(row, expected)
    assert row == saved[0]
    assert expected == saved[1]


@pytest.mark.parametrize("observed_id,reasons,truncated", [
    (42, [], False),
    (None, [], False),
    (43, [], False),
    (42, ["TEMPORAL_HISTORY_UNAVAILABLE_OR_UNKNOWN"], False),
    (42, [], True),
])
def test_paired_restore_requires_clean_audit_of_the_restored_start(observed_id, reasons, truncated):
    findings = [] if observed_id is None else [{"outbox_id": observed_id, "reasons": reasons}]
    report = {
        "scanned": len(findings), "findings": findings,
        "scan_truncated": truncated, "receipt_scan_truncated": False,
    }
    if observed_id == 42 and not reasons and not truncated:
        require_clean_restored_start(report, 42)
    else:
        with pytest.raises(AssertionError, match="recovery audit"):
            require_clean_restored_start(report, 42)


@pytest.mark.parametrize("snapshot,started", [(0, 42), (43, 42), (42, None)])
async def test_restore_rejects_inconsistent_recovery_point_clock(tmp_path, snapshot, started):
    with pytest.raises(ValueError, match="invalid monotonic snapshot boundary"):
        await verify(
            "unused", tmp_path / "manifest", tmp_path / "report",
            snapshot_quiesced_ns=snapshot, recovery_started_ns=started,
        )


async def test_restore_refuses_snapshot_before_source_revocations_are_recorded(tmp_path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"experience_revocations": "PENDING"}), encoding="utf-8")
    report = tmp_path / "report.json"
    with pytest.raises(ValueError, match="source experience revocations are pending"):
        await verify("unused", manifest, report)
    assert not report.exists()
