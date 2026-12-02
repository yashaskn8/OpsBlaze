"""Private operator journal for synthetic, review-only evolution reports."""
import hashlib
import json
import os
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
from uuid import UUID

MAX_REPORT_BYTES = 1024 * 1024
MAX_RUNS = 100


def _run_id(value: str) -> str:
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError("invalid run identity")
    return value


def _connect(path, *, create=False):
    file = Path(path).absolute()
    parent = file.parent
    directory = parent.lstat()
    if not stat.S_ISDIR(directory.st_mode):
        raise ValueError("journal requires a private directory")
    if os.name == "posix" and (directory.st_uid != os.geteuid() or directory.st_mode & 0o077):
        raise ValueError("journal directory must be owner-only")
    if create:
        try:
            descriptor = os.open(file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        except PermissionError:
            # Windows reports access denied for an existing directory.
            if not file.is_dir():
                raise
        else:
            os.close(descriptor)
    info = file.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("journal must be a regular file with one link")
    if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise ValueError("journal file must be owner-only")
    if not create:
        return sqlite3.connect(file.as_uri() + "?mode=ro", uri=True, timeout=5)
    return sqlite3.connect(file, timeout=5)


def _body(report):
    if (not isinstance(report, dict) or report.get("scope") != "SIMULATOR_LAB_ONLY"
            or report.get("promotion_eligible") is not False
            or report.get("cross_generation_generalization") != "UNVERIFIED"
            or report.get("decision") not in {"KEEP_INCUMBENT", "REVIEW_CANDIDATE"}):
        raise ValueError("unexpected evolution report")
    encoded = json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if len(encoded.encode()) > MAX_REPORT_BYTES:
        raise ValueError("evolution report exceeds size limit")
    return encoded


def record(path, run_id: str, report: dict) -> str:
    """Idempotent publication keyed by the operator or Temporal run UUID."""
    identity = _run_id(run_id)
    body = _body(report)
    digest = hashlib.sha256(body.encode()).hexdigest()
    with closing(_connect(path, create=True)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("""CREATE TABLE IF NOT EXISTS evolution_review (
            sequence INTEGER PRIMARY KEY, run_id TEXT UNIQUE NOT NULL,
            digest TEXT NOT NULL, body TEXT NOT NULL)""")
        connection.execute("""INSERT INTO evolution_review (run_id,digest,body) VALUES (?,?,?)
            ON CONFLICT(run_id) DO NOTHING""", (identity, digest, body))
        existing = connection.execute("SELECT digest,body FROM evolution_review WHERE run_id=?",
                                      (identity,)).fetchone()
        if existing != (digest, body):
            raise ValueError("conflicting evolution run")
        connection.execute("""DELETE FROM evolution_review WHERE sequence NOT IN (
            SELECT sequence FROM evolution_review ORDER BY sequence DESC LIMIT ?)""", (MAX_RUNS,))
    return digest


def load(path, run_id: str) -> dict:
    with closing(_connect(path)) as connection:
        row = connection.execute("""SELECT digest,CASE WHEN length(CAST(body AS BLOB))<=?
            THEN body ELSE NULL END FROM evolution_review WHERE run_id=?""",
                                 (MAX_REPORT_BYTES, _run_id(run_id))).fetchone()
    if row is None or not isinstance(row[1], str) or hashlib.sha256(row[1].encode()).hexdigest() != row[0]:
        raise ValueError("missing or corrupted evolution review")
    report = json.loads(row[1])
    if _body(report) != row[1]:
        raise ValueError("noncanonical evolution review")
    return report


def recent(path, limit: int = 20) -> list[dict]:
    if type(limit) is not int or not 1 <= limit <= MAX_RUNS:
        raise ValueError("invalid history limit")
    with closing(_connect(path)) as connection:
        rows = connection.execute("""SELECT run_id,digest FROM evolution_review
            ORDER BY sequence DESC LIMIT ?""", (limit,)).fetchall()
    return [{"run_id": _run_id(identity), "report_sha256": digest} for identity, digest in rows]
