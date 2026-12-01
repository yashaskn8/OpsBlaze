"""Operator-only evolution lab worker, with fresh disposable storage per run."""
import argparse
import asyncio
from datetime import timedelta
from uuid import uuid4

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from temporalio import activity
from temporalio.client import (
    Schedule, ScheduleActionStartWorkflow, ScheduleIntervalSpec,
    ScheduleOverlapPolicy, SchedulePolicy, ScheduleSpec, ScheduleState,
)
from temporalio.exceptions import ApplicationError
from temporalio.worker import Worker

from backend.evaluation.evolution_campaign import run_evolution_campaign
from backend.evaluation.reflection import review_campaign
from backend.models import Base
from backend.settings import get_settings
from backend.temporal_connection import connect_temporal
from backend.workflows.evolution import EvolutionWorkflow

QUEUE = "opsblaze-evolution-lab-v1"
SCHEDULE = "opsblaze-evolution-lab-daily-v1"


def require_lab(settings):
    if (settings.environment != "development" or settings.ai_advisory_enabled
            or settings.temporal_namespace != "opsblaze-evolution-lab"):
        raise ValueError("dedicated development Temporal namespace and disabled advisory required")


async def disposable_review():
    require_lab(get_settings())
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        campaign = await run_evolution_campaign(
            async_sessionmaker(engine, expire_on_commit=False), "disposable-lab")
        return review_campaign(campaign["training"], campaign.get("validation"))
    finally:
        await engine.dispose()


@activity.defn(name="run_disposable_evolution")
async def run_disposable_evolution() -> dict:
    try:
        return await disposable_review()
    except Exception:
        raise ApplicationError("disposable evolution campaign failed", non_retryable=True) from None


def daily_schedule():
    return Schedule(
        action=ScheduleActionStartWorkflow(EvolutionWorkflow.run, id=SCHEDULE,
                                           task_queue=QUEUE, execution_timeout=timedelta(minutes=6)),
        spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(days=1))]),
        policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP,
                              catchup_window=timedelta(minutes=10), pause_on_failure=True),
        state=ScheduleState(paused=True, note="Review lab setup before enabling"),
    )


async def run(mode):
    settings = get_settings()
    require_lab(settings)
    client = await connect_temporal(settings, connect_timeout=timedelta(seconds=10))
    if mode == "worker":
        await Worker(client, task_queue=QUEUE, workflows=[EvolutionWorkflow],
                     activities=[run_disposable_evolution], max_concurrent_activities=1).run()
    elif mode == "submit":
        handle = await client.start_workflow(EvolutionWorkflow.run, id="evolution-" + str(uuid4()),
                                             task_queue=QUEUE, execution_timeout=timedelta(minutes=6))
        print(handle.id)
    elif mode == "schedule":
        await client.create_schedule(SCHEDULE, daily_schedule())
        print(SCHEDULE)
    else:
        raise ValueError("unknown mode")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("worker", "submit", "schedule"))
    asyncio.run(run(parser.parse_args().mode))


if __name__ == "__main__":
    main()
