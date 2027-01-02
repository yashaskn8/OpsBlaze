"""Read-only operator connector for Prometheus active alerts; never starts recovery."""

import argparse
import asyncio
import hashlib
import json
import os
import re
import sqlite3
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from backend.strict_json import strict_json_loads

MAX_BYTES = 2 * 1024 * 1024
MAX_ALERTS = 5000
LABELS = ("alertname", "severity", "service")
MAX_JOURNAL_BYTES = 4 * 1024 * 1024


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
    # Compare complete label sets only in memory; never store private labels.
    seen = {}
    for alert in alerts:
        if not isinstance(alert, dict) or alert.get("state") not in ("pending", "firing"):
            raise ValueError("invalid alert state")
        labels = alert.get("labels")
        active = alert.get("activeAt")
        if not isinstance(labels, dict) or not isinstance(active, str):
            raise ValueError("invalid alert fields")
        if any(not isinstance(k, str) or not isinstance(v, str) for k, v in labels.items()):
            raise ValueError("invalid full alert identity")
        identity = tuple(sorted(labels.items()))
        selected = {key: labels[key] for key in LABELS if key in labels}
        if not selected.get("alertname") or any(
            not isinstance(v, str) or not 1 <= len(v) <= 256
            or any(ord(c) < 32 or ord(c) == 127 for c in v)
            for v in selected.values()
        ):
            raise ValueError("invalid selected alert labels")
        stamp = datetime.fromisoformat(active)
        if stamp.tzinfo is None:
            raise ValueError("alert timestamp must include timezone")
        active_at = stamp.astimezone(UTC).isoformat()
        occurrence = (alert["state"], active_at)
        if identity in seen:
            if seen[identity] != occurrence:
                raise ValueError("conflicting active alert identity")
            continue
        seen[identity] = occurrence
        result.append({"labels": selected, "state": alert["state"], "active_at": active_at})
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
        async with (
            httpx.AsyncClient(timeout=5, follow_redirects=False, trust_env=False) as client,
            client.stream("GET", url, headers=headers) as response,
        ):
            response.raise_for_status()
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise ValueError("compressed response unsupported")
            body = bytearray()
            async for chunk in response.aiter_raw():
                if len(body) + len(chunk) > MAX_BYTES:
                    raise ValueError("Prometheus response exceeds size limit")
                body.extend(chunk)
    alerts = normalize(strict_json_loads(body))
    return {"schema_version": 1, "source": "prometheus_active_alerts",
            "observed_at": datetime.now(UTC).isoformat(), "alerts": alerts}


JOURNAL_RETENTION = 100


def _journal_connection(path: str, source_id: str, *, read_only: bool = False) -> sqlite3.Connection:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", source_id):
        raise ValueError("invalid journal source ID")
    # A trusted private parent directory is required to prevent path replacement.
    if not read_only:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
    try:
        info = os.lstat(path)
    except FileNotFoundError as exc:
        raise ValueError("journal not found") from exc
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("journal must be a regular file without extra links")
    if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise ValueError("journal must be owned by the operator and private")
    if read_only:
        return sqlite3.connect(Path(path).absolute().as_uri() + "?mode=ro", uri=True, timeout=5)
    return sqlite3.connect(path, timeout=5)


def _observation_utc(report: object) -> str | None:
    """Order by the supplied observation time, not by the journal write clock."""
    if not isinstance(report, dict) or "observed_at" not in report:
        # Old un-timestamped local journal documents retain insertion order.
        return None
    value = report["observed_at"]
    if not isinstance(value, str):
        raise ValueError("invalid observation timestamp")
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError("missing timezone")
        # Fixed precision UTC text preserves chronological ordering, including
        # sub-millisecond observations and equivalent non-UTC offsets.
        return stamp.astimezone(UTC).isoformat(timespec="microseconds")
    except (ValueError, OverflowError) as exc:
        raise ValueError("invalid observation timestamp") from exc


def _decode_journal_row(digest, body):
    if not isinstance(body, str):
        raise ValueError("invalid or oversized journal snapshot")
    if hashlib.sha256(body.encode()).hexdigest() != digest:
        raise ValueError("journal snapshot digest mismatch")
    return strict_json_loads(body)


def _journal_has_observation_index(connection):
    return any(row[1] == "observation_utc"
               for row in connection.execute("PRAGMA table_info(alert_snapshots)"))


def _journal_body_expression():
    return "CASE WHEN length(CAST(body AS BLOB)) <= ? THEN body ELSE NULL END"


def _backfill_observation_index(connection, source_id):
    """Backfill only this retained source, without changing JSON or its digest."""
    updates = []
    rows = connection.execute(f"""SELECT sequence, digest, {_journal_body_expression()}
        FROM alert_snapshots WHERE source_id = ? AND observation_utc IS NULL
        LIMIT ?""", (MAX_JOURNAL_BYTES, source_id, JOURNAL_RETENTION + 1))
    for count, (sequence, digest, body) in enumerate(rows, 1):
        if count > JOURNAL_RETENTION:
            raise ValueError("journal source exceeds retention bound")
        stamp = _observation_utc(_decode_journal_row(digest, body))
        if stamp is not None:
            updates.append((stamp, sequence))
    connection.executemany("UPDATE alert_snapshots SET observation_utc = ? WHERE sequence = ?", updates)


