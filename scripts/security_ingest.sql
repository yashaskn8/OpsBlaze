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
    PRIMARY KEY(tenant,source,event_id),
    FOREIGN KEY (tenant,source,digest) REFERENCES titan_ingest.batch
);
CREATE INDEX event_window ON titan_ingest.event (tenant,observed,source,event_id);
CREATE INDEX batch_retention ON titan_ingest.batch(received);
ALTER TABLE titan_ingest.source ENABLE ROW LEVEL SECURITY;
CREATE POLICY enrollment ON titan_ingest.source FOR SELECT
    USING (enabled AND session_user IN (writer,reader));
ALTER TABLE titan_ingest.batch ENABLE ROW LEVEL SECURITY;
ALTER TABLE titan_ingest.event ENABLE ROW LEVEL SECURITY;
CREATE POLICY batch_read ON titan_ingest.batch FOR SELECT
    USING (EXISTS (SELECT FROM titan_ingest.source s WHERE (s.tenant,s.source)=(batch.tenant,batch.source)));
CREATE POLICY batch_add ON titan_ingest.batch FOR INSERT
    WITH CHECK (EXISTS (SELECT FROM titan_ingest.source s WHERE (s.tenant,s.source)=(batch.tenant,batch.source) AND s.writer=session_user));
CREATE POLICY event_read ON titan_ingest.event FOR SELECT
    USING (EXISTS (SELECT FROM titan_ingest.source s WHERE (s.tenant,s.source)=(event.tenant,event.source)));
CREATE POLICY event_add ON titan_ingest.event FOR INSERT
    WITH CHECK (EXISTS (SELECT FROM titan_ingest.source s WHERE (s.tenant,s.source)=(event.tenant,event.source) AND s.writer=session_user));
COMMIT;
