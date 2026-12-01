"""Collect a bounded, configured, read-only service evidence snapshot."""

import argparse
import asyncio
from contextlib import AsyncExitStack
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

from backend.dashboard_projection import bounded_measurement, dashboard_query_count
from backend.evidence_consistency import validate_service_counts
from backend.metric_evidence import BURN_PAIRS, BURN_WINDOWS, validate_signal
from backend.prometheus_alerts import collect, endpoint, record_snapshot, strict_json_loads

SIGNALS = ("latency", "errors", "traffic", "saturation", "loki_errors")
MAX_SERVICES = 8
MAX_QUERIES = 40
MAX_CONFIG_BYTES = 64 * 1024
MAX_QUERY_BYTES = 64 * 1024
SOURCE_ID = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")


def read_config(path):
    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_CONFIG_BYTES + 1)
    if len(raw) > MAX_CONFIG_BYTES:
        raise ValueError("configuration too large")
    return validate_config(strict_json_loads(raw))


def validate_config(config):
    required = {"source_id", "base_url", "services"}
    if not isinstance(config, dict) or not required <= set(config) <= required | {"loki", "slos", "dashboard"}:
        raise ValueError("invalid configuration fields")
    if not isinstance(config["source_id"], str) or not SOURCE_ID.fullmatch(config["source_id"]):
        raise ValueError("invalid source ID")
    if not isinstance(config["base_url"], str) or len(config["base_url"]) > 2048:
        raise ValueError("invalid base URL")
    if "loki" in config:
        loki = config["loki"]
        if (not isinstance(loki, dict) or set(loki) != {"base_url", "tenant_id"}
                or not isinstance(loki["base_url"], str) or len(loki["base_url"]) > 2048
                or (loki["tenant_id"] is not None and (not isinstance(loki["tenant_id"], str)
                    or not SOURCE_ID.fullmatch(loki["tenant_id"])) )):
            raise ValueError("invalid Loki configuration; one tenant only")
    services = config["services"]
    if not isinstance(services, dict) or not 1 <= len(services) <= MAX_SERVICES:
        raise ValueError("invalid service count")
    for service, signals in services.items():
        if (not isinstance(service, str) or not 1 <= len(service) <= 128
                or any(ord(c) < 32 for c in service)):
            raise ValueError("invalid service label")
        if not isinstance(signals, dict) or not signals or not set(signals) <= set(SIGNALS):
            raise ValueError("invalid signal configuration")
        if "loki_errors" in signals and "loki" not in config:
            raise ValueError("Loki signal requires Loki configuration")
        for rule in signals.values():
            if not isinstance(rule, dict) or set(rule) != {"query", "threshold", "direction"}:
                raise ValueError("invalid signal rule")
            if not isinstance(rule["query"], str) or not 1 <= len(rule["query"].strip()) <= 2048:
                raise ValueError("invalid query")
            if type(rule["threshold"]) not in (int, float) or not math.isfinite(rule["threshold"]):
                raise ValueError("invalid threshold")
            if rule["direction"] not in ("above", "below"):
                raise ValueError("invalid threshold direction")
    if "loki" in config and not any("loki_errors" in signals for signals in services.values()):
        raise ValueError("unused Loki configuration")
    slos = config.get("slos", {})
    if not isinstance(slos, dict) or not set(slos) <= set(services):
        raise ValueError("SLOs must reference configured services")
    for slo in slos.values():
        if not isinstance(slo, dict) or set(slo) != {"objective", "queries"}:
            raise ValueError("invalid SLO configuration")
        objective = slo["objective"]
        if type(objective) not in (int, float) or not 0 < objective < 1:
            raise ValueError("SLO objective must be between zero and one")
        queries = slo["queries"]
        if not isinstance(queries, dict) or set(queries) != set(BURN_WINDOWS) or any(
                not isinstance(query, str) or not 1 <= len(query.strip()) <= 2048 for query in queries.values()):
            raise ValueError("SLO requires four configured error-ratio queries")
    if sum(map(len, services.values())) + len(slos) * len(BURN_WINDOWS) + dashboard_query_count(config) > MAX_QUERIES:
        raise ValueError("configuration exceeds total query budget")
    return config


def evaluate_slo(objective, observations):
    """Evaluate 30-day multi-window burn pairs; unknown windows cannot imply health."""
    budget = 1 - objective
    windows = {}
    for name, threshold in BURN_WINDOWS.items():
        item = observations[name]
        value = item["value"]
        available = value is not None and 0 <= value <= 1 and item["state"] in {"BREACHED", "WITHIN_THRESHOLD"}
        state = ("BREACHED" if value > budget * threshold else "WITHIN_THRESHOLD") if available else (
            "NO_DATA" if value is None and item["state"] == "NO_DATA" else "UNAVAILABLE")
        windows[name] = {**item, "value": value if available else None,
                         "state": state, "burn_rate": value / budget if available else None,
                         "burn_threshold": threshold}
    breached = [short + "/" + long for short, long, _ in BURN_PAIRS
                if all(windows[w]["state"] == "BREACHED" for w in (short, long))]
    incomplete = any(window["burn_rate"] is None for window in windows.values())
    return {"source": "prometheus", "budget_period_days": 30, "objective": objective,
            "state": "BREACHED" if breached else "UNAVAILABLE" if incomplete else "WITHIN_THRESHOLD",
            "breached_pairs": breached, "complete": not incomplete, "windows": windows}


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


