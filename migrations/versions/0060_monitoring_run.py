"""Bind restricted collector logins and persist external investigation runs."""

import sqlalchemy as sa
from alembic import op

revision = "0060_monitoring_run"
down_revision = "0059_monitoring_source"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("monitoring_source", sa.Column("ingest_role", sa.String(63), nullable=True))
    op.create_unique_constraint("uq_monitoring_source_ingest_role", "monitoring_source", ["ingest_role"])
    op.create_table(
        "monitoring_run",
        sa.Column("run_id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("source_id", sa.String(64), nullable=False),
        sa.Column("config_sha256", sa.String(64), nullable=False),
        sa.Column("snapshot_sha256", sa.String(64), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id", "source_id", "snapshot_sha256"],
                                ["monitoring_observation.tenant_id", "monitoring_observation.source_id",
                                 "monitoring_observation.snapshot_sha256"],
                                name="fk_monitoring_run_observation"),
    )
    op.execute("ALTER TABLE public.monitoring_run ENABLE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY monitoring_source_ingest_read ON public.monitoring_source
        FOR SELECT USING (enabled AND ingest_role = session_user::text)
    """)
    for table in ("monitoring_observation", "monitoring_run"):
        # Static identifiers only. The source policy filters on the authenticated login.
        predicate = (
            "EXISTS (SELECT 1 FROM public.monitoring_source s WHERE s.enabled "
            "AND s.ingest_role = session_user::text "
            f"AND s.source_id = {table}.source_id AND s.tenant_id = {table}.tenant_id "
            f"AND s.config_sha256 = {table}.config_sha256)"
        )
        op.execute(f"CREATE POLICY {table}_ingest_read ON public.{table} FOR SELECT USING ({predicate})")
        op.execute(f"CREATE POLICY {table}_ingest_insert ON public.{table} FOR INSERT WITH CHECK ({predicate})")
    # Lock the approved binding during inserts without granting collectors
    # UPDATE privileges on the registry. Applies to both owner and ingest roles.
    op.execute("""
        CREATE FUNCTION public.monitoring_check_binding() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
        AS $$
        BEGIN
            PERFORM 1 FROM public.monitoring_source s
              WHERE s.enabled AND s.source_id = NEW.source_id
              AND s.tenant_id = NEW.tenant_id AND s.config_sha256 = NEW.config_sha256
              AND (s.ingest_role = session_user::text OR session_user = current_user)
              FOR SHARE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'monitoring source no longer approved' USING ERRCODE = '42501';
            END IF;
            RETURN NEW;
        END;
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.monitoring_check_binding() FROM PUBLIC")
    for table in ("monitoring_observation", "monitoring_run"):
        op.execute(f"CREATE TRIGGER {table}_check_binding BEFORE INSERT ON public.{table} "
                   "FOR EACH ROW EXECUTE FUNCTION public.monitoring_check_binding()")


def downgrade() -> None:
    for table in ("monitoring_observation", "monitoring_run"):
        op.execute(f"DROP TRIGGER {table}_check_binding ON public.{table}")
        op.execute(f"DROP POLICY {table}_ingest_insert ON public.{table}")
        op.execute(f"DROP POLICY {table}_ingest_read ON public.{table}")
    op.execute("DROP FUNCTION public.monitoring_check_binding()")
    op.execute("DROP POLICY monitoring_source_ingest_read ON public.monitoring_source")
    op.drop_table("monitoring_run")
    op.drop_constraint("uq_monitoring_source_ingest_role", "monitoring_source", type_="unique")
    op.drop_column("monitoring_source", "ingest_role")
