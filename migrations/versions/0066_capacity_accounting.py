"""Fence admission accounting. Run with writers drained, including on downgrade."""

from alembic import op

revision = "0066_capacity_accounting"
down_revision = "0065_admission_capacity_buckets"
branch_labels = None
depends_on = None

_OLD = "'DISPATCH_PENDING','INVESTIGATING','AWAITING_APPROVAL','CANCEL_REQUESTED','REVIEW_ACKNOWLEDGED'"
_ACTIVE = _OLD + ",'PLAN_DECIDED','EXECUTING'"


def _rebuild(states, function):
    # Invalidate escrow before rebuilding. The first API writer will set limits.
    op.execute("DELETE FROM public.admission_capacity_meta")
    op.execute("DELETE FROM public.admission_tenant_active")
    op.execute(f"""
        INSERT INTO public.admission_tenant_active (tenant_id, active_count)
        SELECT tenant_id, count(*) FROM public.incident
        WHERE status_projection IN ({states}) GROUP BY tenant_id
    """)
    op.execute(f"""
        UPDATE public.admission_capacity_shard s SET quota = 0, active_count = (
            SELECT count(*) FROM public.incident
            WHERE status_projection IN ({states}) AND public.admission_shard_id(id) = s.shard_id)
    """)
    op.drop_index("ix_incident_active_tenant", table_name="incident")
    op.execute(f"""
        CREATE INDEX ix_incident_active_tenant ON public.incident (tenant_id)
        WHERE status_projection IN ({states})
    """)
    op.execute(f"""
        CREATE TRIGGER trg_incident_admission_capacity
        AFTER INSERT OR UPDATE OF status_projection, tenant_id, id OR DELETE
        ON public.incident FOR EACH ROW EXECUTE FUNCTION public.{function}()
    """)


def _detach():
    op.execute("LOCK TABLE public.incident IN ACCESS EXCLUSIVE MODE")
    op.execute("DROP TRIGGER trg_incident_admission_capacity ON public.incident")


def upgrade():
    _detach()
    op.execute("DELETE FROM public.admission_capacity_meta")
    op.execute("""ALTER TABLE public.admission_capacity_meta ADD COLUMN tenant_limit integer NOT NULL
                  CONSTRAINT ck_admission_cap_tenant_positive CHECK (tenant_limit >= 1)""")
    # Keep the revoked 0065 function intact for downgrades. Never execute as owner.
    op.execute(f"""
        CREATE FUNCTION public.account_incident_capacity() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        DECLARE
            leaving boolean := false;
            entering boolean := false;
            bucket smallint;
            donor smallint;
            tenant_total integer;
        BEGIN
            IF TG_OP = 'UPDATE' AND (OLD.tenant_id, OLD.id) IS DISTINCT FROM (NEW.tenant_id, NEW.id) THEN
                RAISE EXCEPTION 'incident identity is immutable' USING ERRCODE='23514';
            END IF;
            IF TG_OP <> 'INSERT' THEN
                leaving := OLD.status_projection IN ({_ACTIVE});
            END IF;
            IF TG_OP <> 'DELETE' THEN
                entering := NEW.status_projection IN ({_ACTIVE});
            END IF;
            IF leaving = entering THEN RETURN NULL; END IF;
            IF leaving THEN
                UPDATE public.admission_tenant_active SET active_count = active_count - 1
                    WHERE tenant_id = OLD.tenant_id;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'missing tenant counter' USING ERRCODE='23514';
                END IF;
                UPDATE public.admission_capacity_shard SET active_count = active_count - 1
                    WHERE shard_id = public.admission_shard_id(OLD.id);
            ELSE
                INSERT INTO public.admission_tenant_active AS t (tenant_id, active_count)
                    VALUES (NEW.tenant_id, 1)
                    ON CONFLICT (tenant_id) DO UPDATE SET active_count = t.active_count + 1
                    RETURNING active_count INTO tenant_total;
                IF tenant_total > (SELECT tenant_limit FROM public.admission_capacity_meta) THEN
                    RAISE EXCEPTION 'tenant capacity exhausted' USING ERRCODE='23514';
                END IF;
                bucket := public.admission_shard_id(NEW.id);
                -- A reactivation can need a credit from another shard. Acquire
                -- all shards in order before choosing a donor, never upgrade.
                IF TG_OP = 'UPDATE' THEN
                    PERFORM 1 FROM public.admission_capacity_shard ORDER BY shard_id FOR UPDATE;
                    IF EXISTS (SELECT FROM public.admission_capacity_meta)
                        AND EXISTS (SELECT FROM public.admission_capacity_shard
                                    WHERE shard_id = bucket AND active_count >= quota) THEN
                        SELECT shard_id INTO donor FROM public.admission_capacity_shard
                            WHERE active_count < quota ORDER BY shard_id LIMIT 1;
                        IF donor IS NULL THEN
                            RAISE EXCEPTION 'no active capacity for reactivation' USING ERRCODE='23514';
                        END IF;
                        UPDATE public.admission_capacity_shard SET quota = quota - 1 WHERE shard_id = donor;
                        UPDATE public.admission_capacity_shard SET quota = quota + 1 WHERE shard_id = bucket;
                    END IF;
                END IF;
                UPDATE public.admission_capacity_shard SET active_count = active_count + 1
                    WHERE shard_id = bucket AND (active_count < quota OR NOT EXISTS (SELECT FROM public.admission_capacity_meta));
            END IF;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'missing or exhausted capacity shard' USING ERRCODE='23514';
            END IF;
            RETURN NULL;
        END;
        $$;
    """)
    op.execute("REVOKE ALL ON FUNCTION public.account_incident_capacity() FROM PUBLIC")
    _rebuild(_ACTIVE, "account_incident_capacity")


def downgrade():
    _detach()
    op.execute("DROP FUNCTION public.account_incident_capacity()")
    op.drop_column("admission_capacity_meta", "tenant_limit")
    _rebuild(_OLD, "maintain_admission_capacity")
