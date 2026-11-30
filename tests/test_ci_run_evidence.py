import pytest

from scripts import ci_run_evidence as ci

SHA = "a" * 40


def run():
    return {"databaseId": 123, "headSha": SHA, "headBranch": "main", "event": "push",
            "status": "completed", "conclusion": "success", "workflowName": ci.WORKFLOW,
            "url": f"https://github.com/{ci.REPO}/actions/runs/123",
            "jobs": [{"name": name, "status": "completed", "conclusion": "success", "databaseId": i + 1}
                     for i, name in enumerate(ci.REQUIRED)]}


def test_complete_lab_run_never_claims_enterprise_qualification():
    report = ci.summarize(run(), SHA)
    assert report["state"] == "LAB_CI_PASSED"
    assert report["enterprise_qualified"] is False
    assert len(report["jobs"]) == 11


@pytest.mark.parametrize("field,value", [("headSha", "b" * 40), ("headBranch", "other"),
                                           ("event", "pull_request"), ("workflowName", "other"),
                                           ("url", "https://example.test/123"), ("databaseId", True)])
def test_mismatched_run_rejected(field, value):
    payload = run()
    payload[field] = value
    with pytest.raises(ValueError):
        ci.summarize(payload, SHA)


@pytest.mark.parametrize("case", ["missing", "failed", "skipped", "pending", "run_pending", "run_failed"])
def test_incomplete_evidence_never_passes(case):
    payload = run()
    if case == "missing":
        payload["jobs"].pop()
    elif case in {"failed", "skipped"}:
        payload["jobs"][0]["conclusion"] = "failure" if case == "failed" else "skipped"
    elif case == "pending":
        payload["jobs"][0]["status"] = "in_progress"
    elif case == "run_pending":
        payload["status"] = "in_progress"
    else:
        payload["conclusion"] = "failure"
    assert ci.summarize(payload, SHA)["state"] == "LAB_CI_UNVERIFIED_OR_FAILED"


def test_duplicate_job_rejected():
    payload = run()
    payload["jobs"].append(payload["jobs"][0])
    with pytest.raises(ValueError):
        ci.summarize(payload, SHA)


def test_exact_commit_read_only_lookup(monkeypatch):
    calls = []
    payload = run()

    def fake(*args):
        calls.append(args)
        return [payload] if args[:2] == ("run", "list") else payload

    monkeypatch.setattr(ci, "gh_json", fake)
    assert ci.inspect(SHA)["run_id"] == 123
    assert calls[0][:2] == ("run", "list") and SHA in calls[0]
    assert calls[1][:3] == ("run", "view", "123")


def test_no_run_does_not_claim_success(monkeypatch):
    monkeypatch.setattr(ci, "gh_json", lambda *args: [])
    assert ci.inspect(SHA)["state"] == "NO_MATCHING_RUN"
