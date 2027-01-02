"""Bounded append-only local journal for independently bound request traces.

Only the supplied, already normalized request-trace-v1 evidence envelope is
retained. A journal digest checks consistency, not collector authenticity or
clock authority. A caller must retain and supply its acquisition binding
independently on every read or replay. No production admission or action path.
The parent directory must be exclusively controlled by the local operator.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from backend.investigator.evidence_model import OperationalEvidenceRecord
from backend.investigator.local_timing_codec import (
    MAX_LOCAL_TRACE_BYTES,
    decode_local_trace_record,
    encode_local_trace_record,
    replay_stored_local_timing_observation,
)
from backend.investigator.local_timing_receipt import LocalTraceBinding


MAX_LOCAL_TRACE_BINDING_BYTES = 4096
MAX_LOCAL_TRACE_ADMISSION_BYTES = 1024
MAX_LOCAL_TRACE_RECORDS = 256
MAX_LOCAL_TRACE_BATCH_RECORDS = 32
MAX_LOCAL_TRACE_TOTAL_BYTES = 8 * 1024 * 1024
_APPLICATION_ID = 0x4F42544A  # OBTJ - dedicated local trace journal
_SCHEMA_VERSION = 1


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _key(value: object) -> str:
    if (type(value) is not str or not 1 <= len(value) <= 128
            or not value.isprintable() or value != value.strip()):
        raise ValueError("invalid local trace evidence ID")
    return value


def _binding_bytes(binding: LocalTraceBinding) -> bytes:
    """Copy the caller-supplied receipt, not a pin reconstructed from a row."""
    if not isinstance(binding, LocalTraceBinding):
        raise ValueError("independent local trace binding required")

    def timestamp(value: datetime) -> str:
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timezone-aware acquisition timestamps required")
        return value.astimezone(UTC).isoformat()

    try:
        raw = json.dumps({
            "evidence_id": _key(binding.evidence_id),
            "source_id": binding.source_id,
            "source_version": binding.source_version,
            "target_service": binding.target_service,
            "target_version": binding.target_version,
            "payload_sha256": binding.payload_sha256,
            "observed_at": timestamp(binding.observed_at),
            "ingested_at": timestamp(binding.ingested_at),
            "freshness_window_seconds": binding.freshness_window_seconds,
            "common_clock_id": binding.common_clock_id,
            "redaction_count": binding.redaction_count,
        }, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, OverflowError, UnicodeError) as exc:
        raise ValueError("invalid local trace binding") from exc
    if len(raw) > MAX_LOCAL_TRACE_BINDING_BYTES:
        raise ValueError("local trace binding exceeds byte cap")
    return raw


def _canonical_bytes(value: dict[str, Any]) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _admission_receipt(now: datetime, record_sha: str, binding_sha: str) -> bytes:
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("timezone-aware local admission evaluation time required")
    return _canonical_bytes({
        "admission_evaluated_at": now.astimezone(UTC).isoformat(),
        "admission_state": "FRESH",
        "clock_scope": "SUPPLIED_HISTORICAL_EVALUATION_CLOCK_NOT_VERIFIED",
        "record_sha256": record_sha,
        "binding_sha256": binding_sha,
    })


def _verify_admission_time(record: OperationalEvidenceRecord, details: dict[str, Any]) -> None:
    stamp = datetime.fromisoformat(details["admission_evaluated_at"])
    if (record.observed_at > stamp or record.ingested_at > stamp
            or record.freshness(stamp) != "FRESH"):
        raise ValueError("historical admission time conflicts with the stored observation")


def _checked_bytes(value: object, sha: object, maximum: int) -> bytes:
    if not isinstance(value, bytes) or not 1 <= len(value) <= maximum or _digest(value) != sha:
        raise ValueError("local trace journal integrity mismatch")
    return value


@dataclass(frozen=True)
class _PreparedTrace:
    evidence_id: str
    decoded: OperationalEvidenceRecord
    raw: bytes
    record_sha: str
    manifest: bytes
    binding_sha: str
    admission: bytes
    admission_sha: str


class LocalTraceJournal:
    """Dedicated local SQLite file; append/read only, never evict or overwrite.

    Bounds count complete normalized record, independent binding bytes,
    and the historical admission receipt bytes
    (logical retained bytes, not SQLite page or filesystem size). A cap
    rejection does not remove an existing record. Changing a cap on reopen
    does not make existing evidence unavailable for exact historical read.
    Every write, including an idempotent retry, must satisfy the existing
    codec's fresh-admission contract at the explicitly supplied evaluation time.
    Readback is historical only; replay separately evaluates freshness.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        max_records: int = MAX_LOCAL_TRACE_RECORDS,
        max_total_bytes: int = MAX_LOCAL_TRACE_TOTAL_BYTES,
    ) -> None:
        if type(max_records) is not int or not 1 <= max_records <= MAX_LOCAL_TRACE_RECORDS:
            raise ValueError("invalid local trace journal record cap")
        if type(max_total_bytes) is not int or not 1 <= max_total_bytes <= MAX_LOCAL_TRACE_TOTAL_BYTES:
            raise ValueError("invalid local trace journal byte cap")
        if not os.fspath(path) or os.fspath(path) == ":memory:":
            raise ValueError("a persistent local trace journal path is required")
        self._path = Path(path).absolute()
        self._max_records = max_records
        self._max_total_bytes = max_total_bytes
        try:
            fd = os.open(self._path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        with closing(self._connect()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            app_id = con.execute("PRAGMA application_id").fetchone()[0]
            version = con.execute("PRAGMA user_version").fetchone()[0]
            if app_id == 0 and version == 0:
                if con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                    raise ValueError("refusing to initialize an unrelated SQLite database")
                con.execute(f"""CREATE TABLE local_trace_observations (
                    evidence_id TEXT PRIMARY KEY NOT NULL,
                    record_bytes BLOB NOT NULL CHECK(length(record_bytes) BETWEEN 1 AND {MAX_LOCAL_TRACE_BYTES}),
                    record_sha256 TEXT NOT NULL CHECK(length(record_sha256) = 64),
                    binding_bytes BLOB NOT NULL CHECK(length(binding_bytes) BETWEEN 1 AND {MAX_LOCAL_TRACE_BINDING_BYTES}),
                    binding_sha256 TEXT NOT NULL CHECK(length(binding_sha256) = 64),
                    admission_bytes BLOB NOT NULL CHECK(length(admission_bytes) BETWEEN 1 AND {MAX_LOCAL_TRACE_ADMISSION_BYTES}),
                    admission_sha256 TEXT NOT NULL CHECK(length(admission_sha256) = 64)
                ) WITHOUT ROWID""")
                con.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
                con.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
            else:
                self._check_schema(con)

    def _check_file(self) -> None:
        info = self._path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("local trace journal must be a regular file with one link")
        if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise ValueError("local trace journal must be owned by the local operator and private")

    def _connect(self, *, read_only: bool = False) -> sqlite3.Connection:
        self._check_file()
        if read_only:
            return sqlite3.connect(self._path.as_uri() + "?mode=ro", uri=True, timeout=5, isolation_level=None)
        # mode=rw prevents accidental recreation if the operator has removed
        # the journal between calls. SQLite transactions and FULL synchronous
        # writes preserve ordinary crash/rollback durability assumptions.
        con = sqlite3.connect(self._path.as_uri() + "?mode=rw", uri=True, timeout=5, isolation_level=None)
        try:
            con.execute("PRAGMA synchronous = FULL")
        except BaseException:
            con.close()
            raise
        return con

    @staticmethod
    def _check_schema(con: sqlite3.Connection) -> None:
        if (con.execute("PRAGMA application_id").fetchone()[0] != _APPLICATION_ID
                or con.execute("PRAGMA user_version").fetchone()[0] != _SCHEMA_VERSION):
            raise ValueError("unsupported or unrelated local trace journal")

    @staticmethod
    def _verified_row(
        row: tuple[Any, ...], expected_binding: bytes,
    ) -> tuple[bytes, dict[str, Any]]:
        raw, sha, stored_binding, binding_sha, stored_admission, admission_sha = row
        record = _checked_bytes(raw, sha, MAX_LOCAL_TRACE_BYTES)
        manifest = _checked_bytes(stored_binding, binding_sha, MAX_LOCAL_TRACE_BINDING_BYTES)
        historical = _checked_bytes(stored_admission, admission_sha, MAX_LOCAL_TRACE_ADMISSION_BYTES)
        if manifest != expected_binding:
            raise ValueError("stored trace acquisition binding differs from the independently supplied binding")
        try:
            details = json.loads(historical)
            stamp = datetime.fromisoformat(details["admission_evaluated_at"])
            if _admission_receipt(stamp, sha, binding_sha) != historical:
                raise ValueError("historical admission receipt differs from stored observation")
        except (TypeError, KeyError, ValueError, OverflowError, RecursionError) as exc:
            raise ValueError("invalid local trace historical admission receipt") from exc
        return record, {
            "record_sha256": sha, "binding_sha256": binding_sha,
            "admission_sha256": admission_sha, "record_bytes": len(record),
            "binding_bytes": len(manifest), "admission_bytes": len(historical),
            "historical_admission": details,
        }

    @staticmethod
    def _prepare(
        record: OperationalEvidenceRecord, binding: LocalTraceBinding, now: datetime,
    ) -> _PreparedTrace:
        """Freeze and admit one exact envelope before taking a writer lock."""
        manifest = _binding_bytes(binding)
        evidence_id = _key(binding.evidence_id)
        raw = encode_local_trace_record(record, binding=binding, now=now)
        if not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_LOCAL_TRACE_BYTES:
            raise ValueError("local trace record exceeds normalized envelope cap")
        decoded = decode_local_trace_record(raw, binding=binding)
        if decoded.evidence_id != evidence_id:
            raise ValueError("serialized local trace evidence ID mismatch")
        record_sha, binding_sha = _digest(raw), _digest(manifest)
        admission = _admission_receipt(now, record_sha, binding_sha)
        if not 1 <= len(admission) <= MAX_LOCAL_TRACE_ADMISSION_BYTES:
            raise ValueError("local trace admission receipt exceeds byte cap")
        admission_sha = _digest(admission)
        _verify_admission_time(decoded, json.loads(admission))
        return _PreparedTrace(
            evidence_id, decoded, raw, record_sha, manifest, binding_sha,
            admission, admission_sha,
        )

    def append(
        self,
        record: OperationalEvidenceRecord,
        *,
        binding: LocalTraceBinding,
        now: datetime,
    ) -> dict[str, Any]:
        """Commit one complete local normalized record, or reject a conflict."""
        return self.append_many(((record, binding),), now=now)[0]

    def append_many(
        self,
        entries: list[tuple[OperationalEvidenceRecord, LocalTraceBinding]]
        | tuple[tuple[OperationalEvidenceRecord, LocalTraceBinding], ...],
        *,
        now: datetime,
    ) -> list[dict[str, Any]]:
        """Commit one bounded acquisition batch atomically, in caller order.

        Each entry uses the same independent binding, freshness, and exact
        normalized envelope checks as append. A conflict, capacity rejection,
        or failure rolls back the whole batch; no success is returned before
        commit. Exact retries retain the first historical admission receipt.
        """
        if type(entries) not in (list, tuple) or not 1 <= len(entries) <= MAX_LOCAL_TRACE_BATCH_RECORDS:
            raise ValueError("invalid local trace acquisition batch size")
        prepared: list[_PreparedTrace] = []
        for item in tuple(entries):
            if type(item) not in (tuple, list) or len(item) != 2:
                raise ValueError("expected local trace record and independent binding")
            prepared.append(self._prepare(item[0], item[1], now))
        results: list[dict[str, Any]] = []
        with closing(self._connect()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            self._check_schema(con)
            count = retained = None
            for entry in prepared:
                existing = con.execute(
                    """SELECT record_bytes, record_sha256, binding_bytes, binding_sha256,
                              admission_bytes, admission_sha256
                       FROM local_trace_observations WHERE evidence_id = ?""",
                    (entry.evidence_id,),
                ).fetchone()
                if existing is not None:
                    stored, retained_receipt = self._verified_row(existing, entry.manifest)
                    if stored != entry.raw:
                        raise ValueError("conflicting local trace evidence ID")
                    _verify_admission_time(entry.decoded, retained_receipt["historical_admission"])
                    status = "ALREADY_PRESENT"
                else:
                    if count is None:
                        count, retained = con.execute(
                            """SELECT count(*),
                                      coalesce(sum(length(record_bytes) + length(binding_bytes) + length(admission_bytes)), 0)
                               FROM local_trace_observations"""
                        ).fetchone()
                    required = len(entry.raw) + len(entry.manifest) + len(entry.admission)
                    if count >= self._max_records or retained + required > self._max_total_bytes:
                        raise ValueError("local trace journal capacity exceeded")
                    persisted = (
                        entry.raw, entry.record_sha, entry.manifest, entry.binding_sha,
                        entry.admission, entry.admission_sha,
                    )
                    con.execute(
                        """INSERT INTO local_trace_observations
                           (evidence_id, record_bytes, record_sha256, binding_bytes, binding_sha256,
                            admission_bytes, admission_sha256)
                           VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        (entry.evidence_id, *persisted),
                    )
                    _, retained_receipt = self._verified_row(persisted, entry.manifest)
                    count += 1
                    retained += required
                    status = "INSERTED"
                results.append({
                    "scope": "append_only_local_trace_evidence",
                    "source_authenticity": "NOT_ESTABLISHED_BY_LOCAL_JOURNAL",
                    "status": status,
                    "evidence_id": entry.evidence_id,
                    "payload_sha256": entry.decoded.sha256,
                    **retained_receipt,
                })
        return results

    def _read_entry(
        self, evidence_id: str, *, binding: LocalTraceBinding,
    ) -> tuple[bytes, OperationalEvidenceRecord, dict[str, Any]]:
        evidence_id = _key(evidence_id)
        manifest = _binding_bytes(binding)
        if evidence_id != binding.evidence_id:
            raise ValueError("requested local trace evidence ID differs from acquisition binding")
        with closing(self._connect(read_only=True)) as con:
            self._check_schema(con)
            row = con.execute(
                """SELECT record_bytes, record_sha256, binding_bytes, binding_sha256,
                          admission_bytes, admission_sha256
                   FROM local_trace_observations WHERE evidence_id = ?""", (evidence_id,),
            ).fetchone()
        if row is None:
            raise KeyError(evidence_id)
        raw, receipt = self._verified_row(row, manifest)
        record = decode_local_trace_record(raw, binding=binding)
        _verify_admission_time(record, receipt["historical_admission"])
        return raw, record, receipt

    def read(self, evidence_id: str, *, binding: LocalTraceBinding) -> OperationalEvidenceRecord:
        """Return an exact normalized historical record, not current admission."""
        _, record, _ = self._read_entry(evidence_id, binding=binding)
        return record

    def read_receipt(self, evidence_id: str, *, binding: LocalTraceBinding) -> dict[str, Any]:
        """Verify the stored record and expose its original historical admission."""
        _, record, receipt = self._read_entry(evidence_id, binding=binding)
        return {
            "scope": "append_only_local_trace_evidence",
            "source_authenticity": "NOT_ESTABLISHED_BY_LOCAL_JOURNAL",
            "evidence_id": record.evidence_id,
            "payload_sha256": record.sha256,
            **receipt,
        }

    def replay(self, evidence_id: str, *, binding: LocalTraceBinding, now: datetime) -> dict[str, Any]:
        """Recompute the bounded local timing observation at the supplied as-of time."""
        raw, _, receipt = self._read_entry(evidence_id, binding=binding)
        result = replay_stored_local_timing_observation(raw, binding=binding, now=now)
        return {
            **result,
            "source_authenticity": "NOT_ESTABLISHED_BY_LOCAL_JOURNAL",
            "historical_admission": receipt["historical_admission"],
            "admission_sha256": receipt["admission_sha256"],
        }
