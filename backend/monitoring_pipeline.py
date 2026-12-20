"""One read-only monitoring cycle: collect, persist, review the exact snapshot."""

import argparse
import asyncio
import json
import os
import sqlite3
import sys
from pathlib import Path

import httpx
from sqlalchemy.exc import SQLAlchemyError

from backend.monitoring_binding import config_pin, require_observation_config
from backend.monitoring_projection import identifier, snapshot_digest
from backend.settings import require_external_inference


async def execute_cycle(config, journal, output, *, collect, record, review, publish, persist=None, authorize=None):
    """Persist before investigation; never look up a potentially newer snapshot."""
    if Path(output).exists():
        raise FileExistsError("cycle output already exists")
    observation = await collect(config)
    pin = snapshot_digest(observation)
    if authorize is not None:
        await authorize(observation)
        if snapshot_digest(observation) != pin:
            raise ValueError("observation changed during authorization")
    signals = [signal for group in observation["service_evidence"]["services"].values()
               for signal in group["signals"].values()]
    complete = bool(signals) and all(signal["state"] in ("BREACHED", "WITHIN_THRESHOLD")
                                     and signal.get("complete") is not False for signal in signals)
    if (record(journal, config["source_id"], observation) != pin
            or snapshot_digest(observation) != pin):
        raise ValueError("persisted observation digest mismatch")
    if authorize is not None:
        await authorize(observation)
        if snapshot_digest(observation) != pin:
            raise ValueError("observation changed during authorization")
    triage = await review(observation)
    if (not isinstance(triage, dict) or triage.get("snapshot_sha256") != pin
            or triage.get("status") not in ("COMPLETED", "FAILED_CLOSED", "TURN_LIMIT")
            or snapshot_digest(observation) != pin):
        raise ValueError("review does not match persisted observation")
    result = {"schema_version": 1, "scope": "READ_ONLY_MONITORING_CYCLE",
              "source_id": config["source_id"], "snapshot_sha256": pin,
              "telemetry_complete": complete, "promotion_eligible": False,
              "triage": triage}
    if persist is not None:
        await persist(observation, result)
        result["postgres_persisted"] = True
    publish(output, result)
    return result


def exit_code(result):
    if result["triage"]["status"] != "COMPLETED":
        return 1
    return 0 if result["telemetry_complete"] else 2


async def run_cycle(args):
    from backend.alert_triage import (
        aggregate,
        metric_context,
        reference_decision,
        require_recent_observation,
        run,
        write_report,
    )
    from backend.operational_review import collect_evidence, read_config
    from backend.prometheus_alerts import record_snapshot

    if args.allow_provider:
        require_external_inference()
    config = read_config(args.config)
    tenant = identifier(args.postgres_tenant) if args.postgres_tenant is not None else None
    approved_pin = config_pin(config) if tenant is not None else None
    key = os.getenv("OPENAI_API_KEY") if args.allow_provider else None
    if args.allow_provider and not key:
        raise ValueError("provider credential required")

    async def collect(settings):
        if tenant is not None:
            from backend.database import get_session_maker
            from backend.monitoring_store import check_source

            async with get_session_maker()() as session:
                await check_source(session, tenant, settings["source_id"], approved_pin)
        return await collect_evidence(settings, token=os.getenv("OPSBLAZE_PROMETHEUS_TOKEN"),
                                      loki_token=os.getenv("OPSBLAZE_LOKI_TOKEN"),
                                      allow_loopback_http=args.allow_loopback_http)

    async def review(observation):
        require_recent_observation(observation, args.max_age_seconds)
        if args.allow_provider:
            return await run(observation, args.model, key)
        return {"scope": "LOCAL_RULE_TRIAGE", "status": "COMPLETED",
                "snapshot_sha256": snapshot_digest(observation),
                "decision": reference_decision(aggregate(observation), metric_context(observation))}

    async def authorize(observation):
        from backend.database import get_session_maker
        from backend.monitoring_store import check_source

        require_observation_config(observation, approved_pin)
        async with get_session_maker()() as session:
            await check_source(session, tenant, config["source_id"], approved_pin)

    async def persist(observation, cycle):
        from backend.database import get_session_maker
        from backend.monitoring_store import save_cycle

        async with get_session_maker()() as session:
            await save_cycle(session, tenant, config["source_id"], observation, cycle)

    return await execute_cycle(config, args.journal, args.output, collect=collect,
                               record=record_snapshot, review=review, publish=write_report,
                               persist=persist if tenant is not None else None,
                               authorize=authorize if tenant is not None else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--journal", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--postgres-tenant", help="explicit authorized tenant for aggregate DB publication")
    parser.add_argument("--allow-loopback-http", action="store_true")
    parser.add_argument("--allow-provider", action="store_true")
    parser.add_argument("--model")
    parser.add_argument("--max-age-seconds", type=int, default=300)
    args = parser.parse_args()
    if args.allow_provider != bool(args.model):
        parser.error("--model and --allow-provider must be supplied together")
    if args.model and (not 1 <= len(args.model) <= 128 or any(c.isspace() or not c.isprintable() for c in args.model)):
        parser.error("invalid model identifier")
    if not 1 <= args.max_age_seconds <= 3600:
        parser.error("invalid observation age limit")
    try:
        result = asyncio.run(run_cycle(args))
    except (ValueError, TypeError, KeyError, OverflowError, OSError, sqlite3.Error, SQLAlchemyError, httpx.HTTPError, TimeoutError):
        print("Monitoring cycle failed; no recovery authorized. Check configuration, journal and output.", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))
    return exit_code(result)


if __name__ == "__main__":
    raise SystemExit(main())
