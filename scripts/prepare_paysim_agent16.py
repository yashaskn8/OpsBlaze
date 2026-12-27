"""Frozen publisher PaySim v2 prefix for Agent16 input/missingness transfer.

No fraud label or fraud-flag value is selected, emitted or interpreted.
No MFA/session/reconciliation/currency fact is imputed. This is a synthetic
publisher archive intake study, not fraud classification or field performance.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

SOURCE_ARCHIVE_SHA256 = "f7eef9ffad5cfa64a034143a5c9b30491d189420b273d5ad5723ca40b596613d"
MEMBER = "PS_20174392719_1491204439457_log.csv"
MEMBER_BYTES = 493_534_783
PREFIX_ROWS = 5_000
SOURCE_BASE = ("step", "type", "amount", "nameOrig", "oldbalanceOrg", "newbalanceOrig",
               "nameDest", "oldbalanceDest", "newbalanceDest")


def digest_stream(stream) -> str:
    h = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        h.update(chunk)
    return h.hexdigest()


def anonymized(source_id: str) -> str:
    return hashlib.sha256(("paysim1-v2:" + source_id).encode()).hexdigest()


def prepare(archive: Path, output: Path) -> None:
    if archive.stat().st_size > 250_000_000:
        raise ValueError("publisher archive exceeds qualification byte budget")
    with archive.open("rb") as stream:
        archive_digest = digest_stream(stream)
    if archive_digest != SOURCE_ARCHIVE_SHA256:
        raise ValueError("publisher archive digest changed")
    result: list[dict] = []
    with zipfile.ZipFile(archive) as source:
        files = source.infolist()
        if len(files) != 1 or files[0].filename != MEMBER or files[0].file_size != MEMBER_BYTES:
            raise ValueError("unexpected archive member inventory")
        with source.open(MEMBER) as member:
            member_digest = digest_stream(member)
        with source.open(MEMBER) as member:
            with io.TextIOWrapper(member, encoding="utf8", newline="") as text:
                rdr = csv.reader(text)
                header = tuple(next(rdr))
                if header[:len(SOURCE_BASE)] != SOURCE_BASE or len(header) != 11:
                    raise ValueError("unexpected publisher columns")
                for ordinal, row in enumerate(rdr, start=1):
                    if ordinal > PREFIX_ROWS:
                        break
                    # Only selected source columns; never access either label column.
                    step, kind, amt, origin, _, _, destination, _, _ = row[:9]
                    amount = float(amt)
                    hour = int(step)
                    if not math.isfinite(amount) or not -1e12 <= amount <= 1e12 or not 0 <= hour <= 744:
                        raise ValueError("unexpected publisher observation")
                    observation = {
                        "txn_id": f"paysim-{ordinal:08d}", "tenant": "paysim-public-simulation",
                        "account_hash": anonymized(origin), "counterparty_hash": anonymized(destination),
                        "session_id": None, "principal_hash": None, "amount": amount, "currency": None,
                        "channel": "mobile", "txn_type": {"PAYMENT": "payment", "TRANSFER": "transfer",
                            "CASH_OUT": "withdrawal"}.get(kind),
                        "mfa_verified": None, "documented_exception": None,
                        "expected_ledger_delta": None, "observed_ledger_delta": None, "sequence_no": None,
                        "time_precision_seconds": 3600,
                        # Publisher relative simulation hour, NOT an actual calendar date or point-in-hour.
                        "observed_at": (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(hours=hour)).isoformat().replace("+00:00", "Z"),
                    }
                    # Transport checksum of the projected record, NOT publisher authentication.
                    observation["integrity_sha256"] = hashlib.sha256(json.dumps(
                        observation, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
                    result.append(observation)
    if len(result) != PREFIX_ROWS:
        raise ValueError("publisher prefix incomplete")
    payload = {
        "schema": "opsblaze-paysim-finance-admission-v1", "publisher": "Edgar Lopez-Rojas ealaxi/paysim1 v2",
        "license": "CC BY-SA 4.0", "source_url": "https://www.kaggle.com/datasets/ealaxi/paysim1",
        "archive_sha256": archive_digest, "member": MEMBER, "member_bytes": MEMBER_BYTES,
        "member_sha256": member_digest, "selection": "original ordinal rows 1..5000, no outcome selection",
        "source_time": "relative simulation hour, nominal epoch anchor; precision 3600 seconds",
        "population_scope": "independently published synthetic transaction telemetry; absent attestations unknown",
        "records": result,
    }
    with output.open("x", encoding="utf8") as stream:
        json.dump(payload, stream, sort_keys=True, separators=(",", ":"), allow_nan=False)
        stream.write("\n")
    print(json.dumps({k:v for k,v in payload.items() if k != "records"}, sort_keys=True))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    prepare(args.archive, args.output)


if __name__ == "__main__":
    main()
