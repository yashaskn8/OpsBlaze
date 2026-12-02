"""Operator-only evolution lab worker, with fresh disposable storage per run."""
import argparse
import asyncio
import json
import os
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from temporalio import activity
from temporalio.client import (
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleIntervalSpec,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleSpec,
    ScheduleState,
)
from temporalio.exceptions import ApplicationError
from temporalio.worker import Worker

from backend.evaluation.diagnostic_learning import compare as compare_diagnostics
from backend.evaluation.generation_sequence import run_sequence
from backend.evaluation.history import load, recent, record
from backend.evaluation.local_benchmarks import run_a1_strategy_comparison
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
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        async def compare(generation, split, focus):
            return await run_a1_strategy_comparison(
                sessions, "disposable-lab", corpus=split, generation=generation, focus=focus)

        # Distinct daily generation pairs, reproducible on the same UTC day.
        day = (datetime.now(UTC).date() - date(2020, 1, 1)).days
        first_generation = day * 2 + 1
        report = await run_sequence(compare, first_generation)
        report["diagnostic_lab"] = compare_diagnostics(first_generation + 1)
        return report
    finally:
        await engine.dispose()


async def publish_review(run_id):
    report = await disposable_review()
    path = os.environ.get("OPSBLAZE_EVOLUTION_JOURNAL")
    if path:
        await asyncio.to_thread(record, path, run_id, report)
    return report


@activity.defn(name="run_disposable_evolution")
async def run_disposable_evolution() -> dict:
    try:
        return await publish_review(activity.info().workflow_run_id)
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


async def run(mode, workflow_id=None, run_id=None):
    settings = get_settings()
    require_lab(settings)
    if mode == "local":
        print(json.dumps(await publish_review(str(uuid4())), sort_keys=True))
        return
    if mode in {"history", "load"}:
        path = os.environ.get("OPSBLAZE_EVOLUTION_JOURNAL")
        if not path:
            raise ValueError("private evolution journal is not configured")
        result = await asyncio.to_thread(recent, path) if mode == "history" else await asyncio.to_thread(load, path, run_id)
        print(json.dumps(result, sort_keys=True))
        return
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
    elif mode == "result":
        if not workflow_id or not workflow_id.startswith(("evolution-", SCHEDULE + "-")):
            raise ValueError("expected an evolution workflow ID")
        result = await client.get_workflow_handle(workflow_id).result()
        if not isinstance(result, dict) or result.get("scope") != "SIMULATOR_LAB_ONLY" or result.get("promotion_eligible") is not False:
            raise ValueError("unexpected workflow result")
        print(json.dumps(result, sort_keys=True))
    else:
        raise ValueError("unknown mode")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("worker", "submit", "schedule", "local", "result", "history", "load"))
    parser.add_argument("--workflow-id")
    parser.add_argument("--run-id")
    args = parser.parse_args()
    if (args.mode == "result") != bool(args.workflow_id):
        parser.error("--workflow-id is required only for result")
    if (args.mode == "load") != bool(args.run_id):
        parser.error("--run-id is required only for load")
    asyncio.run(run(args.mode, args.workflow_id, args.run_id))


if __name__ == "__main__":
    main()
