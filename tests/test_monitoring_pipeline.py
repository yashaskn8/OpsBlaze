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


@pytest.mark.parametrize("fail", [False, True])
def test_optional_database_publication_precedes_report(tmp_path, fail):
    events = []
    observation = {"alerts": [], "service_evidence": {"services": {"checkout": {
        "signals": {"latency": {"state": "WITHIN_THRESHOLD"}}}}}}

    async def collect(_config):
        events.append("collect")
        return observation

    def record(_journal, _source, report):
        events.append("journal")
        return snapshot_digest(report)

    async def review(report):
        events.append("review")
        return {"snapshot_sha256": snapshot_digest(report), "status": "COMPLETED"}

    async def persist(report, cycle):
        events.append("postgres")
        assert cycle["snapshot_sha256"] == snapshot_digest(report)
        if fail:
            raise OSError("database unavailable")

    def publish(_path, result):
        events.append("publish")
        assert result["postgres_persisted"] is True

    call = execute_cycle({"source_id": "monitor"}, "journal", tmp_path / "report.json",
                         collect=collect, record=record, review=review, publish=publish, persist=persist)
    if fail:
        with pytest.raises(OSError):
            asyncio.run(call)
        assert events == ["collect", "journal", "review", "postgres"]
    else:
        assert asyncio.run(call)["postgres_persisted"] is True
        assert events == ["collect", "journal", "review", "postgres", "publish"]


@pytest.mark.parametrize("fail_at", [1, 2, None])
def test_source_rechecked_after_collection_and_before_review(tmp_path, fail_at):
    events = []
    observation = {"service_evidence": {"services": {"a": {"signals": {"latency": {"state": "BREACHED"}}}}}}
    checks = 0

    async def collect(_config):
        events.append("collect")
        return observation

    async def authorize(report):
        nonlocal checks
        assert report is observation
        checks += 1
        events.append("authorize")
        if checks == fail_at:
            raise ValueError("source revoked")

    def record(_journal, _source, report):
        events.append("record")
        return snapshot_digest(report)

    async def review(report):
        events.append("review")
        return {"status": "COMPLETED", "snapshot_sha256": snapshot_digest(report)}

    def publish(_path, _result):
        events.append("publish")

    call = execute_cycle({"source_id": "monitor"}, "journal", tmp_path / "report.json",
                         collect=collect, record=record, review=review, publish=publish, authorize=authorize)
    if fail_at is not None:
        with pytest.raises(ValueError, match="source revoked"):
            asyncio.run(call)
        assert events == (["collect", "authorize"] if fail_at == 1 else ["collect", "authorize", "record", "authorize"])
    else:
        asyncio.run(call)
        assert events == ["collect", "authorize", "record", "authorize", "review", "publish"]
