"""Bounded, offline strategy-learning campaign on disposable simulator data."""
from backend.evaluation.evolution import evaluate, learn
from backend.evaluation.local_benchmarks import run_a1_strategy_comparison


async def run_evolution_campaign(sessions, tenant_id: str) -> dict:
    """Collect training observations, select a candidate, and test it separately.

    Only developer fixtures are used. Nothing is activated or promoted.
    Use a disposable development database, never a customer database.
    """
    training = await run_a1_strategy_comparison(sessions, tenant_id, corpus="training")
    candidate = learn(training)
    if candidate is None:
        return {"scope": "SIMULATOR_LAB_ONLY", "promotion_eligible": False,
                "decision": "KEEP_INCUMBENT", "reason": "NO_IMPROVING_CANDIDATE",
                "training": training}
    validation = await run_a1_strategy_comparison(sessions, tenant_id, corpus="validation")
    return {"scope": "SIMULATOR_LAB_ONLY", "promotion_eligible": False,
            "training": training, "validation": validation,
            "review": evaluate(training, validation, candidate)}
