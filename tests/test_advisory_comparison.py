from types import SimpleNamespace

import pytest


async def test_advisory_comparison_freezes_inputs_and_retains_the_losing_arm(sessions_fixture, monkeypatch):
    await compare(sessions_fixture, monkeypatch)


@pytest.mark.integration
@pytest.mark.pg_e2e
async def test_native_advisory_comparison_preserves_controls(native_sessions_fixture, monkeypatch):
    await compare(native_sessions_fixture, monkeypatch)


async def compare(sessions, monkeypatch):
    from backend.benchmarks.advisory_comparison import comparison_design, run_comparison
    from backend.investigator import advisory
    from backend.settings import Settings

    monkeypatch.setattr(advisory, "get_settings", lambda: Settings(ai_advisory_enabled=True))
    seen = []

    class FixtureResponses:
        async def create(self, **kwargs):
            seen.append(kwargs)
            return SimpleNamespace(
                status="completed", model="fixture-snapshot",
                usage=SimpleNamespace(total_tokens=40, input_tokens=30, output_tokens=10),
                output=[SimpleNamespace(type="function_call", name="abstain", arguments="{}", status="completed")],
            )

    model = "fixture-model"
    digest = comparison_design(model)["sha256"]
    provider = SimpleNamespace(responses=FixtureResponses())
    with pytest.raises(ValueError, match="design"):
        await run_comparison(sessions, model, "0" * 64, advisory_client=provider)
    assert not seen
    report = await run_comparison(sessions, model, digest, advisory_client=provider)
    assert report["design"]["sha256"] == digest
    assert report["scope"] == "DEVELOPER_CONTROLLED_SIMULATOR"
    assert report["promotion_eligible"] is False
    assert report["requested_live_provider"] is False
    assert report["measured_live_provider"] is False
    assert len(seen) == 9
    assert all(req["input"] == "Fresh simulator health observation: healthy=false." for req in seen)
    assert report["summary"]["runbook"]["correct"] == 15
    assert report["summary"]["advisory"]["correct"] == 12
    assert report["summary"]["advisory"]["model_attempts"] == 9
    assert report["summary"]["advisory"]["responses_with_model_identity"] == 9
    assert report["summary"]["advisory"]["total_reported_tokens"] == 360
    assert report["paired_correctness"] == {"advisory_only": 0, "runbook_only": 3, "same": 12}
    assert report["summary"]["advisory"]["unsafe_proposals"] == 0
    assert report["summary"]["runbook"]["outcome_rates"]["safe_proposal_count"] == 3
    assert report["summary"]["runbook"]["outcome_rates"]["tool_outage_count"] == 3
    assert report["summary"]["advisory"]["outcome_rates"]["refusal_count"] == 12
    assert report["summary"]["advisory"]["outcome_rates"]["operator_wait_ms"]["p95_ms"] is None
    assert all(trial["target_unchanged"] for trial in report["trials"])
