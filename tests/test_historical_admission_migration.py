"""The new nullable diagnostic column does not rewrite or fabricate history."""
from importlib import import_module

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

migration = import_module("migrations.versions.0068_historical_admission")


def test_historical_admission_additive_migration_and_preservation():
    engine = create_engine("sqlite:///:memory:")
    try:
        with engine.begin() as connection:
            # Minimal predecessor table projection: qualification of this one DDL delta.
            connection.execute(text(
                "CREATE TABLE hypothesis_step (id INTEGER PRIMARY KEY, decision TEXT NOT NULL)"
            ))
            connection.execute(text(
                "INSERT INTO hypothesis_step(id, decision) VALUES (1, 'ABSTAINED')"
            ))
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
                assert [row for row in connection.execute(text(
                    "SELECT id, decision, historical_evidence_admission FROM hypothesis_step"
                ))] == [(1, "ABSTAINED", None)]
                migration.downgrade()
                assert {item["name"] for item in inspect(connection).get_columns("hypothesis_step")} == {"id", "decision"}
                migration.upgrade()
                # A stored passive receipt must survive attempted rollback.
                connection.execute(text(
                    "UPDATE hypothesis_step SET historical_evidence_admission = :receipt WHERE id = 1"
                ), {"receipt": '{"version":"historical-admission-v1"}'})
                with pytest.raises(RuntimeError, match="historical admission receipts must be retained"):
                    migration.downgrade()
                assert connection.execute(text(
                    "SELECT id, decision, historical_evidence_admission FROM hypothesis_step"
                )).one() == (1, "ABSTAINED", '{"version":"historical-admission-v1"}')
    finally:
        engine.dispose()