async def query_signal(client, query_url, rule, instant, *, loki=False):
    """Never accept a model- or alert-supplied query; rules come from local config."""
    query_hash = hashlib.sha256(rule["query"].encode()).hexdigest()
    base = {"query_sha256": query_hash, "threshold": rule["threshold"], "direction": rule["direction"],
            "source": "loki" if loki else "prometheus"}
    params = {"query": rule["query"], "time": datetime.fromtimestamp(instant, timezone.utc).isoformat()} if loki else {
        "query": rule["query"], "time": instant, "timeout": "3s"}
    try:
        async with asyncio.timeout(6):
            async with client.stream("GET", query_url, params=params) as response:
                response.raise_for_status()
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ValueError("unexpected encoding")
                body = bytearray()
                async for chunk in response.aiter_raw():
                    if len(body) + len(chunk) > MAX_QUERY_BYTES:
                        raise ValueError("oversized query result")
                    body.extend(chunk)
        value = parse_value(strict_json_loads(body), instant)
    except (ValueError, TypeError, OverflowError, httpx.HTTPError, TimeoutError, RecursionError):
        return {**base, "state": "UNAVAILABLE", "value": None}
    if value is None:
        return {**base, "state": "NO_DATA", "value": None}
    breached = value > rule["threshold"] if rule["direction"] == "above" else value < rule["threshold"]
    return {**base, "state": "BREACHED" if breached else "WITHIN_THRESHOLD", "value": value}


async def collect_evidence(config, *, token=None, loki_token=None, allow_loopback_http=False):
    config = validate_config(config)
    url = endpoint(config["base_url"], allow_loopback_http)
    query_url = url.removesuffix("/alerts") + "/query"
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    if token:
        if not url.startswith("https://") or not token.isascii() or any(c.isspace() or ord(c) < 32 for c in token):
            raise ValueError("bearer credentials require HTTPS and valid token format")
        headers["Authorization"] = f"Bearer {token}"
    loki_url = None
    loki_headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    if "loki" in config:
        loki_url = endpoint(config["loki"]["base_url"], allow_loopback_http).removesuffix("/api/v1/alerts") + "/loki/api/v1/query"
        if loki_token:
            if not loki_url.startswith("https://") or not loki_token.isascii() or any(c.isspace() or ord(c) < 32 for c in loki_token):
                raise ValueError("Loki bearer credentials require HTTPS and valid token format")
            loki_headers["Authorization"] = f"Bearer {loki_token}"
        if config["loki"]["tenant_id"] is not None:
            loki_headers["X-Scope-OrgID"] = config["loki"]["tenant_id"]
    async with asyncio.timeout(90):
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
        async with AsyncExitStack() as stack:
            def client_for(request_headers):
                return httpx.AsyncClient(headers=request_headers, timeout=5, follow_redirects=False, trust_env=False,
                                         limits=httpx.Limits(max_connections=4, max_keepalive_connections=4))
            client = await stack.enter_async_context(client_for(headers))
            loki_client = await stack.enter_async_context(client_for(loki_headers)) if loki_url else None

            async def inspect(service, name, rule):
                async with semaphore:
                    is_loki = name == "loki_errors"
                    groups[service]["signals"][name] = await query_signal(
                        loki_client if is_loki else client, loki_url if is_loki else query_url, rule, instant, loki=is_loki)
            slos = config.get("slos", {})
            observed_slos = {service: {} for service in slos}

            async def inspect_slo(service, window, query):
                async with semaphore:
                    rule = {"query": query, "threshold": (1 - slos[service]["objective"]) * BURN_WINDOWS[window],
                            "direction": "above"}
                    observed_slos[service][window] = await query_signal(client, query_url, rule, instant)

            dashboard = {service: {"region": spec["region"], "measurements": {}}
                         for service, spec in config.get("dashboard", {}).items()}

            async def inspect_dashboard(service, name, query):
                async with semaphore:
                    rule = {"query": query, "threshold": 0, "direction": "above"}
                    result = await query_signal(client, query_url, rule, instant)
                    dashboard[service]["measurements"][name] = bounded_measurement(name, result["value"])

            await asyncio.gather(
                *(inspect_dashboard(service, name, query) for service, spec in config.get("dashboard", {}).items()
                  for name, query in spec["queries"].items()),
                *(inspect(service, name, rule) for service, rules in config["services"].items() for name, rule in rules.items()),
                *(inspect_slo(service, window, query) for service, slo in slos.items() for window, query in slo["queries"].items()),
            )
            for service, slo in slos.items():
                groups[service]["signals"]["slo_burn"] = evaluate_slo(slo["objective"], observed_slos[service])
    config_bytes = json.dumps(config, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    report.update(service_evidence={"version": 1, "evaluated_at": instant,
                                    "config_sha256": hashlib.sha256(config_bytes).hexdigest(),
                                    "unmatched_alerts": unmatched, "services": groups})
    if dashboard:
        report["service_evidence"]["dashboard"] = dashboard
    validate_service_counts(report, groups)
    for group in groups.values():
        for name, item in group["signals"].items():
            validate_signal(name, item)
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
                                              loki_token=os.getenv("OPSBLAZE_LOKI_TOKEN"),
                                              allow_loopback_http=args.allow_loopback_http))
        digest = record_snapshot(args.journal, config["source_id"], report)
    except (ValueError, TypeError, OverflowError, OSError, sqlite3.Error, httpx.HTTPError, TimeoutError):
        print("Evidence collection failed; check local configuration, monitoring endpoint and journal.", file=sys.stderr)
        return 1
    print(json.dumps({"snapshot_sha256": digest, "observation": report}, ensure_ascii=True, allow_nan=False))
    signals = [signal for group in report["service_evidence"]["services"].values()
               for signal in group["signals"].values()]
    return 2 if any(signal["state"] in ("NO_DATA", "UNAVAILABLE") or signal.get("complete") is False
                    for signal in signals) else 0


if __name__ == "__main__":
    raise SystemExit(main())
