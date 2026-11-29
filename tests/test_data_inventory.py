import csv
from pathlib import Path

import pytest
from sqlalchemy import inspect

from backend.models import Base


def inventory():
    path = Path(__file__).resolve().parents[1] / "docs/engineering/postgres-fields.csv"
    with path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    keys = {(row["table"], row["column"]) for row in rows}
    assert len(keys) == len(rows)
    for row in rows:
        assert row["classification"] in {"operational", "personal", "credential", "evidence", "derived"}
        assert row["lifecycle"] in {
            "database", "event_window", "budget_window", "host_window",
            "evidence_content", "capsule_content", "lesson_content",
        }
    return keys


def test_inventory_matches_declared_schema():
    app_columns = {(t.name, c.name) for t in Base.metadata.tables.values() for c in t.columns}
    assert inventory() == app_columns | {("alembic_version", "version_num")}


@pytest.mark.integration
@pytest.mark.pg_e2e
async def test_postgres_inventory_matches_migrated_public_tables(native_sessions_fixture):
    def public_columns(connection):
        columns = inspect(connection).get_multi_columns(schema="public")
        return {(table, col["name"]) for (_, table), fields in columns.items() for col in fields}

    async with native_sessions_fixture() as session:
        conn = await session.connection()
        assert inventory() == await conn.run_sync(public_columns)
