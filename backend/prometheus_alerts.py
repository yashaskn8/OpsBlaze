"""Read-only operator connector for Prometheus active alerts; never starts recovery."""

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import sqlite3
import sys
from urllib.parse import urlsplit

import httpx

MAX_BYTES = 2 * 1024 * 1024
MAX_ALERTS = 5000
LABELS = ("alertname", "severity", "service")


def endpoint(base_url: str, allow_loopback_http: bool = False) -> str:
    if any(c.isspace() or ord(c) < 32 for c in base_url):
        raise ValueError("invalid Prometheus base URL")
    url = urlsplit(base_url)
    if (not url.hostname or url.username is not None or url.password is not None
            or url.query or url.fragment or "\\" in base_url):
        raise ValueError("invalid Prometheus base URL")
    if url.scheme != "https" and not (
        allow_loopback_http and url.scheme == "http"
        and url.hostname in {"127.0.0.1", "::1"}
    ):
        raise ValueError("HTTPS required outside explicit loopback development")
    return base_url.rstrip("/") + "/api/v1/alerts"


def normalize(payload: object) -> list[dict]:
    if not isinstance(payload, dict) or payload.get("status") != "success":
        raise ValueError("Prometheus did not return success")
    data = payload.get("data")
    alerts = data.get("alerts") if isinstance(data, dict) else None
    if not isinstance(alerts, list) or len(alerts) > MAX_ALERTS:
        raise ValueError("invalid or oversized alerts list")
    result = []
    for alert in alerts:
        if not isinstance(alert, dict) or alert.get("state") not in ("pending", "firing"):
            raise ValueError("invalid alert state")
        labels = alert.get("labels")
        active = alert.get("activeAt")
        if not isinstance(labels, dict) or not isinstance(active, str):
            raise ValueError("invalid alert fields")
        selected = {key: labels[key] for key in LABELS if key in labels}
        if not selected.get("alertname") or any(
            not isinstance(v, str) or not 1 <= len(v) <= 256
            or any(ord(c) < 32 or ord(c) == 127 for c in v)
            for v in selected.values()
        ):
            raise ValueError("invalid selected alert labels")
        stamp = datetime.fromisoformat(active.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise ValueError("alert timestamp must include timezone")
        result.append({"labels": selected, "state": alert["state"],
                       "active_at": stamp.astimezone(timezone.utc).isoformat()})
    return result


async def collect(base_url: str, *, token: str | None = None,
                  allow_loopback_http: bool = False) -> dict:
    url = endpoint(base_url, allow_loopback_http)
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    if token:
        if not url.startswith("https://") or not token.isascii() or any(c.isspace() for c in token):
            raise ValueError("bearer credentials require HTTPS and valid token format")
        headers["Authorization"] = f"Bearer {token}"
    async with asyncio.timeout(15):
        async with httpx.AsyncClient(timeout=5, follow_redirects=False, trust_env=False) as client:
            async with client.stream("GET", url, headers=headers) as response:
                response.raise_for_status()
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ValueError("compressed response unsupported")
                body = bytearray()
                async for chunk in response.aiter_raw():
                    if len(body) + len(chunk) > MAX_BYTES:
                        raise ValueError("Prometheus response exceeds size limit")
                    body.extend(chunk)
    alerts = normalize(json.loads(body))
    return {"schema_version": 1, "source": "prometheus_active_alerts",
            "observed_at": datetime.now(timezone.utc).isoformat(), "alerts": alerts}


JOURNAL_RETENTION = 100


def _journal_connection(path: str, source_id: str) -> sqlite3.Connection:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", source_id):
        raise ValueError("invalid journal source ID")
    # The operator must choose a private directory. Protect newly created files.
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        pass
    else:
        os.close(fd)
    connection = sqlite3.connect(path, timeout=5)
    return connection


def record_snapshot(path: str, source_id: str, report: dict) -> str:
    """Persist a successful observation, not a recovery or alert-resolution event."""
    body = json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False)
    digest = hashlib.sha256(body.encode()).hexdigest()
    connection = _journal_connection(path, source_id)
    try:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("""CREATE TABLE IF NOT EXISTS alert_snapshots (
                sequence INTEGER PRIMARY KEY, source_id TEXT NOT NULL,
                digest TEXT NOT NULL, body TEXT NOT NULL,
                UNIQUE(source_id, digest))""")
            connection.execute("""CREATE INDEX IF NOT EXISTS ix_alert_snapshot_source_sequence
                ON alert_snapshots(source_id, sequence DESC)""")
            connection.execute("""INSERT INTO alert_snapshots(source_id, digest, body)
                VALUES (?, ?, ?) ON CONFLICT(source_id, digest) DO NOTHING""",
                (source_id, digest, body))
            connection.execute("""DELETE FROM alert_snapshots WHERE source_id = ?
                AND sequence NOT IN (SELECT sequence FROM alert_snapshots
                WHERE source_id = ? ORDER BY sequence DESC LIMIT ?)""",
                (source_id, source_id, JOURNAL_RETENTION))
    finally:
        connection.close()
    return digest


def latest_snapshot(path: str, source_id: str) -> dict:
    if not os.path.isfile(path):
        raise ValueError("journal not found")
    connection = _journal_connection(path, source_id)
    try:
        row = connection.execute("""SELECT digest, body FROM alert_snapshots
            WHERE source_id = ? ORDER BY sequence DESC LIMIT 1""", (source_id,)).fetchone()
    finally:
        connection.close()
    if row is None:
        raise ValueError("no observation for configured source")
    digest, body = row
    if hashlib.sha256(body.encode()).hexdigest() != digest:
        raise ValueError("journal snapshot digest mismatch")
    return json.loads(body)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url")
    parser.add_argument("--allow-loopback-http", action="store_true")
    parser.add_argument("--journal", help="private local SQLite journal path")
    parser.add_argument("--source-id", help="operator-assigned monitoring source identifier")
    parser.add_argument("--latest", action="store_true", help="read latest recorded observation")
    args = parser.parse_args()
    if bool(args.journal) != bool(args.source_id):
        parser.error("--journal and --source-id must be supplied together")
    if args.latest:
        if not args.journal or args.base_url or args.allow_loopback_http:
            parser.error("--latest requires a journal and no network options")
    elif not args.base_url:
        parser.error("--base-url is required for collection")
    try:
        if args.latest:
            report = latest_snapshot(args.journal, args.source_id)
        else:
            report = asyncio.run(collect(args.base_url, token=os.getenv("OPSBLAZE_PROMETHEUS_TOKEN"),
                                         allow_loopback_http=args.allow_loopback_http))
            if args.journal:
                record_snapshot(args.journal, args.source_id, report)
    except (ValueError, TypeError, OverflowError, OSError, sqlite3.Error, httpx.HTTPError, TimeoutError):
        print("Prometheus observation failed; check endpoint, credentials, API response or journal.", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
