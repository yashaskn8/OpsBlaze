import asyncio

import pytest

from backend.monitoring_pipeline import execute_cycle, exit_code, snapshot_digest


def exercise(tmp_path, *, state="BREACHED", complete=True, error=None, status="COMPLETED"):
    observation = {"alerts": [], "service_evidence": {"services": {"checkout": {
        "signals": {"slo_burn": {"state": state, "complete": complete}}}}}}
    config = {"source_id": "source"}
    events = []
    output = tmp_path / "cycle.json"
    if error == "existing":
        output.touch()

    async def collect(settings):
        assert settings is config
        events.append("collect")
        return observation

    def record(journal, source, report):
        assert journal == "journal" and source == "source" and report is observation
        events.append("record")
        if error == "store":
            raise OSError("store failed")
        pin = snapshot_digest(report)
        if error == "store_mutation":
            report["changed"] = True
        return "wrong" if error == "pin" else pin

    async def review(report):
        assert report is observation
        events.append("review")
        pin = snapshot_digest(report)
        if error == "mutation":
            report["changed"] = True
        return {"snapshot_sha256": "wrong" if error == "review" else pin, "status": status}

    def publish(path, result):
        assert path == output
        events.append("publish")
        assert result["triage"]["snapshot_sha256"] == result["snapshot_sha256"]

    call = execute_cycle(config, "journal", output, collect=collect, record=record,
                         review=review, publish=publish)
    return call, events


@pytest.mark.parametrize("state,complete,expected", [("BREACHED", True, 0), ("WITHIN_THRESHOLD", True, 0),
                                                    ("BREACHED", False, 2), ("NO_DATA", True, 2),
                                                    ("UNAVAILABLE", True, 2)])
def test_exact_snapshot_persisted_before_review_and_partial_visible(tmp_path, state, complete, expected):
    call, events = exercise(tmp_path, state=state, complete=complete)
    result = asyncio.run(call)
    assert events == ["collect", "record", "review", "publish"]
    assert result["promotion_eligible"] is False
    assert result["telemetry_complete"] == (expected == 0)
    assert exit_code(result) == expected


@pytest.mark.parametrize("error,exception,expected", [
    ("existing", FileExistsError, []), ("store", OSError, ["collect", "record"]),
    ("pin", ValueError, ["collect", "record"]), ("review", ValueError, ["collect", "record", "review"]),
    ("mutation", ValueError, ["collect", "record", "review"]),
    ("store_mutation", ValueError, ["collect", "record"]),
])
def test_failure_never_publishes_false_success(tmp_path, error, exception, expected):
    call, events = exercise(tmp_path, error=error)
    with pytest.raises(exception):
        asyncio.run(call)
    assert events == expected


def test_unknown_review_status_rejected(tmp_path):
    call, events = exercise(tmp_path, status="UNKNOWN")
    with pytest.raises(ValueError):
        asyncio.run(call)
    assert events == ["collect", "record", "review"]


def test_failed_triage_retained_but_not_success(tmp_path):
    call, events = exercise(tmp_path, status="FAILED_CLOSED")
    result = asyncio.run(call)
    assert events[-1] == "publish" and exit_code(result) == 1
