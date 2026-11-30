"""Collect a bounded, configured, read-only service evidence snapshot."""

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys

import httpx

from backend.prometheus_alerts import collect, endpoint, record_snapshot

SIGNALS = ("latency", "errors", "traffic", "saturation")
MAX_SERVICES = 8
MAX_CONFIG_BYTES = 64 * 1024
MAX_QUERY_BYTES = 64 * 1024
SOURCE_ID = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")


def read_config(path):
    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_CONFIG_BYTES + 1)
    if len(raw) > MAX_CONFIG_BYTES:
        raise ValueError("configuration too large")
    return validate_config(json.loads(raw))


def validate_config(config):
    if not isinstance(config, dict) or set(config) != {"source_id", "base_url", "services"}:
        raise ValueError("invalid configuration fields")
    if not isinstance(config["source_id"], str) or not SOURCE_ID.fullmatch(config["source_id"]):
        raise ValueError("invalid source ID")
    if not isinstance(config["base_url"], str) or len(config["base_url"]) > 2048:
        raise ValueError("invalid base URL")
    services = config["services"]
    if not isinstance(services, dict) or not 1 <= len(services) <= MAX_SERVICES:
        raise ValueError("invalid service count")
    for service, signals in services.items():
        if (not isinstance(service, str) or not 1 <= len(service) <= 128
                or any(ord(c) < 32 for c in service)):
            raise ValueError("invalid service label")
        if not isinstance(signals, dict) or not signals or not set(signals) <= set(SIGNALS):
            raise ValueError("invalid signal configuration")
        for rule in signals.values():
            if not isinstance(rule, dict) or set(rule) != {"query", "threshold", "direction"}:
                raise ValueError("invalid signal rule")
            if not isinstance(rule["query"], str) or not 1 <= len(rule["query"].strip()) <= 2048:
                raise ValueError("invalid query")
            if type(rule["threshold"]) not in (int, float) or not math.isfinite(rule["threshold"]):
                raise ValueError("invalid threshold")
            if rule["direction"] not in ("above", "below"):
                raise ValueError("invalid threshold direction")
    return config


def parse_value(payload, instant):
    """Only a single finite scalar or a single-series vector is supported."""
    if not isinstance(payload, dict) or payload.get("status") != "success" or payload.get("warnings") or payload.get("infos"):
        raise ValueError("unusable query response")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ValueError("invalid query data")
    result = data.get("result")
    if data.get("resultType") == "vector":
        if not isinstance(result, list) or len(result) > 1:
            raise ValueError("query must aggregate to one series")
        if not result:
            return None
        if not isinstance(result[0], dict):
            raise ValueError("invalid vector result")
        result = result[0].get("value")
    elif data.get("resultType") != "scalar":
        raise ValueError("unsupported result type")
    if not isinstance(result, list) or len(result) != 2 or type(result[0]) not in (int, float) or not isinstance(result[1], str):
        raise ValueError("invalid sample")
    stamp, value = float(result[0]), float(result[1])
    if not math.isfinite(stamp) or abs(stamp - instant) > 1 or not math.isfinite(value):
        raise ValueError("invalid or mismatched evaluation timestamp/value")
    return value


async def query_signal(client, query_url, rule, instant):
    """Never accept a model- or alert-supplied query; rules come from local config."""
    query_hash = hashlib.sha256(rule["query"].encode()).hexdigest()
    base = {"query_sha256": query_hash, "threshold": rule["threshold"], "direction": rule["direction"]}
    try:
        async with client.stream("GET", query_url, params={"query": rule["query"], "time": instant, "timeout": "3s"}) as response:
            response.raise_for_status()
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise ValueError("unexpected encoding")
            body = bytearray()
            async for chunk in response.aiter_raw():
                if len(body) + len(chunk) > MAX_QUERY_BYTES:
                    raise ValueError("oversized query result")
                body.extend(chunk)
        value = parse_value(json.loads(body), instant)
    except (ValueError, TypeError, OverflowError, httpx.HTTPError):
        return {**base, "state": "UNAVAILABLE", "value": None}
    if value is None:
        return {**base, "state": "NO_DATA", "value": None}
    breached = value > rule["threshold"] if rule["direction"] == "above" else value < rule["threshold"]
    return {**base, "state": "BREACHED" if breached else "WITHIN_THRESHOLD", "value": value}


async def collect_evidence(config, *, token=None, allow_loopback_http=False):
    config = validate_config(config)
    url = endpoint(config["base_url"], allow_loopback_http)
    query_url = url.removesuffix("/alerts") + "/query"
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    if token:
        if not url.startswith("https://") or not token.isascii() or any(c.isspace() or ord(c) < 32 for c in token):
            raise ValueError("bearer credentials require HTTPS and valid token format")
        headers["Authorization"] = f"Bearer {token}"
    async with asyncio.timeout(60):
        report = await collect(config["base_url"], token=token, allow_loopback_http=allow_loopback_http)
        instant = datetime.now(timezone.utc).timestamp()
        groups = {service: {"firing": 0, "pending": 0, "signals": {}} for service in config["services"]}
        unmatched = 0
        for alert in report["alerts"]:
            group = groups.get(alert["labels"].get("service"))
            if group is None:
                unmatched += 1
            else:
                group[alert["state"]] += 1
        semaphore = asyncio.Semaphore(4)
        async with httpx.AsyncClient(headers=headers, timeout=5, follow_redirects=False, trust_env=False,
                                     limits=httpx.Limits(max_connections=4, max_keepalive_connections=4)) as client:
            async def inspect(service, name, rule):
                async with semaphore:
                    groups[service]["signals"][name] = await query_signal(client, query_url, rule, instant)
            await asyncio.gather(*(inspect(service, name, rule) for service, rules in config["services"].items()
                                   for name, rule in rules.items()))
    config_bytes = json.dumps(config, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    report.update(service_evidence={"version": 1, "evaluated_at": instant,
                                    "config_sha256": hashlib.sha256(config_bytes).hexdigest(),
                                    "unmatched_alerts": unmatched, "services": groups})
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--journal", required=True)
    parser.add_argument("--allow-loopback-http", action="store_true")
    args = parser.parse_args()
    try:
        config = read_config(args.config)
        report = asyncio.run(collect_evidence(config, token=os.getenv("OPSBLAZE_PROMETHEUS_TOKEN"),
                                              allow_loopback_http=args.allow_loopback_http))
        digest = record_snapshot(args.journal, config["source_id"], report)
    except (ValueError, TypeError, OverflowError, OSError, sqlite3.Error, httpx.HTTPError, TimeoutError):
        print("Evidence collection failed; check local configuration, monitoring endpoint and journal.", file=sys.stderr)
        return 1
    print(json.dumps({"snapshot_sha256": digest, "observation": report}, ensure_ascii=True, allow_nan=False))
    states = [signal["state"] for group in report["service_evidence"]["services"].values()
              for signal in group["signals"].values()]
    return 2 if any(state in ("NO_DATA", "UNAVAILABLE") for state in states) else 0


if __name__ == "__main__":
    raise SystemExit(main())
