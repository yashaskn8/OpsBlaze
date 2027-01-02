"""Validate bounded projection evidence without exposing private source fields.

The projector's source visibility remains limited to pending local intents.
Only the migration/table owner checks checksums, scope and expiry.
"""

from alembic import op

revision = "0067_projector_evidence_check"
down_revision = "0066_capacity_accounting"
branch_labels = None
depends_on = None

_SIGNATURE = "public.projector_evidence_roster(uuid, varchar, uuid[])"


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION public.projector_evidence_roster(
            p_incident uuid, p_tenant varchar, p_refs uuid[]
        )
        RETURNS uuid[]
        LANGUAGE plpgsql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $function$
        DECLARE
            refs uuid[];
        BEGIN
            IF NOT public.projector_source_visible(p_incident, p_tenant)
                OR NOT EXISTS (
                    SELECT 1 FROM public.incident i
                    WHERE i.id = p_incident AND i.tenant_id COLLATE pg_catalog."C" = p_tenant
                )
                OR NOT EXISTS (
                    SELECT 1 FROM public.experience_consent consent
                    WHERE consent.incident_id = p_incident AND consent.tenant_id COLLATE pg_catalog."C" = p_tenant
                      AND consent.allowed
                )
                OR EXISTS (
                    SELECT 1 FROM public.tenant_experience_consent consent
                    WHERE consent.tenant_id COLLATE pg_catalog."C" = p_tenant AND NOT consent.allowed
                )
                OR (
                    SELECT o.label COLLATE pg_catalog."C" FROM public.outcome_revision o
                    WHERE o.incident_id = p_incident AND o.tenant_id = p_tenant
                      AND o.tenant_id COLLATE pg_catalog."C" = p_tenant
                    ORDER BY o.revision DESC LIMIT 1
                ) IS DISTINCT FROM 'VERIFIED'
            THEN
                RETURN NULL;
            END IF;
            IF p_refs IS NULL THEN
                refs := ARRAY(
                    SELECT e.id FROM public.evidence e
                    WHERE e.tenant_id = p_tenant AND e.incident_id = p_incident
                      AND e.tenant_id COLLATE pg_catalog."C" = p_tenant
                      AND e.validity COLLATE pg_catalog."C" = 'VALID'
                    ORDER BY e.captured_at, e.id LIMIT 25
                );
            ELSE
                refs := p_refs;
            END IF;
            IF coalesce(array_ndims(refs), 1) <> 1 OR cardinality(refs) > 25 THEN
                RETURN NULL;
            END IF;
            IF (SELECT count(DISTINCT ref) FROM unnest(refs) AS ref) <> cardinality(refs) THEN
                RETURN NULL;
            END IF;
            IF (
                SELECT count(*)
                FROM public.evidence e
                JOIN public.incident i
                  ON i.id = e.incident_id AND i.tenant_id COLLATE pg_catalog."C" = e.tenant_id
                WHERE e.id = ANY(refs)
                  AND i.id = p_incident AND i.tenant_id COLLATE pg_catalog."C" = p_tenant
                  AND e.target_id COLLATE pg_catalog."C" = i.target_id
                  AND e.validity COLLATE pg_catalog."C" = 'VALID' AND e.classification COLLATE pg_catalog."C" = 'INTERNAL'
                  AND (e.expires_at IS NULL OR e.expires_at > statement_timestamp())
                  AND encode(sha256(convert_to(e.redacted_excerpt, 'UTF8')), 'hex') COLLATE pg_catalog."C" = e.sha256
            ) <> cardinality(refs) THEN
                RETURN NULL;
            END IF;
            RETURN refs;
        END
        $function$;
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {_SIGNATURE} FROM PUBLIC")
    # Existing installations retain their explicit worker identity; new
    # environments can run projector_grants.sql after creating the role.
    op.execute(f"""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='opsblaze_projector') THEN
                GRANT EXECUTE ON FUNCTION {_SIGNATURE} TO opsblaze_projector;
            END IF;
        END $$;
    """)


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {_SIGNATURE}")