def record_snapshot(path: str, source_id: str, report: dict) -> str:
    """Persist a successful observation, not a recovery or alert-resolution event."""
    body = json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if len(body.encode()) > MAX_JOURNAL_BYTES:
        raise ValueError("journal snapshot exceeds size limit")
    # Derive the index from the exact immutable JSON we're about to store,
    # not a second read of the caller's potentially mutable document.
    stamp = _observation_utc(strict_json_loads(body))
    digest = hashlib.sha256(body.encode()).hexdigest()
    connection = _journal_connection(path, source_id)
    try:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("""CREATE TABLE IF NOT EXISTS alert_snapshots (
                sequence INTEGER PRIMARY KEY, source_id TEXT NOT NULL,
                digest TEXT NOT NULL, body TEXT NOT NULL, observation_utc TEXT,
                UNIQUE(source_id, digest))""")
            if not _journal_has_observation_index(connection):
                # A local additive index migration; immutable original
                # observation bodies and hashes remain byte-for-byte intact.
                connection.execute("ALTER TABLE alert_snapshots ADD COLUMN observation_utc TEXT")
            connection.execute("""CREATE INDEX IF NOT EXISTS ix_alert_snapshot_source_sequence
                ON alert_snapshots(source_id, sequence DESC)""")
            connection.execute("""CREATE INDEX IF NOT EXISTS ix_alert_snapshot_source_observation
                ON alert_snapshots(source_id, observation_utc DESC, sequence DESC)""")
            _backfill_observation_index(connection, source_id)
            connection.execute("""INSERT INTO alert_snapshots(source_id, digest, body, observation_utc)
                VALUES (?, ?, ?, ?) ON CONFLICT(source_id, digest) DO NOTHING""",
                (source_id, digest, body, stamp))
            # Timestamped observations outrank untimestamped legacy documents;
            # equal supplied timestamps keep deterministic insertion ordering.
            # A late save therefore cannot evict a newer observed state.
            connection.execute("""DELETE FROM alert_snapshots WHERE source_id = ?
                AND sequence NOT IN (SELECT sequence FROM alert_snapshots
                WHERE source_id = ? ORDER BY observation_utc DESC, sequence DESC LIMIT ?)""",
                (source_id, source_id, JOURNAL_RETENTION))
            kept = connection.execute(
                "SELECT body, observation_utc FROM alert_snapshots WHERE source_id = ? AND digest = ?",
                (source_id, digest),
            ).fetchone()
            if kept is None:
                raise ValueError("observation outside retained chronology")
            if kept != (body, stamp):
                raise ValueError("conflicting immutable journal observation")
    finally:
        connection.close()
    return digest


def _latest_without_complete_index(connection, source_id):
    """Read an old journal before any migration, using its bounded retained rows."""
    best_key = None
    best = None
    rows = connection.execute(f"""SELECT sequence, digest, {_journal_body_expression()}
        FROM alert_snapshots WHERE source_id = ? LIMIT ?""",
        (MAX_JOURNAL_BYTES, source_id, JOURNAL_RETENTION + 1))
    for count, (sequence, digest, body) in enumerate(rows, 1):
        if count > JOURNAL_RETENTION:
            raise ValueError("journal source exceeds retention bound")
        report = _decode_journal_row(digest, body)
        stamp = _observation_utc(report)
        key = (stamp is not None, stamp or "", sequence)
        if best_key is None or key > best_key:
            best_key, best = key, report
    if best_key is None:
        raise ValueError("no observation for configured source")
    return best


def latest_snapshot(path: str, source_id: str) -> dict:
    """Read the latest supplied observed time, not an authenticated source clock."""
    connection = _journal_connection(path, source_id, read_only=True)
    try:
        # Keep both index check and selected report on one consistent read
        # transaction, even when another local writer is migrating the table.
        connection.execute("BEGIN")
        if not _journal_has_observation_index(connection) or connection.execute(
            "SELECT 1 FROM alert_snapshots WHERE source_id = ? AND observation_utc IS NULL LIMIT 1",
            (source_id,),
        ).fetchone() is not None:
            return _latest_without_complete_index(connection, source_id)
        row = connection.execute(f"""SELECT digest, {_journal_body_expression()}, observation_utc
            FROM alert_snapshots WHERE source_id = ?
            ORDER BY observation_utc DESC, sequence DESC LIMIT 1""",
            (MAX_JOURNAL_BYTES, source_id)).fetchone()
        if row is None:
            raise ValueError("no observation for configured source")
        digest, body, stamp = row
        report = _decode_journal_row(digest, body)
        if _observation_utc(report) != stamp:
            raise ValueError("journal observation index mismatch")
        return report
    finally:
        connection.close()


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
