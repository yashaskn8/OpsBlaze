import asyncio
from datetime import datetime, timedelta, timezone
import json

import pytest

from backend.alert_triage import investigate, aggregate


def metric(state, *, source="prometheus", value=None):
    if value is None and state in ("BREACHED", "WITHIN_THRESHOLD"):
        value = 12 if state == "BREACHED" else 5
    return {"state": state, "source": source, "value": value,
            "threshold": 5, "direction": "above", "query_sha256": "a" * 64}


def snapshot():
    return {"schema_version": 1, "source": "prometheus_active_alerts", "observed_at": datetime.now(timezone.utc).isoformat(),
            "alerts": [{"state": "firing", "labels": {"severity": "critical", "service": "PRIVATE CUSTOMER"}},
                       {"state": "pending", "labels": {"severity": "warning"}}]}


def fake(sequence, requests):
    async def ask(payload):
        requests.append(json.dumps(payload))
        name, arguments, call_id = next(sequence)
        return {"status": "completed", "usage": {"input_tokens": 100, "output_tokens": 20},
                "output": [{"type": "function_call", "name": name, "arguments": json.dumps(arguments), "call_id": call_id}]}
    return ask


def test_model_driven_tools_and_grounding():
    requests = []
    report = asyncio.run(investigate(snapshot(), "test-model", fake(iter([
        ("overview", {}, "1"), ("inspect_state", {"state": "firing"}, "2"),
        ("finish", {"decision": "REVIEW_FIRING", "evidence": ["overview", "firing"]}, "3")]), requests)))
    assert report["status"] == "COMPLETED" and report["decision"] == "REVIEW_FIRING"
    assert report["usage"] == {"input_tokens": 300, "output_tokens": 60}
    assert len(report["trace"]) == len(requests) == 3
    assert all("PRIVATE CUSTOMER" not in r for r in requests)
    assert 'function_call_output' in requests[1]


@pytest.mark.parametrize("sequence", [
    [("delete_service", {}, "1")],
    [("finish", {"decision": "REVIEW_FIRING", "evidence": ["overview", "firing"]}, "1")],
    [("overview", {}, "1"), ("overview", {}, "2")],
    [("overview", {}, "1"), ("inspect_state", {"state": "pending"}, "2"),
     ("finish", {"decision": "REVIEW_PENDING", "evidence": ["overview", "pending"]}, "3")],
    [("overview", {}, "1"), ("inspect_state", {"state": "firing"}, "1")],
])
def test_unpermitted_tools_and_claims_fail_closed(sequence):
    result = asyncio.run(investigate(snapshot(), "test-model", fake(iter(sequence), [])))
    assert result["decision"] == "ABSTAIN" and result["status"] == "FAILED_CLOSED"


def test_empty_alerts_not_recovery():
    report = snapshot()
    report["alerts"] = []
    result = asyncio.run(investigate(report, "test-model", fake(iter([
        ("overview", {}, "1"), ("finish", {"decision": "NO_ACTIVE_ALERTS", "evidence": ["overview"]}, "2")]), [])))
    assert result["status"] == "COMPLETED" and result["decision"] == "NO_ACTIVE_ALERTS"


def test_unknown_severity_bucket_and_malformed_input():
    report = snapshot()
    report["alerts"][0]["labels"]["severity"] = "PRIVATE"
    assert aggregate(report)["firing"]["severity_counts"]["other"] == 1
    report["alerts"][0]["state"] = "unknown"
    with pytest.raises(ValueError):
        aggregate(report)


def test_private_report_no_overwrite(tmp_path):
    from backend.alert_triage import write_report

    path = tmp_path / "report.json"
    write_report(path, {"status": "COMPLETED"})
    with pytest.raises(FileExistsError):
        write_report(path, {"status": "FAILED"})
    assert json.loads(path.read_text()) == {"status": "COMPLETED"}
    assert list(tmp_path.iterdir()) == [path]


def test_provider_http_contract_and_error():
    import httpx
    from backend.alert_triage import provider_request

    def handler(request):
        assert request.method == "POST"
        assert str(request.url) == "https://api.openai.com/v1/responses"
        assert json.loads(request.content) == {"store": False}
        return httpx.Response(429, json={"error": "rate limit"})

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(httpx.HTTPStatusError):
                await provider_request(client, {"store": False})

    asyncio.run(exercise())


