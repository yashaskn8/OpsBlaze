"""Dedicated Temporal worker and operator submission command for external monitoring."""

import argparse
import asyncio
import os
import sys
from datetime import timedelta
from uuid import uuid4

from sqlalchemy.ext.asyncio import async_sessionmaker
from temporalio import activity
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import ApplicationError
from temporalio.worker import Worker

from backend.alert_triage import (
    aggregate,
    metric_context,
    reference_decision,
    require_recent_observation,
)
from backend.monitoring_binding import config_pin
from backend.monitoring_database import monitoring_engine, verify_ingest_role
from backend.monitoring_projection import snapshot_digest
from backend.monitoring_run_contract import execute_run, validate_request
from backend.monitoring_run_store import lookup_run, publish_run
from backend.monitoring_store import check_source
from backend.operational_review import collect_evidence, read_config
from backend.settings import get_settings
from backend.temporal_connection import connect_temporal
from backend.workflows.monitoring import MonitoringWorkflow


def queue_for(source):
    return "opsblaze-monitoring-v1-" + source


class MonitoringActivities:
    def __init__(self, config, tenant, engine):
        self.config = config
        self.tenant = tenant
        self.pin = config_pin(config)
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)

    @activity.defn(name="collect_monitoring_review")
    async def collect_monitoring_review(self, request: dict) -> dict:
        try:
            validate_request(request)
            if (request["tenant"], request["source"], request["config_sha256"]) != (
                    self.tenant, self.config["source_id"], self.pin):
                raise ValueError("request outside worker binding")
            if activity.info().workflow_id != "monitoring-" + request["run_id"]:
                raise ValueError("workflow identity mismatch")

            async def authorize(req):
                async with self.sessions() as session:
                    await check_source(session, req["tenant"], req["source"], req["config_sha256"])

            async def lookup(req):
                async with self.sessions() as session:
                    return await lookup_run(session, req)

            async def collect(_req):
                return await collect_evidence(
                    self.config, token=os.getenv("OPSBLAZE_PROMETHEUS_TOKEN"),
                    loki_token=os.getenv("OPSBLAZE_LOKI_TOKEN"))

            async def review(observation, req):
                require_recent_observation(observation, 300)
                pin = snapshot_digest(observation)
                signals = [signal for group in observation["service_evidence"]["services"].values()
                           for signal in group["signals"].values()]
                complete = bool(signals) and all(signal["state"] in ("BREACHED", "WITHIN_THRESHOLD")
                                                and signal.get("complete") is not False for signal in signals)
                return {"schema_version": 1, "scope": "READ_ONLY_MONITORING_CYCLE",
                        "source_id": req["source"], "snapshot_sha256": pin,
                        "telemetry_complete": complete, "promotion_eligible": False,
                        "triage": {"scope": "LOCAL_RULE_TRIAGE", "status": "COMPLETED",
                                   "snapshot_sha256": pin,
                                   "decision": reference_decision(aggregate(observation), metric_context(observation))}}

            async def persist(req, observation, cycle):
                async with self.sessions() as session:
                    return await publish_run(session, req, observation, cycle)

            return await execute_run(request, authorize=authorize, lookup=lookup, collect=collect,
                                     review=review, persist=persist)
        except (ValueError, TypeError, KeyError, OverflowError):
            raise ApplicationError("monitoring request or evidence invalid", non_retryable=True) from None
        except Exception:
            # Avoid propagating endpoint URLs, SQL parameters or credentials into history.
            raise ApplicationError("monitoring activity unavailable") from None


async def run(args):
    config = read_config(args.config)
    request = {"run_id": args.run_id or str(uuid4()), "tenant": args.tenant,
               "source": config["source_id"], "config_sha256": config_pin(config)}
    validate_request(request)
    client = await connect_temporal(get_settings(), connect_timeout=timedelta(seconds=10))
    queue = queue_for(request["source"])
    if args.mode == "submit":
        handle = await client.start_workflow(
            MonitoringWorkflow.run, request, id="monitoring-" + request["run_id"], task_queue=queue,
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            execution_timeout=timedelta(minutes=10), rpc_timeout=timedelta(seconds=10))
        print(handle.id)
        return
    engine = monitoring_engine()
    try:
        await verify_ingest_role(engine, request)
        activities = MonitoringActivities(config, request["tenant"], engine)
        worker = Worker(client, task_queue=queue, workflows=[MonitoringWorkflow],
                        activities=[activities.collect_monitoring_review], max_concurrent_activities=2)
        await worker.run()
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("worker", "submit"))
    parser.add_argument("--config", required=True)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--run-id", help="canonical UUID; retain it for submission recovery")
    args = parser.parse_args()
    if args.mode == "submit" and not args.run_id:
        parser.error("submit requires a caller-persisted --run-id")
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        return 0
    except Exception:
        print("Monitoring worker or submission unavailable", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
