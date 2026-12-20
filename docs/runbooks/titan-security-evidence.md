# TITAN security evidence

This optional profile accepts normalized, pseudonymous records from enrolled
exporters. It does not read raw packets, DNS names, account names, credentials
or log bodies. Exporters must minimize and pseudonymize fields before signing.
Do not give either database login to an exporter. Only the trusted ingestion
process can use the writer login. Classifications cannot approve an effect.

## Provisioning

Run `python -m scripts.qualify_security_ingest` on a disposable Linux runner
with initdb, pg_ctl and postgres on PATH. The qualification uses a private
Unix socket with no TCP listener. It creates and stops its own cluster.

For authorized staging apply `scripts/security_ingest.sql` once in a separate
PostgreSQL database as a dedicated schema owner. Use a separate writer and
reader login per tenant with NOINHERIT, NOSUPERUSER and NOBYPASSRLS. Give
both USAGE on titan_ingest and SELECT on all its tables. Only the writer
gets INSERT on titan_ingest.batch and titan_ingest.event. Never grant role
membership in the owner. Row policies use session_user, so do not pool
tenants through a shared database identity. The operator provisions each
source with a unique raw 32-byte Ed25519 public key, tenant, source ID, kind,
allowlisted asset IDs and login names. Enrollment defaults to disabled.
After independent identity and source checks, enable the row. To rotate keys
use a new source ID. Disabling a source hides its observations immediately
on the next transaction. Retain archived keys under independent custody.

Configure OPSBLAZE_SECURITY_DATABASE_URL with the appropriate asyncpg
principal, explicit host and port. Require OPSBLAZE_TITAN_POSTGRES_TLS set
to verify-full and OPSBLAZE_TITAN_POSTGRES_CA_FILE pointing at the private
CA. Store environment files with restricted permissions outside the checkout.
Define retention, legal holds, storage quotas and database backups before
enrollment. No automatic purge or cross-tenant export is enabled.

## Trusted inputs

Construct a version 1 SecurityEvent from backend.security_ingest. Use UTC
timestamps, stable event IDs and bounded pseudonymous identifiers. Use
network/flow, dns/query, firewall/allow or deny, identity/login or privilege,
endpoint/alert, metric/degradation, log/error or trace/request. A trace's
asset calls peer. A flow reports a peer and at least one bounded measure.
Use the exporter-owned key to sign DOMAIN plus canonical(event). Each input
line consists of the signature in hexadecimal, one space, and those exact
canonical JSON bytes. Never copy signing keys to the reader.

Run `python -m backend.security_ingest TENANT SOURCE` with a batch on stdin.
Limit each batch to 500 records, 1 MiB and a 24-hour age. A nonzero exit
means no acknowledgment. Retain the input externally until success. Retry
transient errors using identical identities. Quarantine conflicting IDs,
invalid signatures and malformed records for source-owner review.

## Read-only analysis

Run `python -m backend.security_analytics TENANT` under the reader identity.
For RCA, also provide --graph with a JSON list of caller/dependency pairs
and --graph-pin from an independently controlled inventory using
backend.security_rca.graph_pin. Ranks require local evidence. Failed traces
alone cannot identify the cause. Simultaneous conflicting outcomes reduce
confidence. A reviewer can supply a separately signed Confirmation to
analyze via the review argument. Its public key pin must be independently
bound to the tenant. The CLI never turns a detection into confirmation.

The service and timer templates in deploy/titan are opt-in. Use short tenant
slugs, separate restricted users and precreated protected per-tenant output
files. Add IPAddressAllow only for approved database and resolver addresses.
Verify effective filtering on the intended host before enabling a timer.
A missed timer run does not reconstruct expired windows. Schedule independent
freshness monitoring and size the four-hour window below 10,000 records.
The reader refuses to analyze truncated results. Statistical evidence uses
47 historical five-minute windows. Missing windows cannot establish health.
Forecast bands summarize observed errors and carry no coverage guarantee.

## Shadow release and rollback

OPSBLAZE_SHADOW_DIRECTORY selects a read-only release directory. Pin
OPSBLAZE_SHADOW_AUTHORITY_PIN and the monotonic OPSBLAZE_SHADOW_REVISION
outside that directory. Use a separate signing authority and model publisher.
The canonical JSON types are Release, Provenance and LinearModel in
backend.evaluation.security_model. Provide authority.pub and publisher.pub as
raw Ed25519 public keys. Sign release.json with the authority using the
opsblaze-shadow-release-v1 domain and a terminating zero byte. Save the raw
signature as release.sig. Sign manifest.json using the existing model_manifest
protocol. Provide provenance.json and model.json bound to the pinned hashes.
Only adjudicated data is eligible. Revocation lists contain source, dataset,
artifact, provenance or key digests. To roll back, issue a new signed release
revision naming the prior qualified artifact and preserve all revocations.
Never decrement the external revision. Loss of verification leaves the
deterministic assessment in place. Shadow scores are uncalibrated and cannot
change that assessment. External custody, key rotation, retention enforcement
and field calibration still require separate qualification.