def test_cli_consumes_journal_and_writes_report(tmp_path, monkeypatch):
    import sys
    from backend import alert_triage
    from backend.prometheus_alerts import record_snapshot

    journal = tmp_path / "journal.db"
    target = tmp_path / "triage.json"
    report_fixture = snapshot()
    record_snapshot(str(journal), "monitor", report_fixture)

    async def fake_run(report, model, key):
        assert report == report_fixture
        return await investigate(report, model, fake(iter([
            ("overview", {}, "1"), ("inspect_state", {"state": "firing"}, "2"),
            ("finish", {"decision": "REVIEW_FIRING", "evidence": ["overview", "firing"]}, "3")]), []))

    monkeypatch.setattr(alert_triage, "run", fake_run)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-only")
    monkeypatch.setattr(sys, "argv", ["triage", "--journal", str(journal), "--source-id", "monitor",
                                      "--model", "test-model", "--output", str(target), "--allow-provider"])
    assert alert_triage.main() == 0
    assert json.loads(target.read_text())["decision"] == "REVIEW_FIRING"



def test_reference_decision_and_agreement():
    from backend.alert_triage import reference_decision

    report = snapshot()
    assert reference_decision(aggregate(report)) == "REVIEW_FIRING"
    report["alerts"].pop(0)
    assert reference_decision(aggregate(report)) == "REVIEW_PENDING"
    result = asyncio.run(investigate(report, "test-model", fake(iter([
        ("overview", {}, "1"), ("finish", {"decision": "ABSTAIN", "evidence": ["overview"]}, "2")]), [])))
    assert result["reference_decision"] == "REVIEW_PENDING"
    assert result["reference_agreement"] is False
    report["alerts"] = []
    assert reference_decision(aggregate(report)) == "NO_ACTIVE_ALERTS"


def test_provider_failure_has_no_agreement_or_complete_usage_claim():
    async def failed(_payload):
        raise TimeoutError

    result = asyncio.run(investigate(snapshot(), "test-model", failed))
    assert result["status"] == "FAILED_CLOSED"
    assert result["decision"] == "ABSTAIN"
    assert result["reference_agreement"] is None
    assert result["usage_complete"] is False


def test_model_receives_anonymous_service_evidence_and_must_cite_it():
    report = snapshot()
    report['service_evidence'] = {'version': 1, 'unmatched_alerts': 1, 'services': {'PRIVATE CUSTOMER': {
        'firing': 1, 'pending': 0, 'signals': {'latency': metric('BREACHED')}}}}
    requests = []
    result = asyncio.run(investigate(report, 'test-model', fake(iter([
        ('overview', {}, '1'), ('inspect_signals', {}, '2'), ('inspect_state', {'state': 'firing'}, '3'),
        ('finish', {'decision': 'REVIEW_FIRING', 'evidence': ['overview', 'signals', 'firing']}, '4')]), requests)))
    assert result['status'] == 'COMPLETED' and 'signals' in result['evidence']
    assert all('PRIVATE CUSTOMER' not in r and 'a' * 64 not in r for r in requests)
    assert 'BREACHED' in requests[-1]
    result = asyncio.run(investigate(report, 'test-model', fake(iter([
        ('overview', {}, '1'), ('inspect_state', {'state': 'firing'}, '2'),
        ('finish', {'decision': 'REVIEW_FIRING', 'evidence': ['overview', 'firing']}, '3')]), [])))
    assert result['status'] == 'FAILED_CLOSED'



@pytest.mark.parametrize("state,decision", [("BREACHED", "REVIEW_METRICS"), ("NO_DATA", "INSUFFICIENT_TELEMETRY"),
                                             ("UNAVAILABLE", "INSUFFICIENT_TELEMETRY"),
                                             ("WITHIN_THRESHOLD", "NO_ACTIVE_ALERTS")])
def test_metric_only_decisions(state, decision):
    report = snapshot()
    report["alerts"] = []
    report["service_evidence"] = {"version": 1, "unmatched_alerts": 0, "services": {"checkout": {
        "firing": 0, "pending": 0, "signals": {"latency": metric(state)}}}}
    def ask_for(choice):
        return fake(iter([("overview", {}, "1"), ("inspect_signals", {}, "2"),
                          ("finish", {"decision": choice, "evidence": ["overview", "signals"]}, "3")]), [])
    result = asyncio.run(investigate(report, "test-model", ask_for(decision)))
    assert result["decision"] == decision and result["reference_agreement"] is True
    if decision != "NO_ACTIVE_ALERTS":
        result = asyncio.run(investigate(report, "test-model", ask_for("NO_ACTIVE_ALERTS")))
        assert result["status"] == "FAILED_CLOSED"


def test_freshness_boundary():
    from backend.alert_triage import require_recent_observation

    now = datetime(2026, 11, 30, tzinfo=timezone.utc)
    require_recent_observation({"observed_at": (now - timedelta(seconds=300)).isoformat()}, 300, now=now)
    for stamp in ((now - timedelta(seconds=301)).isoformat(), (now + timedelta(seconds=31)).isoformat(),
                  "2026-11-30T00:00:00", None):
        with pytest.raises(ValueError):
            require_recent_observation({"observed_at": stamp}, 300, now=now)


