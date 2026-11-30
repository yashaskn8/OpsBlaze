"""One read-only monitoring cycle: collect, persist, review the exact snapshot."""

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys

import httpx


def snapshot_digest(report):
    return hashlib.sha256(json.dumps(report, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


async def execute_cycle(config, journal, output, *, collect, record, review, publish):
    """Persist before investigation; never look up a potentially newer snapshot."""
    if Path(output).exists():
        raise FileExistsError("cycle output already exists")
    observation = await collect(config)
    pin = snapshot_digest(observation)
    signals = [signal for group in observation["service_evidence"]["services"].values()
               for signal in group["signals"].values()]
    complete = bool(signals) and all(signal["state"] in ("BREACHED", "WITHIN_THRESHOLD")
                                     and signal.get("complete") is not False for signal in signals)
    if (record(journal, config["source_id"], observation) != pin
            or snapshot_digest(observation) != pin):
        raise ValueError("persisted observation digest mismatch")
    triage = await review(observation)
    if (not isinstance(triage, dict) or triage.get("snapshot_sha256") != pin
            or triage.get("status") not in ("COMPLETED", "FAILED_CLOSED", "TURN_LIMIT")
            or snapshot_digest(observation) != pin):
        raise ValueError("review does not match persisted observation")
    result = {"schema_version": 1, "scope": "READ_ONLY_MONITORING_CYCLE",
              "source_id": config["source_id"], "snapshot_sha256": pin,
              "telemetry_complete": complete, "promotion_eligible": False,
              "triage": triage}
    publish(output, result)
    return result


def exit_code(result):
    if result["triage"]["status"] != "COMPLETED":
        return 1
    return 0 if result["telemetry_complete"] else 2


async def run_cycle(args):
    from backend.alert_triage import (aggregate, metric_context, reference_decision,
                                      require_recent_observation, run, write_report)
    from backend.operational_review import collect_evidence, read_config
    from backend.prometheus_alerts import record_snapshot

    config = read_config(args.config)
    key = os.getenv("OPENAI_API_KEY") if args.allow_provider else None
    if args.allow_provider and not key:
        raise ValueError("provider credential required")

    async def collect(settings):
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

    return await execute_cycle(config, args.journal, args.output, collect=collect,
                               record=record_snapshot, review=review, publish=write_report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--journal", required=True)
    parser.add_argument("--output", required=True, type=Path)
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
    except (ValueError, TypeError, KeyError, OverflowError, OSError, sqlite3.Error, httpx.HTTPError, TimeoutError):
        print("Monitoring cycle failed; no recovery authorized. Check configuration, journal and output.", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))
    return exit_code(result)


if __name__ == "__main__":
    raise SystemExit(main())
