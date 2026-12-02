"""Read-only Prometheus history to causal anomaly assessment."""

import argparse
import asyncio
import hashlib
import json
import math
import os
import sys
import time
from pathlib import Path

import httpx

from backend.evaluation.telemetry_benchmark import causal_scores

WINDOW = 60
STEP = 60
MAX_BYTES = 64 * 1024


def history_result(payload, end):
    """Require one finite series at every evaluation timestamp; never impute gaps."""
    if type(end) is not int or end < WINDOW * STEP or end % STEP:
        raise ValueError("invalid historical window")
    if (not isinstance(payload, dict) or payload.get("status") != "success"
            or payload.get("warnings") or payload.get("infos")):
        raise ValueError("unusable historical query")
    data = payload.get("data")
    if not isinstance(data, dict) or data.get("resultType") != "matrix":
        raise ValueError("expected a range matrix")
    result = data.get("result")
    if not isinstance(result, list) or len(result) > 1:
        raise ValueError("query must aggregate to one series")
    if not result:
        return {"state": "NO_DATA", "samples": 0, "score": None}
    series = result[0]
    if not isinstance(series, dict) or set(series) != {"metric", "values"} or not isinstance(series["metric"], dict):
        raise ValueError("unsupported range series")
    samples = series["values"]
    if not isinstance(samples, list) or len(samples) != WINDOW + 1:
        raise ValueError("incomplete historical grid")
    values = []
    for expected, sample in zip(range(end - WINDOW * STEP, end + STEP, STEP), samples, strict=True):
        if (not isinstance(sample, list) or len(sample) != 2 or type(sample[0]) not in (int, float)
                or sample[0] != expected or not isinstance(sample[1], str)):
            raise ValueError("misaligned historical sample")
        value = float(sample[1])
        if not math.isfinite(value):
            raise ValueError("nonfinite historical sample")
        values.append(value)
    score = causal_scores(values, window=WINDOW)[-1]
    return {"state": "ANOMALY" if score >= 6 else "NO_ANOMALY_DETECTED", "samples": len(values), "score": score}


async def fetch_history(client, url, query, end):
    from backend.prometheus_alerts import strict_json_loads

    async with asyncio.timeout(8):
        async with client.stream("GET", url, params={"query": query, "start": end - WINDOW * STEP,
                                 "end": end, "step": STEP, "timeout": "3s"}) as response:
            response.raise_for_status()
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise ValueError("unexpected encoding")
            body = bytearray()
            async for chunk in response.aiter_raw():
                if len(body) + len(chunk) > MAX_BYTES:
                    raise ValueError("historical response too large")
                body.extend(chunk)
    return history_result(strict_json_loads(body), end)


async def run(args):
    from backend.database import get_session_maker
    from backend.monitoring_binding import config_pin
    from backend.monitoring_store import check_source
    from backend.operational_review import read_config
    from backend.prometheus_alerts import endpoint

    config = read_config(args.config)
    source = config["source_id"]
    pin = config_pin(config)
    if args.signal == "loki_errors" or args.signal not in config["services"].get(args.service, {}):
        raise ValueError("configured Prometheus signal required")
    query = config["services"][args.service][args.signal]["query"]
    url = endpoint(config["base_url"], False).removesuffix("/alerts") + "/query_range"
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    token = os.getenv("OPSBLAZE_PROMETHEUS_TOKEN")
    if token:
        if not token.isascii() or any(c.isspace() or ord(c) < 32 for c in token):
            raise ValueError("invalid monitoring credential")
        headers["Authorization"] = f"Bearer {token}"
    async with get_session_maker()() as session:
        await check_source(session, args.tenant, source, pin)
    end = int(time.time()) // STEP * STEP
    async with httpx.AsyncClient(headers=headers, timeout=5, trust_env=False, follow_redirects=False) as client:
        result = await fetch_history(client, url, query, end)
    async with get_session_maker()() as session:
        await check_source(session, args.tenant, source, pin)
    return {"scope": "READ_ONLY_HISTORICAL_ANOMALY", "source_id": source, "config_sha256": pin,
            "query_sha256": hashlib.sha256(query.encode()).hexdigest(), "end": end, "step": STEP,
            "window": WINDOW, "threshold": 6, "promotion_eligible": False, **result}


def main():
    from sqlalchemy.exc import SQLAlchemyError

    from backend.alert_triage import write_report

    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("config", "tenant", "service", "signal", "output"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    try:
        if Path(args.output).exists():
            raise FileExistsError("output already exists")
        result = asyncio.run(run(args))
        write_report(args.output, result)
    except (ValueError, TypeError, KeyError, OverflowError, OSError, SQLAlchemyError, httpx.HTTPError, TimeoutError):
        print("Historical monitoring review unavailable", file=sys.stderr)
        return 1
    print(json.dumps(result, allow_nan=False))
    return 2 if result["state"] == "NO_DATA" else 0


if __name__ == "__main__":
    raise SystemExit(main())
