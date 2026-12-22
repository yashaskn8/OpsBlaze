-- Run as a dedicated, non-login owner. Grant roles as documented in the runbook.
BEGIN;
CREATE SCHEMA titan_ingest;
REVOKE ALL ON SCHEMA titan_ingest FROM PUBLIC;
CREATE TABLE titan_ingest.source (
    tenant text NOT NULL, source text NOT NULL, kind text NOT NULL,
    writer name NOT NULL, reader name NOT NULL,
    assets text[] NOT NULL CHECK (cardinality(assets) BETWEEN 1 AND 10000),
    public_key bytea NOT NULL UNIQUE CHECK (octet_length(public_key)=32),
    enabled boolean NOT NULL DEFAULT false,
    PRIMARY KEY(tenant,source),
    CHECK (writer <> reader)
);
CREATE TABLE titan_ingest.batch (
    tenant text NOT NULL, source text NOT NULL,
    digest bytea NOT NULL CHECK (octet_length(digest)=32),
    key_pin bytea NOT NULL CHECK (octet_length(key_pin)=32),
    received timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(tenant,source,digest),
    FOREIGN KEY (tenant,source) REFERENCES titan_ingest.source
);
CREATE TABLE titan_ingest.event (
    tenant text NOT NULL, source text NOT NULL, event_id text NOT NULL,
    observed timestamptz NOT NULL, digest bytea NOT NULL,
    payload bytea NOT NULL CHECK (octet_length(payload) BETWEEN 1 AND 2048),
    signature bytea NOT NULL CHECK (octet_length(signature)=64),
    received timestamptz NOT NULL DEFAULT clock_timestamp(),
    late_arrival boolean NOT NULL DEFAULT false,
    seq bigserial NOT NULL,
    PRIMARY KEY(tenant,source,event_id),
    FOREIGN KEY (tenant,source,digest) REFERENCES titan_ingest.batch
);
CREATE TABLE titan_ingest.asset (
    tenant text NOT NULL, asset text NOT NULL,
    criticality text NOT NULL DEFAULT 'medium'
        CHECK (criticality IN ('low','medium','high','critical')),
    tier text NOT NULL DEFAULT 'application',
    owner text NOT NULL DEFAULT 'unassigned',
    environment text NOT NULL DEFAULT 'production',
    active boolean NOT NULL DEFAULT true,
    registered_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(tenant,asset)
);
CREATE TABLE titan_ingest.source_health (
    tenant text NOT NULL, source text NOT NULL,
    trust_tier text NOT NULL DEFAULT 'verified'
        CHECK (trust_tier IN ('verified','restricted','probation')),
    last_received timestamptz,
    last_observed timestamptz,
    max_lag_seconds double precision NOT NULL DEFAULT 0 CHECK (max_lag_seconds >= 0),
    accepted_events bigint NOT NULL DEFAULT 0 CHECK (accepted_events >= 0),
    replayed_events bigint NOT NULL DEFAULT 0 CHECK (replayed_events >= 0),
    late_events bigint NOT NULL DEFAULT 0 CHECK (late_events >= 0),
    quarantined_batches bigint NOT NULL DEFAULT 0 CHECK (quarantined_batches >= 0),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(tenant,source),
    FOREIGN KEY (tenant,source) REFERENCES titan_ingest.source
);
CREATE TABLE titan_ingest.checkpoint (
    tenant text NOT NULL, consumer text NOT NULL,
    last_observed timestamptz NOT NULL,
    last_source text NOT NULL DEFAULT '',
    last_event_id text NOT NULL DEFAULT '',
    last_received timestamptz NOT NULL DEFAULT clock_timestamp(),
    last_seq bigint NOT NULL DEFAULT 0 CHECK (last_seq >= 0),
    watermark timestamptz NOT NULL DEFAULT clock_timestamp(),
    events_processed bigint NOT NULL DEFAULT 0 CHECK (events_processed >= 0),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(tenant,consumer)
);
CREATE TABLE titan_ingest.quota (
    tenant text PRIMARY KEY,
    max_events bigint NOT NULL CHECK (max_events > 0),
    max_bytes bigint NOT NULL CHECK (max_bytes > 0),
    max_events_per_minute integer NOT NULL CHECK (max_events_per_minute > 0),
    retention_days integer NOT NULL DEFAULT 90 CHECK (retention_days BETWEEN 1 AND 3650),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE titan_ingest.legal_hold (
    tenant text NOT NULL, hold_id text NOT NULL,
    source text,
    asset text,
    since timestamptz,
    until timestamptz,
    reason text NOT NULL,
    placed_by text NOT NULL,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    released_at timestamptz,
    PRIMARY KEY(tenant,hold_id)
);
CREATE TABLE titan_ingest.archive_receipt (
    tenant text NOT NULL, archive_id text NOT NULL,
    window_start timestamptz NOT NULL,
    window_end timestamptz NOT NULL,
    event_count bigint NOT NULL CHECK (event_count >= 0),
    payload_bytes bigint NOT NULL CHECK (payload_bytes >= 0),
    held_skipped bigint NOT NULL DEFAULT 0 CHECK (held_skipped >= 0),
    archive_sha256 bytea NOT NULL CHECK (octet_length(archive_sha256)=32),
    archived_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(tenant,archive_id)
);
CREATE INDEX event_window ON titan_ingest.event (tenant,observed,source,event_id);
CREATE INDEX event_received ON titan_ingest.event (tenant,received,source,event_id);
CREATE INDEX event_seq ON titan_ingest.event (tenant,seq);
CREATE INDEX event_late ON titan_ingest.event (tenant,late_arrival,received) WHERE late_arrival;
CREATE INDEX batch_retention ON titan_ingest.batch(received);
ALTER TABLE titan_ingest.source ENABLE ROW LEVEL SECURITY;
CREATE POLICY enrollment ON titan_ingest.source FOR SELECT
    USING (enabled AND session_user IN (writer,reader));
ALTER TABLE titan_ingest.batch ENABLE ROW LEVEL SECURITY;
ALTER TABLE titan_ingest.event ENABLE ROW LEVEL SECURITY;
ALTER TABLE titan_ingest.asset ENABLE ROW LEVEL SECURITY;
ALTER TABLE titan_ingest.source_health ENABLE ROW LEVEL SECURITY;
ALTER TABLE titan_ingest.checkpoint ENABLE ROW LEVEL SECURITY;
ALTER TABLE titan_ingest.quota ENABLE ROW LEVEL SECURITY;
ALTER TABLE titan_ingest.legal_hold ENABLE ROW LEVEL SECURITY;
ALTER TABLE titan_ingest.archive_receipt ENABLE ROW LEVEL SECURITY;
CREATE POLICY batch_read ON titan_ingest.batch FOR SELECT
    USING (EXISTS (SELECT FROM titan_ingest.source s WHERE (s.tenant,s.source)=(batch.tenant,batch.source)));
CREATE POLICY batch_add ON titan_ingest.batch FOR INSERT
    WITH CHECK (EXISTS (SELECT FROM titan_ingest.source s WHERE (s.tenant,s.source)=(batch.tenant,batch.source) AND s.writer=session_user));
CREATE POLICY event_read ON titan_ingest.event FOR SELECT
    USING (EXISTS (SELECT FROM titan_ingest.source s WHERE (s.tenant,s.source)=(event.tenant,event.source)));
CREATE POLICY event_add ON titan_ingest.event FOR INSERT
    WITH CHECK (EXISTS (SELECT FROM titan_ingest.source s WHERE (s.tenant,s.source)=(event.tenant,event.source) AND s.writer=session_user));
CREATE POLICY asset_read ON titan_ingest.asset FOR SELECT
    USING (EXISTS (SELECT FROM titan_ingest.source s WHERE s.tenant=asset.tenant));
CREATE POLICY health_read ON titan_ingest.source_health FOR SELECT
    USING (EXISTS (SELECT FROM titan_ingest.source s WHERE (s.tenant,s.source)=(source_health.tenant,source_health.source)));
CREATE POLICY health_write ON titan_ingest.source_health FOR INSERT
    WITH CHECK (EXISTS (SELECT FROM titan_ingest.source s WHERE (s.tenant,s.source)=(source_health.tenant,source_health.source) AND s.writer=session_user));
CREATE POLICY health_update ON titan_ingest.source_health FOR UPDATE
    USING (EXISTS (SELECT FROM titan_ingest.source s WHERE (s.tenant,s.source)=(source_health.tenant,source_health.source) AND s.writer=session_user))
    WITH CHECK (EXISTS (SELECT FROM titan_ingest.source s WHERE (s.tenant,s.source)=(source_health.tenant,source_health.source) AND s.writer=session_user));
CREATE POLICY checkpoint_read ON titan_ingest.checkpoint FOR SELECT
    USING (EXISTS (SELECT FROM titan_ingest.source s WHERE s.tenant=checkpoint.tenant AND s.reader=session_user));
CREATE POLICY checkpoint_insert ON titan_ingest.checkpoint FOR INSERT
    WITH CHECK (EXISTS (SELECT FROM titan_ingest.source s WHERE s.tenant=checkpoint.tenant AND s.reader=session_user));
CREATE POLICY checkpoint_update ON titan_ingest.checkpoint FOR UPDATE
    USING (EXISTS (SELECT FROM titan_ingest.source s WHERE s.tenant=checkpoint.tenant AND s.reader=session_user))
    WITH CHECK (EXISTS (SELECT FROM titan_ingest.source s WHERE s.tenant=checkpoint.tenant AND s.reader=session_user));
CREATE POLICY quota_read ON titan_ingest.quota FOR SELECT
    USING (EXISTS (SELECT FROM titan_ingest.source s WHERE s.tenant=quota.tenant));
CREATE POLICY hold_read ON titan_ingest.legal_hold FOR SELECT
    USING (EXISTS (SELECT FROM titan_ingest.source s WHERE s.tenant=legal_hold.tenant));
CREATE POLICY archive_read ON titan_ingest.archive_receipt FOR SELECT
    USING (EXISTS (SELECT FROM titan_ingest.source s WHERE s.tenant=archive_receipt.tenant));
COMMIT;