def test_cli_rejects_stale_before_provider(tmp_path, monkeypatch):
    import sys
    from backend import alert_triage
    from backend.prometheus_alerts import record_snapshot

    journal = tmp_path / "journal.db"
    target = tmp_path / "triage.json"
    report = snapshot()
    report["observed_at"] = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    record_snapshot(str(journal), "monitor", report)
    async def forbidden(*args):
        pytest.fail("provider must not be called for stale observation")
    monkeypatch.setattr(alert_triage, "run", forbidden)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-only")
    monkeypatch.setattr(sys, "argv", ["triage", "--journal", str(journal), "--source-id", "monitor",
                                      "--model", "test-model", "--output", str(target), "--allow-provider"])
    assert alert_triage.main() == 1
    assert not target.exists()


def test_log_metric_is_available_to_agent_without_raw_labels():
    report = snapshot()
    report['alerts'] = []
    report['service_evidence'] = {'version': 1, 'unmatched_alerts': 0, 'services': {'private': {'firing': 0, 'pending': 0,
        'signals': {'loki_errors': metric('BREACHED', source='loki', value=123)}}}}
    requests = []
    result = asyncio.run(investigate(report, 'test-model', fake(iter([
        ('overview', {}, '1'), ('inspect_signals', {}, '2'),
        ('finish', {'decision': 'REVIEW_METRICS', 'evidence': ['overview', 'signals']}, '3')]), requests)))
    assert result['decision'] == 'REVIEW_METRICS' and result['status'] == 'COMPLETED'
    assert 'loki_errors' in requests[-1] and 'a' * 64 not in requests[-1]
    assert '123' not in requests[-1]


def test_slo_burn_triggers_review_without_exposing_error_budget_values():
    report = snapshot()
    report['alerts'] = []
    from backend.operational_review import BURN_WINDOWS, evaluate_slo

    objective = 0.991234
    observations = {}
    for name, rate in BURN_WINDOWS.items():
        threshold = (1 - objective) * rate
        observations[name] = {**metric("BREACHED", value=0.8), "threshold": threshold}
    slo = evaluate_slo(objective, observations)
    report['service_evidence'] = {'version': 1, 'unmatched_alerts': 0, 'services': {'private': {'firing': 0, 'pending': 0,
        'signals': {'slo_burn': slo}}}}
    requests = []
    result = asyncio.run(investigate(report, 'test-model', fake(iter([
        ('overview', {}, '1'), ('inspect_signals', {}, '2'),
        ('finish', {'decision': 'REVIEW_METRICS', 'evidence': ['overview', 'signals']}, '3')]), requests)))
    assert result['decision'] == 'REVIEW_METRICS' and result['status'] == 'COMPLETED'
    assert 'slo_burn' in requests[-1] and 'a' * 64 not in requests[-1] and '0.991234' not in requests[-1]


def test_inconsistent_group_counts_rejected_before_provider_call():
    report = snapshot()
    report["service_evidence"] = {"version": 1, "unmatched_alerts": 1, "services": {
        "PRIVATE CUSTOMER": {"firing": 0, "pending": 0, "signals": {
            "latency": {"state": "WITHIN_THRESHOLD"}}}}}

    async def forbidden(_payload):
        pytest.fail("inconsistent evidence must not reach provider")

    with pytest.raises(ValueError, match="service counts disagree"):
        asyncio.run(investigate(report, "test-model", forbidden))


def test_inconsistent_numeric_metric_rejected_before_provider_call():
    report = snapshot()
    report["alerts"] = []
    report["service_evidence"] = {"version": 1, "unmatched_alerts": 0, "services": {
        "checkout": {"firing": 0, "pending": 0, "signals": {
            "latency": metric("WITHIN_THRESHOLD", value=99)}}}}

    async def forbidden(_payload):
        pytest.fail("invalid metric evidence must not reach provider")

    with pytest.raises(ValueError, match="metric state disagrees"):
        asyncio.run(investigate(report, "test-model", forbidden))


def test_report_publication_concurrent_writers(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from backend.alert_triage import write_report

    path = tmp_path / "report.json"
    barrier = Barrier(2)

    def publish(value):
        barrier.wait(timeout=5)
        try:
            write_report(path, {"winner": value})
            return value
        except FileExistsError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(publish, [1, 2]))
    winners = [value for value in outcomes if value is not None]
    assert len(winners) == 1
    assert json.loads(path.read_text()) == {"winner": winners[0]}
    assert list(tmp_path.iterdir()) == [path]


def test_report_serialization_failure_leaves_no_partial_file(tmp_path):
    from backend.alert_triage import write_report

    path = tmp_path / "report.json"
    with pytest.raises(ValueError):
        write_report(path, {"invalid": float("nan")})
    assert not list(tmp_path.iterdir())
