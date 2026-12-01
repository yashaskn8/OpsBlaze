import pytest

from backend.evaluation.evolution_campaign import run_evolution_campaign


@pytest.mark.asyncio
async def test_campaign_retains_incumbent_when_no_candidate(monkeypatch):
    calls = []

    async def compare(sessions, tenant, *, corpus):
        calls.append((tenant, corpus))
        return {"fixture": corpus}

    monkeypatch.setattr("backend.evaluation.evolution_campaign.run_a1_strategy_comparison", compare)
    monkeypatch.setattr("backend.evaluation.evolution_campaign.learn", lambda report: None)
    result = await run_evolution_campaign(None, "lab")
    assert calls == [("lab", "training")]
    assert result["decision"] == "KEEP_INCUMBENT"
    assert result["promotion_eligible"] is False


@pytest.mark.asyncio
async def test_campaign_evaluates_selected_candidate_on_separate_corpus(monkeypatch):
    calls = []
    candidate = object()

    async def compare(sessions, tenant, *, corpus):
        calls.append(corpus)
        return {"fixture": corpus}

    def check(training, validation, selected):
        assert training == {"fixture": "training"}
        assert validation == {"fixture": "validation"}
        assert selected is candidate
        return {"decision": "KEEP_INCUMBENT"}

    monkeypatch.setattr("backend.evaluation.evolution_campaign.run_a1_strategy_comparison", compare)
    monkeypatch.setattr("backend.evaluation.evolution_campaign.learn", lambda report: candidate)
    monkeypatch.setattr("backend.evaluation.evolution_campaign.evaluate", check)
    result = await run_evolution_campaign(None, "lab")
    assert calls == ["training", "validation"]
    assert result["promotion_eligible"] is False
    assert result["review"]["decision"] == "KEEP_INCUMBENT"
