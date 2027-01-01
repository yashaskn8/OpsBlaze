"""Replace global admission lock bottleneck with escrowed partitioned capacity counters.

Revision ID: 0065_admission_capacity_buckets
Revises: 0064_durable_agentic_defense
"""

import sqlalchemy as sa
from alembic import op

revision = "0065_admission_capacity_buckets"
down_revision = "0064_durable_agentic_defense"
branch_labels = None
depends_on = None

_ACTIVE_STATES_SQL = (
    "'DISPATCH_PENDING', 'INVESTIGATING', 'AWAITING_APPROVAL', "
    "'CANCEL_REQUESTED', 'REVIEW_ACKNOWLEDGED'"
)


def upgrade():
    op.create_index(
        "ix_incident_active_tenant",
        "incident",
        ["tenant_id"],
        postgresql_where=sa.text(f"status_projection IN ({_ACTIVE_STATES_SQL})"),
    )

    op.create_table(
        "admission_capacity_meta",
        sa.Column("id", sa.SmallInteger(), primary_key=True),
        sa.Column("global_limit", sa.Integer(), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_admission_cap_meta_singleton"),
        sa.CheckConstraint("global_limit >= 1", name="ck_admission_cap_meta_positive"),
    )
    op.create_table(
        "admission_capacity_shard",
        sa.Column("shard_id", sa.SmallInteger(), primary_key=True),
        sa.Column("active_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("quota", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.CheckConstraint("shard_id >= 0 AND shard_id < 8", name="ck_admission_cap_shard_range"),
        sa.CheckConstraint("active_count >= 0", name="ck_admission_cap_shard_active_nn"),
        sa.CheckConstraint("quota >= 0", name="ck_admission_cap_shard_quota_nn"),
    )
    op.create_table(
        "admission_tenant_active",
        sa.Column("tenant_id", sa.String(64), primary_key=True),
        sa.Column("active_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.CheckConstraint("active_count >= 0", name="ck_admission_tenant_active_nn"),
    )

    # Seed 8 shards and backfill counts cleanly from any pre-existing incidents.
    op.execute(sa.text("""
        CREATE OR REPLACE FUNCTION public.admission_shard_id(p_id uuid)
        RETURNS smallint LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
            SELECT ((('x' || substr(p_id::text, 1, 4))::bit(16)::int) & 7)::smallint;
        $$;
    """))
    op.execute(sa.text("""
        INSERT INTO admission_capacity_shard (shard_id, active_count, quota)
        SELECT g, 0, 0 FROM generate_series(0, 7) AS g
        ON CONFLICT (shard_id) DO NOTHING;
    """))
    op.execute(sa.text(f"""
        UPDATE admission_capacity_shard s
        SET active_count = c.cnt
        FROM (
            SELECT public.admission_shard_id(id) AS sid, count(*)::int AS cnt
            FROM public.incident
            WHERE status_projection IN ({_ACTIVE_STATES_SQL})
            GROUP BY 1
        ) c
        WHERE s.shard_id = c.sid;
    """))
    op.execute(sa.text(f"""
        INSERT INTO admission_tenant_active (tenant_id, active_count)
        SELECT tenant_id, count(*)::int
        FROM public.incident
        WHERE status_projection IN ({_ACTIVE_STATES_SQL})
        GROUP BY tenant_id
        ON CONFLICT (tenant_id) DO UPDATE SET active_count = EXCLUDED.active_count;
    """))

    # Trigger maintains exact shard and tenant counts across ALL SQL paths.
    # Lock order: tenant_active -> capacity_shard (matches admit fast-path lock order).
    op.execute(sa.text(f"""
        CREATE OR REPLACE FUNCTION public.maintain_admission_capacity()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            old_active boolean := false;
            new_active boolean := false;
            s_old smallint;
            s_new smallint;
        BEGIN
            IF TG_OP IN ('UPDATE', 'DELETE') THEN
                old_active := OLD.status_projection IN ({_ACTIVE_STATES_SQL});
                s_old := public.admission_shard_id(OLD.id);
            END IF;
            IF TG_OP IN ('INSERT', 'UPDATE') THEN
                new_active := NEW.status_projection IN ({_ACTIVE_STATES_SQL});
                s_new := public.admission_shard_id(NEW.id);
            END IF;

            IF TG_OP = 'INSERT' THEN
                IF new_active THEN
                    INSERT INTO public.admission_tenant_active (tenant_id, active_count)
                    VALUES (NEW.tenant_id, 1)
                    ON CONFLICT (tenant_id) DO UPDATE
                        SET active_count = public.admission_tenant_active.active_count + 1;
                    UPDATE public.admission_capacity_shard
                        SET active_count = active_count + 1
                        WHERE shard_id = s_new;
                END IF;
                RETURN NEW;
            ELSIF TG_OP = 'DELETE' THEN
                IF old_active THEN
                    UPDATE public.admission_tenant_active
                        SET active_count = GREATEST(0, active_count - 1)
                        WHERE tenant_id = OLD.tenant_id;
                    UPDATE public.admission_capacity_shard
                        SET active_count = GREATEST(0, active_count - 1)
                        WHERE shard_id = s_old;
                END IF;
                RETURN OLD;
            ELSE
                IF old_active AND new_active AND OLD.tenant_id = NEW.tenant_id AND s_old = s_new THEN
                    RETURN NEW;
                END IF;
                IF old_active AND NOT new_active THEN
                    UPDATE public.admission_tenant_active
                        SET active_count = GREATEST(0, active_count - 1)
                        WHERE tenant_id = OLD.tenant_id;
                    UPDATE public.admission_capacity_shard
                        SET active_count = GREATEST(0, active_count - 1)
                        WHERE shard_id = s_old;
                ELSIF NOT old_active AND new_active THEN
                    INSERT INTO public.admission_tenant_active (tenant_id, active_count)
                    VALUES (NEW.tenant_id, 1)
                    ON CONFLICT (tenant_id) DO UPDATE
                        SET active_count = public.admission_tenant_active.active_count + 1;
                    UPDATE public.admission_capacity_shard
                        SET active_count = active_count + 1
                        WHERE shard_id = s_new;
                ELSIF old_active AND new_active THEN
                    -- Deterministic lock ordering across changed tenant IDs.
                    IF OLD.tenant_id < NEW.tenant_id THEN
                        UPDATE public.admission_tenant_active
                            SET active_count = GREATEST(0, active_count - 1)
                            WHERE tenant_id = OLD.tenant_id;
                        INSERT INTO public.admission_tenant_active (tenant_id, active_count)
                        VALUES (NEW.tenant_id, 1)
                        ON CONFLICT (tenant_id) DO UPDATE
                            SET active_count = public.admission_tenant_active.active_count + 1;
                    ELSIF OLD.tenant_id > NEW.tenant_id THEN
                        INSERT INTO public.admission_tenant_active (tenant_id, active_count)
                        VALUES (NEW.tenant_id, 1)
                        ON CONFLICT (tenant_id) DO UPDATE
                            SET active_count = public.admission_tenant_active.active_count + 1;
                        UPDATE public.admission_tenant_active
                            SET active_count = GREATEST(0, active_count - 1)
                            WHERE tenant_id = OLD.tenant_id;
                    END IF;
                    IF s_old <> s_new THEN
                        IF s_old < s_new THEN
                            UPDATE public.admission_capacity_shard SET active_count = GREATEST(0, active_count - 1) WHERE shard_id = s_old;
                            UPDATE public.admission_capacity_shard SET active_count = active_count + 1 WHERE shard_id = s_new;
                        ELSE
                            UPDATE public.admission_capacity_shard SET active_count = active_count + 1 WHERE shard_id = s_new;
                            UPDATE public.admission_capacity_shard SET active_count = GREATEST(0, active_count - 1) WHERE shard_id = s_old;
                        END IF;
                    END IF;
                END IF;
                RETURN NEW;
            END IF;
        END;
        $$;
    """))
    op.execute(sa.text("REVOKE ALL ON FUNCTION public.maintain_admission_capacity() FROM PUBLIC;"))
    op.execute(sa.text("""
        CREATE TRIGGER trg_incident_admission_capacity
        AFTER INSERT OR UPDATE OF status_projection, tenant_id OR DELETE
        ON public.incident
        FOR EACH ROW EXECUTE FUNCTION public.maintain_admission_capacity();
    """))


def downgrade():
    op.execute(sa.text("DROP TRIGGER IF EXISTS trg_incident_admission_capacity ON public.incident;"))
    op.execute(sa.text("DROP FUNCTION IF EXISTS public.maintain_admission_capacity();"))
    op.execute(sa.text("DROP FUNCTION IF EXISTS public.admission_shard_id(uuid);"))
    op.drop_table("admission_tenant_active")
    op.drop_table("admission_capacity_shard")
    op.drop_table("admission_capacity_meta")
    op.drop_index("ix_incident_active_tenant", table_name="incident")
