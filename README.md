# OpsBlaze

OpsBlaze is a **local, simulator-only incident investigation and controlled recovery lab** based on the TITAN-20 engineering blueprint (formerly RehearsalGate).

TITAN-20 v2.0 defines **Community Edition** as the native single-host simulator release and **Enterprise Edition** as the externally qualified release profile. This build exposes Community scope at `GET /release-profile`. The supported runtime value is `OPSBLAZE_RELEASE_PROFILE=community`, which is also the default. An unsupported value stops API startup. `OPSBLAZE_ENVIRONMENT` still selects the existing authentication and readiness behavior for simulator qualification. See the [release architecture and acceptance matrix](docs/engineering/RELEASE_VERIFICATION.md).

**Status:** a Docker-free end-to-end simulator path is implemented and tested with FastAPI, PostgreSQL, Temporal, and React/TypeScript. **It is not production-ready**: real-target adapters, externally verified production identity configuration, independent approvals, held-out evaluations, calibrated AI, and policy promotion remain incomplete.

**Benchmark correction:** The six SMD machines described as unseen in the Omega XIX report were all previously scored. [See the exposure evidence and corrected interpretation](docs/engineering/omega_xix/README.md).

See [implementation status](docs/implementation-status.md) for all 20 TITAN-20 capability areas, test evidence, and missing gates. Coding guidelines are in [AGENTS.md](AGENTS.md).

### Forensic paging and redacted privacy export

For a tenant-authorized incident, `GET /v1/incidents/{id}/lineage` returns
bounded durable nodes, typed causal links, explicit missing references and
`truncated_sources`. If any source is truncated, the React workbench offers
additional read-only records through `GET /v1/incidents/{id}/lineage/records?kind=hypothesis&cursor=<uuid>&limit=50`.
Pages contain only UUID, type/status metadata, independently checked
causal links, and explicit missing or out-of-scope reference markers.
Relationships are capped at 200 references per page with an explicit
truncation warning. The explorer does **not** invent missing OpenTelemetry
spans, claim that a plan digest alone authorizes an effect, or certify
a complete cross-service trace.

Operators can export their tenant's **metadata-only** privacy ledger from
`GET /v1/privacy/export?kind=consents&limit=50` or
`?kind=capsules&cursor=<uuid>&limit=50`. The result includes durable
consent and revoked/expired capsule identifiers and status, but no target
digest, raw probe evidence, token, secret or prompt. Operators can
also use `POST /v1/experiences/{id}/quarantine` with the capsule's
`consent_epoch` in `If-Match` to invalidate suspect memory and all derived
lessons. This is **not** a full personal-data access/export or cross-store/
backup erasure certification.


### Consented experience pages (E1)

`GET /v1/experiences?limit=50&cursor=<uuid>` returns a bounded
`{records, next_cursor, redacted}` response for current tenant-owned
capsules only when consent remains allowed, the epoch matches, the source
outcome remains verified, the capsule has not expired and its target digest
still matches the originating incident. Use `next_cursor` until it becomes
`null`; an empty page can still have a next cursor if invalid stored rows
were rejected. This is a redacted source-reference view, not a raw transcript.
Previous unpaged array clients must switch to `records`.

### Tenant-wide memory consent and automatic projection (E1)

Independent production `security_admin` credentials can read
`GET /v1/privacy/experience-consent` and version-check updates through
`POST /v1/privacy/experience-consent` (JSON `{"allow":false}`,
`If-Match: <current epoch>`; returns `204`). A tenant with no policy
retains the existing explicit **per-incident opt-in** behavior until its
first override. Changing a tenant epoch permanently invalidates older
capsules and lessons, including when consent is later re-enabled. A
background `python -m backend.workers.maintenance` run scrubs the
superseded capsules and lessons in up to 500-row batches. Retrieval is
denied **before** the sweep; a backup erasure certificate is not implied.

A verified E2 outcome commits a `PROJECT_EXPERIENCE` intent
with the outcome revision. The **separate experience projector** consumes
only local memory intents; the Temporal dispatcher processes only workflow
signals. A delayed or retried projection never blocks a later Temporal
signal, and a projector waits until prior workflow signals are delivered.
Capture is outcome-pinned and idempotent across lost acknowledgments.
A local projector cannot send effects or Temporal workflow signals.

### Dedicated PostgreSQL projector account (E1)

After native PostgreSQL migrations, the DBA creates a distinct
`opsblaze_projector` LOGIN role and applies the post-migration grant file
from a trusted database-owner session:

```bash
# Create the LOGIN role with a secret supplied outside this repository.
# Run this SQL grant file using the database owner (not the projector).
psql -d opsblaze -v ON_ERROR_STOP=1 -f scripts/projector_grants.sql
```

Start the independent, Docker-free worker with the **separate** secret
`OPSBLAZE_PROJECTOR_DATABASE_URL` set in its untracked environment:

```bash
python -m backend.workers.experience_projector
```

The process refuses an unset URL, SQLite or application-owner credentials.
It verifies `current_user` at startup, uses that database session for
claiming, projection, dead-letter handling and heartbeats, and never
connects to Temporal. The grant file permits only necessary incident, outcome and evidence
source **columns** (not raw excerpts, original actor IDs, request hashes or
free-form outcome reasons), capsule inserts and restricted memory-intent
updates. Row-level security hides Temporal outbox rows entirely;
column-level write permissions prevent changing approval, effect,
incident-status or consent-decision fields.
CI tests these permissions using a real limited PostgreSQL role.

Production readiness requires the dedicated credentials and a fresh
`experience_projector` heartbeat, in addition to the previous roles.

**Permission boundary:** The projector cannot read Temporal signal payloads.
A restricted boolean function checks preceding workflow delivery. Source metadata is now read-limited to incidents with an outstanding
`PROJECT_EXPERIENCE` intent; delivered or terminal jobs no longer authorize
source-row reads. The shared service role can still read source metadata for
other tenants with pending projection jobs. Per-tenant credentials, cross-host
scheduling, backup privacy and independent security review remain open. Do not treat CI role tests as production
certification.

### Durable queue health (B4)

The workbench's **Queue health** panel calls `GET /v1/operations/queues`
using the authenticated tenant's credentials. It reports durable pending
outbox and active incident counts, exact nearest-rank p95 pending age,
oldest pending/active phase ages, delivery attempt pressure, and aged
unresolved `SENT`, `UNKNOWN`, or `CONFIRMED` receipts. Results contain
only aggregate values, not incident targets or secrets. Aged work is an
operator alert, **not** an automatic mutation permission.

The native `backend.workers.state_age` monitor retries database faults
and reports exact aged totals while limiting per-record log details.
Admission returns `429` for capacity or rate limits and `503` with a
`Retry-After` header when durable persistence is unavailable; it never
reports a phantom `202` acceptance on that path. This lab does not
establish throughput, multi-host scheduling latency, or production SLOs.

### E1 projection dead-letter review

Only local `PROJECT_EXPERIENCE` intents have a bounded failure policy.
A malformed immutable payload is immediately marked `INVALID_PAYLOAD`;
other projector failures retry with the existing durable backoff and become
`RETRY_EXHAUSTED` after five failed claims. The terminal record is **not**
marked delivered, is no longer claimable and cannot block later incident
signals. Temporal start/plan/cancel signals retain their existing retries.

`GET /v1/operations/dead-letters?cursor=0&limit=50` lists only this
tenant's redacted entry ID, source incident ID, attempts, fixed code and
review status. Operators can send
`POST /v1/operations/dead-letters/{id}/acknowledge` with `If-Match`
set to the attempts count. The operation is one-winner, recorded with an
actor pseudonym, and never redrives the entry or changes live effects.
The React workbench shows the review list and an unresolved count on the
Queue health panel. Dead-lettered items are excluded from pending queue age.

**The original dead letter always remains terminal.** A production
`security_admin` (independent of operator/reviewer roles) may request a
single new local-only projection after an operator acknowledges review:

```http
POST /v1/operations/dead-letters/{id}/redrive
If-Match: 5
Content-Type: application/json

{"reason":"STORE_RESTORED"}
```

The alternative fixed reason is `TRANSIENT_FIX_VERIFIED`. The API
returns `202` with the new intent ID and source ID, not proof of capture.
A unique source link enforces **one authorized redrive per original**;
the old row remains untouched. Redrive requires an intact, exhausted
`RETRY_EXHAUSTED` source, a different administrator identity, an
independently verified and current outcome, still-effective incident and
tenant consent **unchanged since the original intent**, a source inside
retention, and no existing capsule. A second-generation redrive and
`INVALID_PAYLOAD` bypasses are forbidden. At dispatch the existing
projector checks consent and outcome *again*, so a later revocation or
dispute prevents memory capture. Redrive does not send an external effect.

The React operator workbench shows the source-to-replacement link.
Only an independently authenticated production security administrator
gets the redrive control; development credentials cannot authorize it.
Dead-letter diagnostics never persist raw exceptions, target IDs,
arbitrary payloads or secrets. No direct outbox editing is supported.

### Redacted diagnostic traces and synthetic capacity evidence

OpsBlaze emits allowlisted OpenTelemetry spans from durable admission,
outbox delivery, workflow status projection, independent recovery
observation, and experience capture. Only `incident_id`, durable outbox
entry ID, and a fixed component label are attached; **never** raw target
IDs, tokens, user identifiers, excerpts, prompts or exception text.
Tracing exports nothing by default. To configure your own collector:

```bash
python -m pip install -e ".[observability]"
# Set OPSBLAZE_OTEL_TRACES_ENDPOINT=https://your-trusted-collector/v1/traces
# Set OPSBLAZE_OTEL_SAMPLE_RATIO=0.1
```

Production endpoints require HTTPS without embedded URL credentials or
query tokens; development permits only loopback HTTP. Independently
deployed collectors, W3C propagation through Temporal, sampling decisions,
retention, and end-to-end span links are **not yet certified**.

CI also runs a Docker-free **in-process only** latency profile against a
fresh synthetic SQLite database using FastAPI's ASGI transport. Its raw
p50/p95/p99 samples are uploaded as the `synthetic-local-capacity` Actions
artifact. To reproduce without external network traffic:

```bash
python -m backend.benchmarks.local_capacity --output ci-artifacts/local-capacity.json
```

These numbers are not PostgreSQL, Temporal, multi-host, or production SLO
measurements. Real workload capacity and failover campaigns remain open.

### External-adapter qualification evidence (G2, offline only)

The `backend.adapters.qualification` CLI now verifies frozen
provider/target contracts, 14 required failure-scenario trace digests and
three independently pinned evidence-review signatures. It reads only
locally supplied files, and a valid package returns
`EVIDENCE_INTEGRITY_VALID_ONLY` — **not** production permission.
No external adapter is installed, selected or enabled. See
[the G2 qualification evidence contract](docs/feature-notes.md#g2-external-adapter-qualification-evidence-offline-not-an-adapter).

### Live IdP metadata preflight (G1, read-only)

For an authorized real OIDC provider, configure
`OPSBLAZE_ENVIRONMENT=production`, `OPSBLAZE_OIDC_ISSUER`,
`OPSBLAZE_OIDC_JWKS_URL` and `OPSBLAZE_OIDC_AUDIENCE` in a protected
environment (not a committed file). Then run
`python -m backend.security.provider_preflight`. This performs
read-only, bounded HTTPS discovery and verifies issuer/JWKS pins,
PKCE S256, authorization-code endpoints and strong RS256 signing-key
metadata. It follows no redirects, sends no API tokens, and will not
write or authorize anything. A passing result does **not** prove the
provider's access-token signature policy, browser callback, real
revocation events, human role separation or production acceptance.

### Three-authority policy evidence verification (G5, non-authorizing)

An offline verifier checks separate evaluator, security-reviewer and
release-owner signatures against the same frozen policy/content, E5 result,
tool manifest and git commit digests. It now also **requires the sealed
oracle, manifest, trials, signed preregistration and recovery-cost
observations** to recompute the exact reviewed E5 report before accepting
those signatures. It is review-only: valid signatures
**cannot enable live rollout, override blocked production gates or authorize
an infrastructure effect**. See [G5 evidence protocol](docs/feature-notes.md#g5-three-authority-frozen-evidence-review-offline-only).

### Frozen evaluator preregistration (G4, integrity only)

The offline E5 verifier accepts optional externally pinned Ed25519 signed
preregistration evidence, binding the fixed test count and exact oracle
manifest before trial evaluation. See the
[preregistration contract](docs/feature-notes.md#g4-frozen-offline-evaluation-preregistration-not-policy-approval).
The verifier detects tampering; an optional separate recovery measurement
file calculates verified recovery per full cost including failed, unknown
and disputed cases. **It cannot prove signer independence, trusted signing
time, real measurement or authorize promotion.**

### Native Linux service topology (G3, deployment preparation only)

The paired native restore rehearsal restores PostgreSQL and a cold copy of
the local Temporal store into separate destinations. It checks the original
workflow history and verifies that replay of the pending outbox intent
acknowledges the same run.

The repository now includes Docker-free systemd services for the API,
Temporal outbox dispatcher, Temporal incident worker, separate experience
projector and aged-work monitor, plus the existing retention timer.
The projector runs under a distinct Unix identity and is the **only**
service that needs its restricted PostgreSQL password; API production
readiness accepts a passwordless role/host reference, requires a fresh
projector heartbeat, and now refuses production readiness unless two
distinct configured worker-host IDs have recently reported **both** dispatch
and Temporal-worker presence. Such IDs are self-reported, not an attestation
of independent machines. The API binds to loopback and does not trust
forwarded proxy headers by default.

Run `python scripts/check_native_services.py` to validate tracked
unit permissions, startup commands and credential separation. Read the
[full native deployment guide](deploy/systemd/README.md) before any host
installation. CI validates unit source but does **not** deploy to
production, certify multi-host failover or activate external effects.

## Setup (no Docker)

Install Python 3.11+, native PostgreSQL and a native Temporal development server. Create a PostgreSQL database and credentials, then configure them in a local untracked `.env` copied from `.env.example`.

Generate Community operator and reviewer tokens in an existing private
directory outside the checkout and shared or synced folders. The issuer
creates a new file with two independent 256-bit tokens, keeps the original
file if the destination already exists, and prints no credentials. It
restricts access to the current user with a Windows ACL or Unix mode 0600.

```powershell
$env:OPSBLAZE_CREDENTIALS_FILE = Join-Path $env:LOCALAPPDATA 'OpsBlaze.credentials.env'
python scripts/issue_local_credentials.py $env:OPSBLAZE_CREDENTIALS_FILE
```

On Linux, use `export OPSBLAZE_CREDENTIALS_FILE="$HOME/.opsblaze.credentials.env"`
and run the same issuer with that path. Set the path in each process environment.
Remove any old operator, reviewer and review-epoch environment overrides so
the generated file is authoritative. Use a password manager or another
private local mechanism to enter the tokens in the workbench.

For rotation, issue a new file with `--review-epoch` set to the next integer.
Quiesce the simulator processes, update their credential file paths, restart
them and clear existing browser credentials. Verify the old operator credential
is refused, the new one works, and the distinct reviewer credential is still
required. Keep the review epoch advancing so grants from the earlier epoch
cannot authorize new simulator dispatch.

```bash
python -m venv .venv
# Activate .venv for your shell
python -m pip install -e ".[dev]"
alembic upgrade head
```

Start the Temporal development server in a separate terminal. Keep its SQLite file outside the checkout or in an untracked local directory. Then prepare an **isolated simulator fixture** and run the conformance suite:

```bash
temporal server start-dev --ip 127.0.0.1 --db-filename /path/to/local/temporal.db
# In another terminal, after the server is ready:
python -m backend.workers.seed_simulator --tenant demo --target checkout
python -m backend.adapters.conformance
```

Run each long-lived process in a separate terminal:

```bash
python -m backend.workers.dispatcher
python -m backend.workers.incident_worker
python -m backend.workers.state_age
```

For Community Edition, build the UI and start it on the same loopback address as the API:

```bash
npm --prefix frontend ci
npm --prefix frontend run build
python -m backend.community
```

Open `http://127.0.0.1:8000` and supply the local operator token. Use the separate reviewer token when reviewing a plan. `/healthz` checks the API process and `/v1/health/ready` checks the datastore in local development mode. Use `GET /release-profile` to check the build scope and excluded capabilities. Community startup refuses `OPSBLAZE_EFFECT_ADAPTER` values other than `simulator` and refuses `OPSBLAZE_LIVE_POLICY_PROMOTION=true`. The API specification is at `/docs`. For hot reload during development, run `uvicorn backend.api:app --host 127.0.0.1 --reload` and `npm --prefix frontend run dev -- --host 127.0.0.1`, then open port 5173.

### Runtime installation profiles

The Windows core install uses Python 3.12 and the base project requirements. Install the local wheel with its dependencies, or run `python -m pip install .` in a source checkout. The release lock adds the observability profile. Neither profile installs a coding assistant, MCP client or provider SDK. Native PostgreSQL and Temporal remain necessary for durable workflows. Set `OPSBLAZE_INFERENCE_MODE=local_only` and `OPSBLAZE_AI_ADVISORY_ENABLED=false` for local inference.

The optional advisory SDK now requires explicit installation. Existing advisory users upgrading from the earlier release lock can use `python -m pip install ".[ai]"` from source or append `[ai]` to the local wheel path when installing. Keep these optional dependencies in a separate environment from the core release qualification. The research and evaluation tools use `.[ml]`. Each profile still requires its existing configuration and authorization.

For a packaged candidate, verify the archive SHA-256 and GitHub provenance before extracting it. From the extracted directory, use a Python 3.12 virtual environment and install the locked runtime with `python -m pip install --require-hashes --only-binary=:all: -r requirements-runtime.lock`. Install the exact wheel in `python/` with `python -m pip install --no-deps <wheel>` and run `python -m pip check`. Configure PostgreSQL and Temporal as above, then run `python -m backend.community`. The archive already contains `frontend/dist`. Keep the release's `SOURCE_COMMIT`, `RELEASE_PROFILE.json`, and `REQUIREMENT_ACCEPTANCE.json` with its verification record.

Before upgrading a single-host installation, record the current source commit, drain or record in-flight work, and preserve a disposable-verified PostgreSQL backup and a copy of the stopped Temporal development store. Test the new migrations and replay in isolation first. For rollback, stop the new services and restore the paired data snapshots into isolated destinations before starting the previous verified build. Preserve receipts, revocations, and pending workflow intents. See the [operations runbook](docs/runbooks/operational-gates.md) for safe recovery and the [native paired recovery procedure](deploy/systemd/README.md#temporal-persistence-and-recovery). Multi-host recovery requires independent evidence.

## Run a local incident

1. Admit `checkout` from the UI or call `POST /v1/incidents` with headers `X-Tenant-Id: demo`, `X-OpsBlaze-Token`, and a stable `Idempotency-Key`, sending `{"target_id":"checkout"}`.
2. The database commits an incident and a workflow-start outbox event together. A separate dispatcher starts the stable Temporal workflow. The worker probes simulator health/version and records evidence and a bounded decision assessment.
3. Refresh the UI. At `AWAITING_APPROVAL`, examine the proposed exact simulator plan. Approval/rejection uses the plan's current numeric `If-Match` version. Acknowledgment and cancellation are separate flows.
4. If approved and all fences, evidence checks, and current adapter conformance pass, the worker applies **only** `SIMULATOR_MARK_HEALTHY`. It reconciles its effect receipt and requires an independent simulator postcondition observation before setting `VERIFIED`.
5. The UI can show evidence, effect receipts, trace lineage, recent incidents, sequenced SSE event notifications with a polling fallback, and isolated paired-replay results. These notifications never authorize actions; decisions rely on authoritative snapshots and server-side version checks.

The local token is **not** reviewer authentication or a real multi-tenant security system. The API requires signed, issuer- and audience-validated identity-provider bearer tokens when `OPSBLAZE_ENVIRONMENT=production`. **Do not expose this application publicly or connect it to real infrastructure.**

### Verify spoken approval announcements on Windows

Spoken-output acceptance remains a manual check for the redesigned console. The software verification uses the simulator and automated Playwright checks.

Use the isolated simulator setup above with separate disposable local operator and reviewer tokens. Use a fresh simulator target for each review. For the expiry case, start the lab API with `OPSBLAZE_APPROVAL_TTL_SECONDS=30` and stop the lab dispatcher after the incident reaches `AWAITING_APPROVAL`. This holds the decision signal while the approval expires. Leave the API, frontend, and Temporal worker running.

1. Open the loopback workbench in Edge. Start Windows Narrator with **Windows+Ctrl+Enter** and use the keyboard for the entire review. Tab once, listen for “Skip to incident snapshot,” and press Enter. Check that Narrator reads the incident region.
2. Admit a simulator incident, wait for `AWAITING_APPROVAL`, and activate **Refresh status**. Tab through **Review reason**, **Approve simulator plan**, and **Reject**. Check that each control is named and that the sequence matches the visual order.
3. On one incident, press Enter on **Reject**. On another, press Enter on **Approve simulator plan**. Listen for the new review status. Check that focus is on the result and Tab cannot reach the old review buttons.
4. In the held-dispatch expiry case, Tab to **Revoke unconsumed approval** before the deadline. Listen for “Review status: EXPIRED,” check that focus returns to the result, and confirm the revoke controls are gone. Restart the disposable dispatcher after expiry.
5. To check a conflict, open the same pending review in two loopback tabs and refresh both. Reject in the second tab, then submit the still-visible proposal in the first tab with the old version. Listen for the conflict message and the refreshed rejected status. If the first tab has already refreshed, the stale submission did not occur. Repeat with a fresh incident.

Repeat the review at a narrow viewport and record the commit, Windows and Narrator versions, browser and viewport, words spoken, and focus after each result. An accessibility-tree snapshot verifies the browser's roles and names. Spoken acceptance requires listening to Narrator.

## Verification

Fast unit tests, native Temporal smoke and JSON-history replay tests, a native PostgreSQL/Temporal end-to-end test and a TypeScript production build run in GitHub Actions on `main` without Docker.

```bash
python -m pytest -q
cd frontend && npm run build
```

The broader integration suite needs native PostgreSQL/Temporal and the matching environment configuration. Inspect [.github/workflows/ci.yml](.github/workflows/ci.yml) for the exact CI commands. Passing simulator tests do not prove high availability or safe production recovery.

## Optional AI read-only advisory

By default investigation is deterministic. For an **optional development-only** advisory after an unhealthy simulator observation:

```bash
python -m pip install -e ".[dev,ai]"
# Set OPSBLAZE_AI_ADVISORY_ENABLED=true locally
# Supply OPENAI_API_KEY through a local untracked environment
```

The model may suggest only the allowlisted `simulator.version` probe or abstention. The server owns all probe permissions, evidence checks, plan approvals and actions. A failed or uncertain provider call falls back safely without blind retries. CI does not make paid provider calls.

New advisory workflows pin `AGENT_NO_MEMORY`, the model ID and the 512-token reservation before contacting the provider. The development switch can still stop a new call, and `RUNBOOK` stays deterministic if the switch is enabled later. Workers older than migration 0049 cannot replay histories that already selected `AGENT_NO_MEMORY`. Before rolling back those workers in a development lab, disable new advisory selection and finish the affected workflows on 0049-compatible workers.

New routes also pin `advisory-tools-v2` in the route context. Its single Responses API request offers two argument-free functions, `request_version` and `abstain`. The server checks the first probe's incident, tenant, target version, digest and freshness before reserving tokens. The provider receives a fixed health observation. The probe gateway still checks capability and budget when performing the version read. A completed advisory records its protocol in the investigation manifest. Routes created before the protocol pin continue to use their original structured-response contract. Drain new advisory workflows before rolling back to a worker that predates the pin.

With the development and AI extras installed, run `python -m pytest -q tests/advisory_sdk_contract.py` for the offline SDK wire contract and `python -m pytest -q tests/test_advisory_routes.py tests/test_model_advisory.py` for the activity and budget checks. The wire test uses an in-process HTTP transport. Model quality and latency require a separately approved provider evaluation.

## Design invariants

- PostgreSQL owns admission, approval state, effect receipts, and outbox events; Temporal owns workflow history. No external calls occur inside an incident/outbox transaction.
- Idempotency keys and every API read are tenant-scoped. Plan/cancel/review mutations use optimistic version checks.
- Only the disposable simulator adapter is present. Leases, monotonic fences, target-version CAS, effect identities, and no-blind-retry reconciliation remain mandatory.
- Safety evidence is required at **approval and execution**, not just at proposal creation. `NEEDS_REVIEW` is preferable to invented recovery.
- Experience capture requires consent; lessons recheck current lineage and remain inactive. E5 smoke evaluations **never** promote policy. Live rollout is deliberately closed.
- All development occurs directly on `main`, without branches, pull requests, or Docker.

## Implementation details

See [feature notes](docs/feature-notes.md) for the additional
SSE, policy, recovery, admission, retention, AI budget, and review
safeguards. The [TITAN-20 status matrix](docs/implementation-status.md)
identifies the remaining acceptance blockers. Use the latest passing
[GitHub Actions run](https://github.com/yashaskn8/OpsBlaze/actions)
to verify the exact code revision before deployment.

## Production identity boundary (configuration required)

In production mode, configure `OPSBLAZE_OIDC_ISSUER`,
`OPSBLAZE_OIDC_AUDIENCE`, and `OPSBLAZE_OIDC_JWKS_URL` using
your trusted provider's HTTPS endpoint (JWKS must share the issuer's
hostname). The API verifies the signed RS256 access token's issuer,
audience, expiry, issued-at, signature and key ID. Token claims include
`tenant_id`, `sub`, and a `roles` list containing only `viewer`,
`operator`, and/or `reviewer`. Admission and ordinary writes require
`operator`; reviewer-only decisions require `reviewer`. The server
derives tenant identity from the token, checks any supplied
`X-Tenant-Id` against it, and stores a non-reversible subject
pseudonym on incident admission. An incident's creator cannot approve
their own plan, even with both roles.

The development shared-secret headers **never** authenticate in
production. Missing configuration, invalid signatures and unavailable
signing keys fail closed. The React UI currently supports only local
development credentials; deployment must supply an OAuth2/OIDC login
client and HTTPS reverse proxy before humans can use this boundary.
This auth milestone does not authorize real infrastructure effects:
the simulator gateway and independent E5/E6 release blocks remain.

## Durable plan approvals (P2)

A plan review now records a separate tenant-scoped approval grant with
the exact plan digest, reviewer pseudonym, action scope, reason and expiry
(default 15 minutes, configurable up to one hour). The signed JWT verifies
a reviewer role at decision time. `GET /v1/plans/{id}` exposes a redacted
approval summary. `POST /v1/approvals/{id}/revoke` requires a reviewer
and `If-Match` version; it also invalidates the approved plan.

The simulator effect gateway rechecks the grant, evidence and policy epoch
inside its transaction before moving the receipt to `SENT`. That same
transaction consumes the grant, preventing a subsequent revocation
from falsely cancelling an already-started effect. Existing receipts
remain independently reconcilable. Legacy approved plans without grants
cannot initiate new effects. The real-adapter boundary remains disabled.

The local React review card now shows the separate grant state,
reviewer pseudonym, exact action scope, reason and expiry. It collects
an explicit decision reason and provides a version-bound revocation
button while the grant remains unconsumed. It never treats a button
click or SSE event as authorization; server-side checks control execution.

## Durable worker readiness

The dispatcher and incident-worker processes now maintain one durable
heartbeat row per required role, updated every ten seconds in native
PostgreSQL. When `OPSBLAZE_ENVIRONMENT=production`,
`GET /v1/health/ready` returns 503 unless the database is reachable
and both roles have fresh heartbeats (default stale threshold: 30s).
Configure `OPSBLAZE_WORKER_HEARTBEAT_SECONDS` and
`OPSBLAZE_WORKER_STALE_SECONDS` to match observed load.

Heartbeats demonstrate process/database connectivity only; they do not
prove Temporal task-processing progress, third-party availability,
redundancy or disaster recovery. These remain separate operational gates.

## SSE notification retention and cursor gaps

Run `python -m backend.workers.event_retention --days 7` from an
authorized maintenance environment. The one-shot worker purges at most
500 expired UI notifications per transaction and atomically advances
per-incident `last_purged_id` watermarks. A stale REST/SSE cursor receives
410 with the minimum safe continuation ID; an active stream emits a
lightweight `gap` event if expiry happens while connected. The React
client discards its stale timeline, refetches the authoritative incident
snapshot and resumes from the watermark. Incident, approval, effect and
outcome audit rows are never deleted by this job.

The native Temporal integration suite also exercises worker restart:
it stops the first worker at `AWAITING_APPROVAL`, signals the running
workflow while no worker is connected, then resumes with a new worker.
It asserts that previously completed probes do not repeat and the
simulator execution activity runs exactly once in this scenario.
It does not replace multi-host, load, corruption or disaster-recovery tests.

For B1 anti-entropy diagnosis, run
`python -m backend.workers.reconciler --stale-seconds 300` with the
native Temporal service and PostgreSQL available. It checks a bounded
set of aged active projections whose workflow-start intent was
acknowledged, then reports the actual Temporal status or
`UNKNOWN` without changing incident state. A human approval wait
is excluded from the stuck-worker classification. This is a
read-only diagnostic, not automatic recovery or failover.

## Browser sign-in (OAuth2/OIDC authorization code with PKCE)

The React UI has two explicitly separated authentication modes. Without
Vite OIDC configuration it remains the existing local-development token
workbench. For a configured public SPA client, set these **public** build
variables (never an OAuth client secret):

```env
VITE_OIDC_AUTHORITY=https://idp.example.com/realms/ops
VITE_OIDC_CLIENT_ID=opsblaze-spa
VITE_OIDC_SCOPE=openid profile opsblaze-api
```

Register `https://your-opsblaze-origin/auth/callback` (or
`http://127.0.0.1:5173/auth/callback` for a local SPA test) as the
redirect URI at the IdP. The authority itself must be HTTPS. Enable
authorization-code + PKCE, configure the SPA's token endpoint CORS policy,
and issue RS256 **JWT access tokens** with the pinned API audience,
`tenant_id`, `sub`, and `roles` claims required by the backend.
The frontend sends bearer tokens only in authorization headers and
fetches `GET /v1/auth/me` to learn server-verified tenant and roles.
No raw identity-provider password or token is placed in URLs or
localStorage; redirect state temporarily uses sessionStorage and access
tokens stay in memory. Refreshing a signed-in page requires sign-in
again. No silent renewal or long-lived refresh token is enabled.
The "Clear browser session" control clears only this app's memory;
it is not IdP-wide logout. Production must use HTTPS, a same-origin API,
appropriate CSP and a trusted configured IdP. Browser E2E and actual
IdP integration remain unverified release gates.


## Aggregate counter retention

`python -m backend.workers.budget_retention` prunes fixed-minute
admission-rate and optional model-token budget counters older than
`OPSBLAZE_BUDGET_COUNTER_RETENTION_DAYS` (default seven days).
Each transaction removes at most 500 rows per table and is safe to
repeat. Active windows remain intact. The command deliberately
does not remove any incident, approval, effect, outcome or experience
audit records. Provider billing and historical cost reporting require
a separate immutable metering system.

Production `GET /v1/health/ready` additionally performs a bounded
live Temporal gRPC health check after releasing its PostgreSQL
transaction. An unreachable workflow server returns 503 even if
stale workers still have recent heartbeat records. Temporal liveness
does not prove that individual workflows are executing correctly;
use the read-only anti-entropy scan and end-to-end recovery tests.


## Temporal transport security

All Temporal API, worker and diagnostic processes use a common connection
helper. `OPSBLAZE_TEMPORAL_TLS_ENABLED=true` is mandatory for production;
otherwise startup and readiness fail closed. Optional
`OPSBLAZE_TEMPORAL_API_KEY` must come from an untracked secret manager.
Development's native local Temporal server remains compatible with
plaintext. Cloud and private-CA/mTLS configurations still require actual
external integration testing.

## Native scheduled maintenance

A Docker-free systemd timer example is in
[deploy/systemd](deploy/systemd/README.md). It calls
`python -m backend.workers.maintenance` hourly to scrub expired
experience capsules, purge old SSE notifications with cursor watermarks,
and prune obsolete rate/token counters. Each category commits
independently, and work per invocation is explicitly bounded.


Production readiness additionally requires complete, trusted OIDC
issuer/audience/JWKS configuration. Missing identity-provider settings
cause `/v1/health/ready` to return 503 even when PostgreSQL and
Temporal are reachable, avoiding a false-ready deployment.

The frontend now commits the runner-resolved npm v3 lockfile. CI uses
`npm ci --no-audit --no-fund` to verify that
`frontend/package-lock.json` matches `frontend/package.json`.
Local installs can use `npm ci` for the same dependency tree.

The operator workbench keeps OIDC access tokens in memory and verifies
the signed principal using `GET /v1/auth/me` before enabling a session.
Viewers may refresh incident evidence without acquiring the `operator`
or `reviewer` role; all mutating controls remain role-gated at the API.

The native PostgreSQL integration suite also races plan revocation
against the `PREPARED → SENT` effect checkpoint. Exactly one operation
may win: either the grant is consumed with the receipt in `SENT`,
or revocation persists and the receipt stays `PREPARED`. The test
isolates approval locking; separate tests check evidence validity.

Production-mode simulator gateway calls now fail closed if they attempt
to enter the `SENT` checkpoint without an explicitly identified approved
plan. This protects both the high-level execute helper and the lower-level
receipt state transition; the direct permit-only path remains available
solely in the isolated development simulator test harness.

## Production identity revocation boundary

A JWT can remain cryptographically valid after a human loses reviewer
authority. Production mode now checks a tenant-scoped database deny-list
on each authenticated request. A bearer token bearing only the
`security_admin` role may call
`POST /v1/security/identities/{actor_id}/revoke` with an audit reason.
No local development token can do this. The actor ID is a hashed,
non-reversible IdP subject identifier from `GET /v1/auth/me`, not a
name or email. Revocation is persistent and currently cannot be
undone from the API.

The security transaction invalidates that actor's pending approvals;
the B3 effect gateway additionally checks this deny-list before
`PREPARED → SENT`. PostgreSQL advisory serialization prevents a
reviewer grant from being created concurrently with its identity's
revocation. Effects already consumed or committed remain visible for
independent receipt reconciliation; revocation never fabricates a
rollback. The identity provider still needs a trusted administrative
workflow to publish role-removal events promptly; no external IdP
integration or operational security certification is implied.

## Operator-triggered B3 status reconciliation

A tenant-scoped operator may call `POST /v1/effects/{effect_id}/reconcile`
to query the original simulator effect identity and independently observe
its postcondition. This **never calls apply** and cannot create a new
effect. Cross-tenant IDs return 404; unsent PREPARED receipts and
unsupported adapters return 409 for manual review. VERIFIED receipts
are idempotently returned. This safe lab operation is not certification
for a real external adapter's status-lookup contract.

## Per-process worker backpressure

The Temporal incident worker has explicit validated slot limits:
`OPSBLAZE_WORKER_WORKFLOW_SLOTS=8` (2–64) and
`OPSBLAZE_WORKER_ACTIVITY_SLOTS=8` (1–64). These bounds prevent a
single worker process from accepting an unbounded number of concurrent
activities. Admission limits and durable token budgets remain separate.
Measure schedule-to-start latency and database contention before raising
these values; multi-host capacity and fair-share quotas remain unverified.

The native Temporal tests also verify that an approval signal received while
workers are stopped is immutable: a later contradictory signal cannot replace
its plan ID or convert a reviewer rejection into an approval. The API and
gateway still enforce independent plan versions and receipt permissions.


## Signed identity-provider revocation events (integration contract)

For production, configure an **independent** `OPSBLAZE_IDP_EVENT_AUDIENCE`
in addition to the existing pinned issuer/audience/JWKS settings.
`POST /v1/security/idp-events` accepts a short-lived, RS256-signed
IdP JWT through `Authorization: Bearer`. Its `aud` must be that
dedicated event audience (never the API audience); required claims are
`iss`, `sub`, `tenant_id`, `iat`, `exp`, `jti`, and
`event_type="IDENTITY_ACCESS_REVOKED"`. The issuer and signing key
are verified against the pinned production JWKS, and the validity
window is capped at five minutes. JSON bodies and browser/local tokens
cannot authenticate this endpoint.

One event atomically records a hashed replay ID, revokes the tenant's
pseudonymous identity and invalidates pending approval grants. Duplicate
deliveries are idempotent; conflicting reuses fail closed. No raw subject,
email, JWT or signing key is retained. This is intentionally a **full
access revocation**, not role-granular removal; unrevocation is not
available from the API. The IdP must be configured to emit this exact
event profile, and a real event delivery/key rotation/role-removal
campaign is required before calling the integration production-tested.
The endpoint is disabled without separate audience configuration.

## Protected offline evaluation (E5)

`python -m backend.evaluation.heldout --manifest manifest.json
--oracle protected-oracle.json --trials paired-trials.json` runs an
offline report on independently supplied label data. The manifest must
commit to the full canonical JSON SHA-256 of the oracle, a minimum of
32 complete pairs and the disjoint training-family list. The trials
file contains one candidate and one incumbent decision/cost/latency
observation for every case. The runner rejects duplicate/missing pairs,
training-family overlap, oracle changes, unbounded costs, invalid
negative controls and unregistered or unblinded trial fields. It rejects
holdout families with fewer than 10 cases, and an aggregate improvement
cannot override a correctness, probe-cost or p95-latency regression
in any incident family. It returns aggregate and per-family safety,
correctness, p95 latency, cost and conservative paired-correctness intervals without echoing
individual hidden labels. Input reads are byte-bounded and UTF-8-only.
The `blinded_cases` helper exposes only case IDs and family
names to a separately sandboxed candidate runner.

An `OFFLINE_PASS` is **not** a certified recovery benefit, a real
held-out experiment or release approval. Independent oracle custody,
actual incident outcomes, preregistration/signing, evaluator authority
and model-vs-runbook trials are still missing. The tool always reports
`promotion_eligible=false`; E6 exposure remains disabled.

## Worker failover rehearsal

The native PostgreSQL/Temporal integration suite tests concurrent
outbox dispatch against a single tenant, stops the first worker at the
human approval boundary, delivers an approval while no worker is
running, then starts a replacement worker. It checks one effect
receipt, one simulator application and the final target version.
This is an **independent-worker handoff on one CI host**, not a
multi-host/region failure campaign or measured availability result.


## E6 shadow rehearsal (still no policy promotion)

`POST /v1/rollouts/{id}/shadow/{incident_id}` records a deterministic,
tenant-scoped **would-assign** decision for an existing incident. It requires
operator authentication, an untampered draft bundle and an incident pinned to
the known-good incumbent; the rollout row is locked so pause/rollback cannot
interleave a new shadow observation. Duplicate calls reuse the same immutable
record. `GET /v1/rollouts/{id}/shadow-summary` reports only aggregate
hypothetical membership; it cannot claim outcome or recovery performance.
Every shadow response explicitly reports `exposure_enabled=false`.
The `/approve` gate remains closed until independent E5, signing, separate
human release authority and real canary fail-safe evidence exist.

## Expanded E8 adapter conformance

The development-only conformance suite now requires seventeen scenarios,
including missing effect-status retention, status recovery, and external
target-version changes. It pins the current simulator source digest and suite
version. A green `LAB_PASS` applies **only** to the disposable simulator:
it is not proof that a third-party adapter has stable idempotency keys,
atomic fences, independent postconditions or sufficient retention.
No external effect connector is enabled.


### Read-only PostgreSQL/Temporal recovery audit (G3)

`python -m backend.workers.recovery_audit --stale-seconds 300 --limit 20`
compares aged, attempted/acknowledged PostgreSQL starts with Temporal's
reported workflow identity and conservatively classifies unresolved
simulator receipts. It is bounded and non-mutating; audit findings require
human review. Unknown history never authorizes a retry, and a green scan
is not proof of multi-host recovery or a production certification.
The CLI prints its JSON report before exiting: `0` means the bounded scan
found no inconsistencies, `1` means at least one audited record has a
finding, and `2` means the scan or receipt sample was truncated.
If `scan_truncated` is true, re-run with `--after-id` set to the report's
`next_after_id` and `--observed-at` set to the first report's `observed_at`
ISO-8601 timestamp, keeping the same `--stale-seconds` and scan limit.
This pins the age cutoff so newly aged records do not shift later pages.
`after_id` and `next_after_id` are outbox row IDs, not incident IDs;
`next_after_id` is null on the final page. Each page re-checks duplicate
START_WORKFLOW intents for the selected incidents across the whole table,
including intents outside that page. Reports are **not** a consistent
multi-page database snapshot: concurrent writes or retention can change
subsequent results; investigate findings independently. None of
these exit statuses authorizes an automatic retry or a production release.

## Offline ML triage experiment

The optional [ML triage experiment](docs/ml-triage.md) trains and evaluates a scikit-learn classifier against a class-prior baseline on family-disjoint simulator scenarios. It is offline only; independent labeled data and comparison with the incumbent investigator are still required. No learned policy is deployed or promoted.

## External observability: Prometheus alert snapshot

Operators can retrieve real pending and firing alerts from a Prometheus
server without granting OpsBlaze permission to alter infrastructure.
This is a standalone, read-only CLI integration; it does not admit
simulator incidents, execute recovery, or enable an external effect adapter.

From an authorized operator environment, run:

```bash
python -m backend.prometheus_alerts --base-url https://prometheus.example.org
```

Set `OPSBLAZE_PROMETHEUS_TOKEN` through your organization's secret manager
if the configured endpoint requires a bearer credential. Use an
operator-approved endpoint and least-privilege read-only identity; the URL
is trusted administrator configuration, never a browser-supplied value.
For a local development HTTP server on a literal loopback address only,
use `--allow-loopback-http` without credentials.

The command calls the Prometheus `GET /api/v1/alerts` API and writes a
versioned JSON snapshot to stdout, including observation time, alert state,
UTC activation time, and only the allowlisted alertname, severity and
service labels. Other labels and annotations are not exported. These three
labels can still contain sensitive customer information: protect stdout
and any file or system that consumes it. No credentials are included in
the report. Do not treat an empty successful snapshot as proof of overall
service health.

The request has TLS verification, a total deadline, bounded response bytes
and alert count, no automatic redirects, and no environment-proxy
inheritance. Malformed upstream responses and failed requests return a
nonzero exit code rather than an empty success report. Prometheus labels
are untrusted data and must not be interpreted as commands. Private CA,
mTLS, live customer identity and networking qualification remain outside
this connector's verified scope.

Verification: `python -m pytest -q tests/test_prometheus_alerts.py`.
Tests exercise an actual local HTTP server with controlled responses;
they do not certify a live Prometheus deployment. The API contract is
documented at https://prometheus.io/docs/prometheus/latest/querying/api/#alerts.



### Durable alert journal and read-only agent triage

Run the collector from an authorized operator account, using a private directory and one source ID per configured Prometheus instance:

```bash
python -m backend.prometheus_alerts --base-url https://prometheus.example.org --journal alerts.db --source-id checkout-monitor
python -m backend.prometheus_alerts --journal alerts.db --source-id checkout-monitor --latest
```

The journal keeps up to 100 successful snapshots per source, deduplicates exact snapshot content, and checks the stored digest when reading. It is a local SQLite store, not the tenant-scoped PostgreSQL incident store. It requires a trusted local operator and private filesystem permissions; a source ID is not an authorization boundary. An older snapshot is not current telemetry or proof of recovery.

The optional operator triage command consumes the latest recorded observation and invokes the Responses API only with explicit provider opt-in. Configure an approved model and API credential through your organization's secret manager. Do not use real customer data without approval. Even aggregate counts may be sensitive.

```bash
python -m backend.alert_triage --journal alerts.db --source-id checkout-monitor --model YOUR_APPROVED_MODEL --allow-provider --output triage.json
```

The model selects among three strict tools (overview, state-specific severity counts, final review recommendation). Only aggregate numeric counts and fixed state/severity names enter model-facing tool results; original labels, alert annotations, customer identifiers, credentials and snapshot metadata are not sent. The application validates citations against observed tool results, requires supporting counts for a recommendation, rejects unexpected tools and duplicate calls, and defaults to abstention on failure. There are at most four requests, 512 output tokens per request, a 45-second overall deadline, and bounded response bytes. The report records observed time, a digest of the input snapshot, the selected model, actual provider-reported usage when available, and tool trace. The versioned report also records the deterministic priority rule's decision and whether a completed model recommendation agrees with it. Agreement is not an independent quality measurement, and failed runs have no agreement value. The local output file is published without replacing an existing file; use a private directory on a filesystem supporting hard links. The provider is instructed not to store responses; verify organizational retention controls separately.

This is a deliberately narrow monitoring triage workflow, not root-cause inference, a validated model improvement, a durable Temporal agent checkpoint, or a real recovery adapter. It does not create simulator incidents, invoke external infrastructure actions, or authorize a recovery. No model is needed to interpret the counts manually. Production credential verification, a tenant-scoped durable external incident lifecycle and live-model evaluations remain open.

Verification: `python -m pytest -q tests/test_prometheus_alerts.py tests/test_alert_triage.py`. The tests use a local HTTP server for collection, an actual SQLite journal, a scripted model transport for tool behavior, and an HTTP transport fixture for the provider contract. Live model behavior and customer deployment require separately authorized qualification.


### Configured service evidence

The opt-in dashboard accepts `requests_per_second` and `saturation_ratio`
queries in addition to latency, error ratio, and availability. Configure a
single aggregated Prometheus request rate in requests per second and a
single resource utilization ratio between 0 and 1. The historian records
observations under their approved source binding. Missing values stay
unavailable and configured zeroes remain visible.

The native telemetry qualification uses a disposable loopback database,
Prometheus, tenant-routed Loki, and an OpenTelemetry Collector. It checks
the real read-only monitoring cycle, partial observations during a Loki
outage, recovery after restart, tenant isolation, and denial after source
disablement. The Collector log must contain the admission trace and span
identifiers recorded by OpsBlaze. The Services and Telemetry browser check
uses the actual persisted observations. CI pins and verifies the three
binary archives, then retains the aggregate report and browser captures
as `native-telemetry-evidence`.

With a migrated disposable PostgreSQL database in `OPSBLAZE_DATABASE_URL`,
a built frontend, the observability extra, and Playwright Chromium installed,
run the same check with explicit binary paths:

```sh
python -m scripts.verify_native_telemetry --disposable-postgres --browser \
  --prometheus /path/to/prometheus --loki /path/to/loki --collector /path/to/otelcol \
  --output /path/to/disposable-evidence/result.json
```

These results qualify the named disposable stack. The application retains
its diagnostic trace references and simulator-only recovery scope.

An operator can collect active alerts and service-specific golden-signal
observations using the same Prometheus endpoint and existing local journal.
Use a private, administrator-controlled JSON configuration, with a unique
source ID per monitoring instance. Example (adapt the query to your actual
instrumentation and validate units/thresholds before use):

```json
{
  "source_id": "checkout-monitor",
  "base_url": "https://prometheus.example.org",
  "services": {
    "checkout": {
      "traffic": {
        "query": "sum(rate(http_requests_total{service=\"checkout\"}[5m]))",
        "threshold": 1,
        "direction": "below"
      }
    }
  }
}
```

Supported signal keys are latency, errors, traffic, saturation and the optional
Loki-derived loki_errors signal. Each configured query must produce one finite
scalar or a single-series vector. Up to eight services and 40 queries are
supported; at most four queries run concurrently, with a six-second individual
query deadline and a 90-second total collection deadline. The configuration
and query hashes are retained with the observation; raw PromQL and returned
metric labels are not stored. Alert counts are grouped by exact service
label, with unmatched alerts counted separately. Query evaluation time is
recorded, not asserted to be raw-sample freshness or an atomic snapshot.

```bash
python -m backend.operational_review --config monitoring.json --journal alerts.db
python -m backend.alert_triage --journal alerts.db --source-id checkout-monitor --model YOUR_APPROVED_MODEL --allow-provider --output triage.json
```

Collection exit 0 means the configured observations were available, not that
the service is healthy. Exit 2 means an observation was stored but one or
more metric queries had no data or were unavailable. Exit 1 indicates
collection or journal failure. Configure a scheduler to invoke collection
at an operator-approved interval; no scheduler is bundled. The triage model
gets anonymous numbered service groups, alert counts and fixed threshold
states, never service names, raw values, or PromQL. When service evidence is
present, the model must observe and cite it before making a non-abstaining
recommendation, and can use at most five provider requests. This is symptom
correlation, not proof of root cause, recovery, or superior model accuracy.
The existing alert-only configuration remains supported. For optional log-derived
metrics, add a top-level Loki configuration with base_url and tenant_id (null
for a single-tenant endpoint), and add a loki_errors rule to a service using
the same query, threshold and direction fields. Use an approved LogQL metric
aggregation, not a raw log stream. The collector uses the Loki instant-query
API. Configure OPSBLAZE_LOKI_TOKEN separately from OPSBLAZE_PROMETHEUS_TOKEN;
bearer credentials require HTTPS. The tenant identifier is a configured
single-tenant routing header, not an authorization mechanism. Enforce
authorization at the Loki gateway. Raw log streams are rejected and the model
receives only fixed threshold states, not raw log labels, query text or values.

Triage rejects stale or future-dated observations before calling the model.
Metric breaches can require REVIEW_METRICS even without a firing alert;
unavailable signals can require INSUFFICIENT_TELEMETRY. Neither outcome
establishes root cause or recovery. The deterministic policy validates the
model's decision and cited observations.

Protect the configuration, journal and reports as customer operational
data. This path remains read-only and local, not a PostgreSQL/Temporal
external incident workflow. Live customer Prometheus/Loki and model qualification,
continuous deployment, identity verification and production load testing
remain open.

References: [Prometheus HTTP API](https://prometheus.io/docs/prometheus/latest/querying/api/)
and [Google SRE monitoring guidance](https://sre.google/sre-book/monitoring-distributed-systems/).

Focused verification: `python -m pytest -q tests/test_operational_review.py tests/test_prometheus_alerts.py tests/test_alert_triage.py`.

### Operational input and journal hardening

Monitoring responses, local configuration, model responses and tool arguments reject duplicate JSON keys, non-finite JSON numbers and container nesting beyond 64 levels. A stored snapshot may not exceed 4 MiB; the read path checks that limit before returning the stored content and verifies its digest. Latest-snapshot reads open SQLite in read-only mode and do not create missing files.

Use an operator-owned private directory for the journal and its SQLite sidecars. The journal must be a regular file with a single link; on POSIX it must be owned by the effective operator and have no group or other permission bits (for example, mode 0600). Existing journals with broader permissions must be corrected by the authorized owner before use. On Windows, configure filesystem ACLs separately. These checks assume a trusted parent directory; they do not defend against a privileged local attacker who can replace that directory or rewrite both the snapshot and its digest. The digest is an integrity check, not an authenticated signature. Storage quotas and database backups remain operator responsibilities.

Focused regression verification: `python -m pytest -q tests/test_prometheus_alerts.py tests/test_operational_review.py tests/test_alert_triage.py`.


### Service-level objectives and multi-window burn-rate evidence

The optional top-level `slos` map associates existing configured services with a fractional availability objective (for example 0.999) and four operator-supplied Prometheus error-ratio queries, keyed exactly by `5m`, `1h`, `30m`, and `6h`. Each query must represent the same SLI, including consistent numerator and denominator definitions, for its stated window. Verify that the queries return an unavailable/empty or non-finite result for zero traffic rather than falsely reporting zero errors. A numeric error ratio must be between zero and one. The collector does not infer or validate PromQL window semantics.

For the 30-day budget example in [Google's SRE workbook](https://sre.google/workbook/alerting-on-slos/), burn rate is error ratio divided by (1 - objective). The fast pair (5m and 1h) requires both rates above 14.4; the slow pair (30m and 6h) requires both above 6. Either qualifying pair produces BREACHED. Otherwise, unavailable windows produce UNAVAILABLE rather than a clean bill of health. A known breach with incomplete evidence is still retained, marked incomplete, and returns collection exit 2. The observation stores each window's query hash, ratio, burn rate and availability, not the query text. The agent receives only the fixed slo_burn state. A burn alert is not a root-cause finding, a measured 30-day SLO violation, or recovery authorization.

All four SLO queries count toward the existing 40-query collection cap and share the four-request concurrency limit. Configuration, normal collection, and triage use the same commands documented above; there is no new database, scheduler or external write capability.

Focused tests cover paired-window logic, malformed/missing ratios, local HTTP collection, journal replay, privacy and partial-exit semantics. Real SLI configuration and sustained production workload qualification remain operator responsibilities.

### Production design references and remaining qualification

The engineering direction draws on [PagerDuty alert identity and lifecycle](https://docs.pagerduty.com/incident-management/incidents/alerts), [Alertmanager high availability](https://prometheus.io/docs/alerting/latest/high_availability/), [Datadog's reproducible SRE evaluations](https://www.datadoghq.com/blog/engineering/bits-ai-eval-platform/), [HolmesGPT diagnostic evaluation methodology](https://holmesgpt.dev/dev/development/evaluations/adding-evals/), [incident.io service catalog](https://incident.io/catalog), and [Grafana Loki query limits](https://grafana.com/docs/loki/latest/configure/loki-limits/). These are public design references, not claims of equivalent capabilities. External incident identity/lifecycle, durable automated ingestion, historical replay against independently labeled cases, service dependency context, tenant-scoped PostgreSQL/Temporal integration and real deployment qualification remain outstanding.


### Foundation boundary hardening

Write requests are limited to 64 KiB, a 10-second request-body receive deadline and 1,024 ASGI body frames before application admission. Ambiguous or inconsistent declared body lengths are rejected. This is an application boundary, not a substitute for reverse-proxy connection, header, request-rate and timeout controls; ASGI servers and proxies may normalize or reject framing before the middleware receives it.

The Settings object no longer includes the primary/projector database DSNs, local operator/reviewer tokens or Temporal API key in its ordinary string representation. Explicit serialization still contains field values and must never be logged. Local configured credentials must be printable non-whitespace ASCII. An explicit OPSBLAZE_CREDENTIALS_FILE must be a regular file with a single link; on POSIX the file must be owned by the service process user and have no group or other permission bits. Keep its parent directory private to prevent path replacement. Windows ACLs and other configuration sources, including .env and environment variables, need independent protection. Existing credential-file deployments should verify ownership and permissions before upgrading.

Focused verification: `python -m pytest -q tests/test_request_body_boundary.py tests/test_settings_boundary.py`. Full API, identity-provider, database and workflow integration qualification remains separate.


### Identity and admission header boundaries

The HTTP middleware validates identity headers before reading write-request bodies or invoking endpoint dependencies, including on GET requests. Authorization, local operator/reviewer credentials and tenant identifiers must be nonempty printable ASCII within their respective limits (8,200, 8,192, 8,192 and 64 characters). Duplicate identity, Idempotency-Key or If-Match header fields produce a generic HTTP 400 without reflecting their values. Missing credentials still go through the existing authentication policy; header validation does not authenticate a principal or change role or tenant authorization. Local configured credentials are limited to 8,192 characters to match the ingress boundary.

These are application-level checks for ASGI header fields, not proof of proxy-level request normalization or full authentication qualification. Deployments must retain their server and reverse-proxy limits and reject ambiguous framing there as well.

Focused verification: `python -m pytest -q tests/test_request_body_boundary.py tests/test_settings_boundary.py`.


### Runtime identity-provider signing-key hardening

Production API bearer verification and signed identity revocation events share a runtime JWKS client. It uses the administrator-pinned HTTPS endpoint, disables redirects and environment-proxy inheritance, and bounds the response to 256 KiB and 50 key records. Compressed responses, ambiguous JSON metadata and unusable key sets fail closed. Accepted signing keys are public RS256 RSA keys with 2,048–8,192-bit moduli, exponent 65537 and unique printable key identifiers. If key_ops is provided it must be ["verify"]. Other key types and algorithms are not used. An approved identity provider must meet this deliberately narrow contract.

The existing five-minute key-set cache and refresh-on-new-key-ID behavior are retained. Only successfully validated sets populate the cache. The client uses a five-second HTTP timeout for connection/read operations; this is not a total authentication deadline or an upstream request-rate limiter. A deployment still requires trusted endpoint configuration, suitable proxy and identity-provider capacity controls, TLS qualification, live key rotation and a revocation delivery drill. The community release gate remains unchanged.

Focused verification: `python -m pytest -q tests/test_jwks_boundary.py`. The tests use real generated RSA signing keys and a controlled HTTP transport, not a live identity provider. Run the existing OIDC API and database-backed tests separately in the native integration environment.


### Database, worker, browser and dependency boundaries

The main SQLAlchemy engine enables parameter hiding for its ordinary logging
and errors, preserves connection pre-ping and limits asyncpg connection
establishment and pool acquisition to ten seconds each. This does not bound
query execution or transactions, and it does not automatically configure the
separate projector engine. Driver/server error messages may still contain
sensitive values; retain the existing exception redaction rules.

Worker heartbeat intervals must be 1–3,600 seconds and the configured stale
threshold must be 1–86,400 seconds. Configure a stale threshold comfortably
above the heartbeat interval and qualify it under representative database
latency. Configuration bounds do not prove worker presence or failover.

Frontend application API helpers and the main workbench now use a shared
same-origin /v1/ transport that rejects redirects, disables browser caching
and suppresses referrer disclosure. Existing AbortSignals and caller headers
are retained. The transport does not automatically retry failed mutations.
Deploy the application and API on the same origin, and avoid API redirects.
This policy applies to the application API, not the separate OIDC login flow.

Main Python CI installs the ML extra for the required regression tests.
Dependency auditing also covers the resolved optional AI, ML and observability
environment; existing hashed build/runtime and npm audit steps remain. The
dedicated ML workflow uses the same required-results plugin and does not
persist checkout credentials. These changes expand verification coverage,
not a claim that the vulnerability scan has passed.

The focused database tests validate options at the engine factory boundary
without a live asyncpg driver. The browser transport tests exercise request
construction using a controlled fetch implementation. Native PostgreSQL
transaction isolation and tenant-level RLS, Temporal replay and multi-host
crash recovery, full browser build and deployment tests, dependency scan
results and a real disaster-recovery drill remain separate acceptance
requirements. Do not change the Community release gates on the basis of
these local tests.


### Temporal outbox lease and whole-item deadline

Temporal dispatch is sequential within each bounded claim batch (at most 20
distinct incidents). A claim reserves its row for the greater of the existing
exponential retry delay and ten seconds per requested batch slot plus a
30-second margin. Thus the first claim for a single item has a 40-second
lease, and a requested ten-item batch has a 130-second lease. The timestamp
is taken after selecting the eligible rows. Each item has a cooperative
ten-second deadline covering trace lookup, delivery and acknowledgment;
the inner five-second Temporal RPC delivery deadline is retained. On timeout
there is no success acknowledgment by the dispatcher, and the durable row
is eligible for retry when its lease expires. Attempt fencing, stable
workflow IDs, per-incident causal ordering and projector claim separation
remain in place. The experience-projection retry schedule is unchanged.

Longer leases trade slower initial recovery after an actual crash for less
premature reclaim during normal delivery. This is not an exactly-once
delivery guarantee: remote operations can commit despite local cancellation,
and local clocks, stalled database commits, scheduling pauses and cooperative
cancellation can exceed a lease. Native multi-dispatcher PostgreSQL and
Temporal fault injection are still required; do not infer HA certification
from the timing policy. Maintain synchronized worker clocks.

Focused policy tests: `python -m pytest -q tests/test_outbox_timing.py`.
Database-backed regression tests in `tests/test_dispatcher.py` additionally
check the persisted lease and progress of the next item after a stalled ACK.


### Independent metric validation and offline monitoring triage scoring

The collector validates service counts against the recorded alert list and
validates every metric before returning a snapshot. Triage repeats these
checks before contacting the model. Metric evidence must contain the numeric
value (or null), finite threshold, direction, source and canonical query
digest. Threshold states are recomputed rather than trusted; Loki and
Prometheus signals must match their configured source. SLO evidence must
contain all four window records, the 30-day budget, objective, derived burn
rates, paired breaches and completeness flag. Each derived value and the
summary are independently checked. Inconsistent observations are rejected;
older incomplete or manually assembled records may need recollection. The
provider still receives anonymous group counts and validated states only.
These consistency checks do not authenticate the monitoring endpoint's
underlying measurements or prove the configured query represents the SLI.

The separate offline evaluator compares saved triage reports with externally
assigned labels; it does not generate labels from the agent or its rules:

```sh
python -m backend.evaluation.alert_triage_eval --oracle labels.json \
  --oracle-sha256 <independently-pinned-canonical-sha256> --reports reports.json
```

The oracle is a JSON array of objects with exactly snapshot_sha256 and
expected; expected is one of REVIEW_FIRING, REVIEW_METRICS, REVIEW_PENDING,
INSUFFICIENT_TELEMETRY or NO_ACTIVE_ALERTS. The evaluator owner must freeze
labels and distribute their canonical SHA-256 separately before inspecting
candidate outputs. Canonical JSON uses sorted keys, compact separators and
no nonfinite numbers. The reports file is a JSON array of actual saved
triage reports, with one report per snapshot digest and one model per
evaluation. Each input is capped at 8 MiB and the oracle at 10,000 cases.
Missing, duplicate, unrelated or inconsistent report records fail closed.
The evaluator reports overall and selective accuracy, coverage, failed and
abstained runs, false no-alert recommendations and per-label support.
The comparison baseline is the rule decision reported by the original
runner, not an independently recomputed or authenticated reference.
A digest pin binds the submitted labels but cannot prove their independence,
representativeness or custody; report identity likewise does not authenticate
how a trial was produced. This is offline label-agreement measurement, not
root-cause accuracy, recovered-service proof or permission to promote policy.

Focused checks: `python -m pytest -q tests/test_metric_evidence.py tests/test_alert_triage_eval.py`.
Full collector and triage integration regressions remain in the existing CI
suite. Real independently labeled incidents and authenticated execution
evidence are still required for qualification.


### Offline ML quality and guarded-model comparison

The offline simulator triage benchmark fits logistic regression on the
training split, selects thresholds only on validation and reports untouched
test results. It now compares unguarded logistic regression, a class-prior
baseline and guarded logistic regression. The guarded variant uses the same
model probabilities but may propose only when the recorded target exists,
there are no unresolved effects on the target and at least two probe calls
are budgeted. Its threshold is selected only among eligible validation
examples; if none qualify it abstains everywhere. These are necessary route
conditions, not a replacement for policy pins, evidence checks, target
health, human review or authorization.

Reports now expose per-family support, coverage, accuracy, false proposals
and selective risk, together with macro averages and worst observed
selective risk. A family with no proposals has undefined selective risk,
not zero risk. Feature diagnostics count shared feature vectors across
splits and conflicting labels for identical vectors. These identify limited
feature discrimination and possible overlap; identical coarse features do
not prove duplicated incidents. Probability metrics for the guarded variant
still describe the underlying logistic model, not the guarded decisions.

Use the existing offline command with an independently curated input dataset:
```sh
python -m backend.evaluation.ml_triage --input dataset.json --output report.json
```
Focused verification:
```sh
python -m pytest -q tests/test_ml_triage.py tests/test_ml_quality.py tests/test_alert_triage_eval.py
```
The dedicated ML CI workflow now selects all three files. Tests use synthetic
fixtures and actual scikit-learn estimator fitting; no real incident dataset,
authenticated label custody, calibrated production probabilities, online
inference deployment or promotion authority is established by these results.


### Anomaly benchmarks, calibrated artifacts and read-only ML shadow audit

External datasets to acquire at a pinned revision, with attribution and
independently retained data digests:

- [Numenta NAB](https://github.com/numenta/NAB): labeled time series.
- [RCAEval](https://github.com/phamquiluan/RCAEval): controlled microservice
  failure cases with ground-truth root services.
- [OpenRCA](https://github.com/microsoft/OpenRCA): real-world software
  failure cases and associated telemetry.

The benchmark runner accepts NAB timestamp/value CSV plus its separate
combined_labels.json, checks raw-file SHA-256 pins, and reports point-level
precision, recall and F1 after a causal warm-up. This is not the official
NAB event-window scoring algorithm. The RCA rank command consumes a JSON
array of opaque case IDs, known onset sample indices, and aligned numeric
series per candidate service (exact fields case_id, onset, series). It
does not accept root labels. The separate score command consumes the rank
output and a JSON object mapping case IDs to root service names. Both
inputs must be independently pinned. RCAEval/OpenRCA telemetry must be
normalized into that contract first; a native full-suite converter and
verified upstream benchmark runs are not supplied. The baseline ranks
robust deviations from a fixed pre-onset window; association is not
causality, and fault onset supplied by a benchmark is not an online detector.

```sh
python -m backend.evaluation.benchmark_runner nab --input series.csv \
  --input-sha256 DATA_SHA --labels combined_labels.json --labels-sha256 LABEL_SHA \
  --series-id 'relative/path.csv' --output anomaly-report.json
python -m backend.evaluation.benchmark_runner rank --input cases.json \
  --input-sha256 CASE_SHA --output rankings.json
python -m backend.evaluation.benchmark_runner score --input rankings.json \
  --input-sha256 RANK_SHA --labels oracle.json --labels-sha256 ORACLE_SHA \
  --output rca-report.json
```

For supervised simulator-label prediction, the calibrated artifact harness
requires train, calibration, validation and test case families to be disjoint.
It trains logistic regression, fits a separate sigmoid calibrator, selects
a guarded threshold on validation, and measures raw versus calibrated Brier
score and log loss on test. The artifact is a versioned JSON parameter file,
not executable pickle or joblib data. It records the dataset digest, model
coefficients, calibration parameters, threshold and training distributions.
The reported canonical artifact digest must be pinned independently before
shadow scoring. Keep older approved-for-evaluation files and their pins to
repeat or roll back an offline audit. This is not a signed production model
registry or promotion controller.

```sh
python -m backend.evaluation.shadow_ml fit --input four-split-dataset.json --artifact model.json
python -m backend.evaluation.shadow_ml shadow --input feature-batch.json \
  --artifact model.json --pin ARTIFACT_SHA
python -m backend.evaluation.shadow_route_audit --tenant approved-tenant \
  --limit 500 --artifact model.json --pin ARTIFACT_SHA
```

Shadow batches compare fixed-binned feature distributions with training
using total variation distance. Default drift threshold is 0.2 and minimum
batch support is 30. Detected drift or insufficient support forces
abstention. These heuristic thresholds require deployment calibration;
marginal drift checks do not establish concept drift or model accuracy.
The route audit uses the existing configured native PostgreSQL connection,
a read-only transaction, statement deadline, tenant filter and bounded
recent route selection. Run only under an authorized operator identity and
prefer a separately restricted read-only database account. It projects
known features and reports aggregate disagreement with incumbent handoffs;
it neither mutates the router nor establishes which routing decision was
correct. This is an operator-invoked audit, not always-on shadow serving.

Focused checks: the dedicated ML workflow covers the earlier ML harness,
triage scoring, benchmark runner, telemetry baseline, calibrated artifacts
and route audit tests. Public benchmark ingestion, native DB execution,
independent production labels, artifact signing/registry operations and
live monitoring remain separate qualification tasks. No simulator output
may authorize recovery or policy promotion.


### Connected read-only monitoring cycle

The monitoring collector, private SQLite observation journal and triage engine
can now run in one operator-invoked cycle:

```sh
python -m backend.monitoring_pipeline --config monitoring.json \
  --journal observations.db --output cycle.json
```

Default review is the existing deterministic local priority rule, with no
model provider request. To opt in to the same bounded model triage used by
the standalone command, provide the authorized model identifier and
OPENAI_API_KEY through the process environment:

```sh
python -m backend.monitoring_pipeline --config monitoring.json \
  --journal observations.db --output cycle-ai.json \
  --allow-provider --model APPROVED_MODEL
```

The cycle binds the review to the exact observation collected in that
invocation, checks the journal digest before review, checks review identity
and observation integrity again before publication, and publishes a new
private report using the existing no-overwrite writer. A concurrent newer
observation cannot silently replace the input to that review. Partial
telemetry is explicit even when a known SLO breach exists. Exit 0 means
completed review with available configured signals, not healthy services;
2 means completed review with partial telemetry; 1 means failure or
incomplete review. Persistence is a separate step from report publication,
so a crash or publication failure may leave a usable journal record without
a cycle report. A provider report is nested under triage and can be
extracted for the independent alert-triage evaluator. Local-rule results
are not model trials.

#### Stack integration boundary

- The existing React/TypeScript → FastAPI → PostgreSQL outbox → Temporal
  → simulator investigation and approval path stays authoritative.
- The connected Prometheus/Loki → observation journal → local or model
  triage path produces non-authorizing evidence for operator review.
- The calibrated ML model and drift audit use the existing persisted
  simulator routing features, not arbitrary external telemetry. The
  read-only route audit remains separate from live route selection.
- Offline public benchmark data feeds anomaly/RCA evaluation; separately
  labeled route data feeds classifier training/calibration and shadow
  scoring. Neither dataset's label semantics should be silently translated
  into recovery authority.

Next integrations require an authenticated tenant-to-monitoring-source and
service-to-incident identity mapping, a PostgreSQL evidence schema and
migration with scoped access, durable ingestion/idempotency, a protected
read-only API projection for the workbench and independently verified
external data. A monitored service name is not an authorized simulator
target ID. Do not route external observations to a simulator recovery
workflow or promote an ML artifact on the basis of this cycle.

Focused boundary tests: `python -m pytest -q tests/test_monitoring_pipeline.py`.
The loopback integration test in tests/test_operational_review.py exercises
the real HTTP collector, journal and local review path; it requires the
full repository test environment.


### Monitoring-to-PostgreSQL-to-workbench vertical slice

Apply the new migration using the existing authorized migration account
(`alembic upgrade head`). The new monitoring_observation table stores only
a bounded anonymous aggregate and the tenant, operator-assigned source ID,
snapshot digest and observed timestamp. Raw telemetry, service labels,
query text and model transcripts stay out of PostgreSQL and the API.
The private observation journal remains the source for full snapshots.

A trusted operator who controls the monitoring configuration and database
credentials can explicitly opt into publication for an approved tenant:

```sh
python -m backend.monitoring_pipeline --config monitoring.json \
  --journal observations.db --output cycle.json --postgres-tenant demo
```

The same provider opt-in rules still apply. The cycle validates count and
numeric evidence, binds triage to its snapshot digest, and commits the
anonymous summary before reporting PostgreSQL publication. Exact replay
of the same tenant/source/snapshot/summary is idempotent. A conflicting
review for that same identity is rejected, not silently overwritten.
A database failure does not publish a successful cycle report. The local
journal, database and private output file are separate persistence steps,
not a distributed atomic transaction; a committed DB row can survive a
later report-file publication failure.

The authenticated read-only API is `GET /v1/monitoring/latest?source_id=monitor`.
It uses the established identity-derived tenant scope and returns 404 for
an absent tenant/source observation. The latest row is selected by observed
timestamp and digest tie-break, not by insertion time. It uses the existing
no-store and browser security headers. The Queue health workspace now
includes a Monitoring intelligence panel; enter the configured source ID,
load the recorded review, and inspect its timestamp, status and counts.
Changing authentication scope or source invalidates the displayed results
and stale requests. No web mutation or external recovery authority was
added.

The new table enables RLS with no non-owner policies and grants no
projector access. As with the existing application-owned schema, its
owner bypasses RLS. Explicit tenant filtering is the API boundary; this
does not prove isolation from a compromised owner credential. The CLI
tenant assignment is trusted operator configuration, not a separate
authenticated tenant-to-source registry. A dedicated restricted ingest
identity, protected mapping, bounded retention/purge and backup
qualification are still required before continuous production ingestion.

Local projection and orchestration boundary tests and the standalone
TypeScript monitoring contract tests cover the new interfaces.
`tests/test_pg_monitoring_store.py` is selected by existing native
PostgreSQL CI and tests replay, conflicting summaries and authenticated
cross-tenant access. Full native migration/restore, frontend build and
browser qualification remain unverified in this environment.

This connects monitoring collection, rule/model triage, durable aggregate
storage, authenticated API and operator UI. Historical Prometheus
anomaly/RCA acquisition, service dependency mapping, independent external
incident workflow orchestration and live ML shadow/drift observability
are separate integrations still to be implemented or qualified. Never
translate an external service label into an authorized simulator target.


### Approved monitoring sources and historical anomaly review

Migration 0059 adds a database-managed monitoring_source registry. Before
using --postgres-tenant, an authorized database administrator must approve
the source ID, tenant ID and canonical configuration SHA-256. Source IDs
are globally unique in the registry. The digest covers the full validated
configuration (endpoints, service queries, thresholds, Loki scope and SLO
rules); it does not cover process-environment credentials. Calculate the
pin from the exact configuration with:

```sh
python -c "from backend.operational_review import read_config; from backend.monitoring_binding import config_pin; print(config_pin(read_config('monitoring.json')))"
```

The DBA registers the reviewed binding in monitoring_source (source_id,
tenant_id, config_sha256, enabled). There is no HTTP registration endpoint
and the ingestion command never creates or enables a registry entry.
Use parameterized DBA tooling and independently review endpoints, credential
scope and tenant ownership; do not accept a pin supplied by an untrusted
operator as proof of approval. Existing summaries from before this migration
have a null configuration digest and are not exposed by the latest API.
Recollect them under the approved configuration rather than backfilling
unverified provenance.

The publication transaction locks and checks the active registry row;
unregistered sources, wrong tenants, changed configurations and disabled
sources fail closed. Latest API reads also join the active matching binding,
so disabled sources and old configuration summaries are no longer exposed.
The existing database owner still has unrestricted authority; RLS denies
non-owner access by default but does not protect against a compromised owner.
Separate restricted database identities and a registry administration audit
are still required for enterprise qualification. The preflight check before
collection is not a distributed transaction with network calls; revocation
after preflight cannot retract requests already in flight.

Historical anomaly review uses the existing configured Prometheus signal
and the same source approval. It requests one aggregated matrix covering
the latest completed minute boundary and the preceding 60 one-minute
evaluations. A gap, nonfinite value, extra series, warnings or unsupported
histogram fails closed; an empty series is NO_DATA. The latest value is
compared only with the 60 preceding values using the existing median/MAD
baseline (threshold 6, numerical scale floor 1e-6). This is a heuristic
anomaly score, not a calibrated probability or root-cause proof. PromQL
itself must be independently reviewed for causal evaluation and sample
freshness; evaluation timestamps alone cannot establish raw sample age.

```sh
python -m backend.monitoring_history --config monitoring.json --tenant demo \
  --service checkout --signal latency --output history-review.json
```

This operator-invoked command requires HTTPS, uses bounded read-only
requests, and rechecks the approved binding before emitting a new private
report containing only digests, window information and the anomaly result.
It does not yet publish anomaly results to the dashboard or schedule
continuous detection. Native PostgreSQL and live Prometheus tests are
qualification requirements, not implied by the local parser regressions.


### Monitoring authorization and stored-summary consistency

For PostgreSQL-enabled monitoring cycles, the approved configuration digest
is fixed before collection. The collected evidence must match that digest.
The registry is checked again before journaling and immediately before
investigation; a failed check stops the cycle, including any subsequent
provider call. Publication still checks and locks the binding in its
database transaction. These are separate checks, not atomic revocation
of an already in-flight network request. A previously written private
journal record may remain if a later authorization check fails.

MonitoringSummary now validates its aggregate invariants during both
projection and database readback: total and unmatched alert counts,
telemetry completeness, rule priority, model abstention and the strictly
non-authorizing promotion flag. A structurally valid but contradictory
stored summary is rejected by the API's existing unavailable response.
This does not authenticate the underlying measurements or protect against
a compromised database owner who can fabricate internally consistent data.

Focused local verification: 76 tests across monitoring binding, projection,
pipeline and historical parser boundaries. Native registry transactions,
live telemetry/provider access and full application CI remain separate
qualification requirements.


### Durable external monitoring workflow and restricted collector identity

Migration 0060 introduces monitoring_run, an immutable workflow result
pointer, and a unique, nullable ingest_role on the source registry. The
separate Temporal worker is operator-invoked, runs local-rule triage only,
and does not import or execute simulator recovery activities.

Before starting it, an authorized DBA must apply the migration and provision
a dedicated, non-owner PostgreSQL LOGIN with no inherited roles, elevated
privileges, schema CREATE privilege, or unrelated application-table access.
Grant schema USAGE, SELECT on monitoring_source, and SELECT/INSERT on
monitoring_observation and monitoring_run only. Do not grant UPDATE or
DELETE. Bind the new login name to the independently reviewed source
registry row's ingest_role. Keep the login secret outside Git and set
OPSBLAZE_MONITORING_DATABASE_URL in the collector process's private
environment. Do not distribute the application owner credentials to this
worker. Existing owner-based CLI compatibility is not a least-privilege
deployment. The startup check rejects elevated roles and unrelated public
table/sequence privileges, but a DBA must separately qualify other schemas,
functions, default privileges and the deployment's credential custody.

After configuring the existing Temporal address, namespace, and required
TLS settings, start the dedicated worker using its approved configuration:

```sh
python -m backend.workers.monitoring worker --config monitoring.json --tenant demo
```

An authorized Temporal client submits a caller-persisted canonical UUID:

```sh
python -m backend.workers.monitoring submit --config monitoring.json \
  --tenant demo --run-id YOUR_PERSISTED_UUID
```

Retain the UUID before submitting. If the client loses its response, inspect
the existing monitoring-UUID execution in the configured Temporal namespace
rather than inventing a new UUID. Temporal task queues are not themselves
authorization boundaries: namespace access, worker identities and client
permissions require deployment qualification.

The workflow sends only the run UUID, tenant/source identifiers and approved
configuration digest into Temporal history. Raw telemetry stays in activity
memory, and only the anonymous observation and run pointer reach PostgreSQL.
Unlike the original local CLI, this workflow does not keep a raw journal.
Activity retries are bounded (three attempts; 150 seconds per attempt and
eight minutes total). A transaction serializes competing commits for the
same UUID, verifies the binding and commits the observation and result
pointer together. A retry after a committed activity returns that pointer
without collecting again. Pre-commit retries can repeat read-only
monitoring requests; no exactly-once network claim is made. The workflow
is not an LLM-provider execution path.

RLS restricts each non-owner source login to its enabled source, tenant and
configuration. Insert triggers lock and recheck the binding, including
the actual login, without granting registry mutation permissions.
Revocation prevents new publication and hides prior records from the
restricted login. It cannot retract network requests or history results
already delivered. The owner still bypasses RLS. A collector can fabricate
internally consistent summaries for its authorized source; measurements
are not cryptographically authenticated. The complete application owner
separation and cross-host qualification remain production gates.

CI provisions a disposable restricted login and selects the new native
PostgreSQL and Temporal regressions. Those regressions were added but not
executed in the local environment. Local request/ordering/retry contract
and earlier monitoring boundary suite: 90 passing tests. An always-on
schedule, real provider orchestration, retention and backup/restore of the
new role grants require further work.


### Shadow ML observability

The existing read-only route audit can optionally emit an aggregate
OpenTelemetry span to the existing configured OTLP traces collector:

```sh
python -m backend.evaluation.shadow_route_audit --tenant demo \
  --artifact model.json --pin ARTIFACT_SHA --trace
```

Set the existing OPSBLAZE_OTEL_TRACES_ENDPOINT to the approved collector
URL and install the existing observability extra. Without --trace the
audit does not initialize the exporter. Existing trace sampling settings
apply; set an appropriate sample ratio for diagnostic audits. The
opsblaze.ml.shadow_audit span contains only bounded sample counts,
drift state, aggregate proposal/handoff counts and the five fixed
feature-distribution distances. Empty batches are NO_DATA, not evidence
of stable distributions. Contradictory counts, unknown states and
nonfinite distances are rejected before creating a span. Tenant IDs,
artifact digests, route records, feature values and exception text are
not exported as audit attributes. The audit remains non-authorizing.

The one-shot command attempts to flush traces after printing the local
JSON report. A detected initialization or flush failure returns exit
code 2 and leaves that report available. Flush completion and sampling
do not establish delivery to the collector. This is an opt-in audit
span, not a continuous metrics service, a model-quality alert rule or
proof of production drift detection.

The focused ML suite passed 81 local tests, including real SDK in-memory
span export and CLI opt-in/failure contracts. Live OTLP delivery, native
PostgreSQL acquisition and remote CI remain unverified.


### Dependency-aware RCA benchmark

The existing offline ranking baseline can now be compared with a
one-hop topology-aware candidate using the same input and held-out labels.
The rank-graph command expects the usual case_id, onset and series fields
plus dependencies, a list of directed [caller, dependency] edges over the
known candidate services. Provide aligned, equal-length series and an
independently established pre-incident topology; do not include root labels.

```sh
python -m backend.evaluation.benchmark_runner rank-graph --input cases.json \
  --input-sha256 CASE_SHA --output paired-rankings.json
python -m backend.evaluation.benchmark_runner compare --input paired-rankings.json \
  --input-sha256 RANK_SHA --labels oracle.json --labels-sha256 ORACLE_SHA \
  --output paired-scores.json
```

Both variants use the same robust anomaly scores and candidate set. The
topology variant normalizes by the largest score and adds half the largest
normalized anomalous direct-caller score only when the candidate itself
is anomalous (robust deviation >= 6). It never recursively propagates
scores, so cycles and repeated paths cannot inflate evidence repeatedly.
Unknown endpoints, self edges, duplicates and unequal lengths are rejected.
Comparison requires identical case coverage and candidate sets, then reports
both top-1/3/5 and MRR plus paired differences. The weight and cutoff are
fixed heuristics, not learned or production-calibrated. A healthy-looking
dependency receives no boost, and a ranking is not a verified cause or
authorization. Supply real, independently labeled telemetry and topology
to establish whether the approach helps; no live topology discovery or
production accuracy is implied.

Focused local verification: 32 tests, including 16 new graph and CLI cases.
The dedicated ML workflow selects the new test file.


### Signed shadow-model approval

The read-only route audit supports an additional signed-manifest check
before loading route records. An independent model reviewer supplies
the canonical model digest, approved generation and trusted Ed25519
public-key digest through a protected configuration or operator channel.
The manifest envelope has exactly two fields, payload and signature.
The payload contains schema_version (1), scope (READ_ONLY_SHADOW),
generation (positive integer), artifact_sha256, dataset_sha256, issued_at
and expires_at (integer Unix seconds). The validity interval is at most
30 days. The signature is the lowercase hexadecimal Ed25519 signature
over the domain-separated canonical JSON bytes produced by
backend.evaluation.model_manifest.signing_bytes. Sign outside the worker;
never commit signing keys.

```sh
python -m backend.evaluation.shadow_route_audit --tenant demo \
  --artifact model.json --pin ARTIFACT_SHA --manifest approval.json \
  --public-key reviewer-public.raw --key-pin APPROVED_KEY_SHA --generation 4
```

The public key file contains exactly 32 raw bytes. All four signing
options must be present together. The verifier checks key identity,
signature, model and dataset identity, approved generation, and
expiration. Wrong signers, stale generations and malformed envelopes
are rejected before the audit reads PostgreSQL. The existing digest-only
research invocation remains supported and does not assert signed approval.
A signed manifest verifies the designated reviewer's approval for shadow
evaluation, not model accuracy or authorization to recover a service.
The trusted generation and key must be maintained independently; there
is no automatic key custody, revocation service or persistent production
registry. Changing the trusted configuration is an administrative
operation, not an ML model decision.

The 55 focused tests passed locally across RCA, benchmark and manifest
verification, including real Ed25519 signatures and mocked database-read
boundary checks for the CLI. Native database reads and remote CI remain
unverified.


### Recurring signed shadow audits (native Linux)

The signed model manifest verifier, persisted route decisions, shadow
classifier, drift checks and existing OpenTelemetry exporter now have a
shared one-shot scheduled entrypoint. It audits the last settled UTC
hour, with a two-minute settlement delay, and selects only the first
simulator-routing-v2 decision for the explicitly supplied tenant.
The query uses a half-open time interval and fetches at most the
configured limit plus one; exceeding the limit fails the audit instead
of silently representing a partial sample as a complete window. It
does not infer recovery permission.

The scheduled entrypoint requires a valid signed manifest, independently
approved model/key digests and model generation. The approval is checked
before database acquisition and again before report publication. Its
database connection uses only OPSBLAZE_SHADOW_DATABASE_URL, never the
main application DSN. The database transaction is read-only and bounded.
A role preflight rejects obvious privileged or inherited-role logins;
it is not a proof of least-privilege grants or cross-tenant isolation.

```sh
python -m backend.evaluation.shadow_window --tenant TENANT \
  --artifact model.json --pin ARTIFACT_SHA \
  --manifest manifest.json --public-key public.key \
  --key-pin KEY_SHA --generation APPROVED_GENERATION --trace
```

The optional units in deploy/systemd/examples/ provide an opt-in native
oneshot service and timer, scheduled at minute 03 of each UTC hour.
They are examples, not installed or enabled automatically. A single
systemd unit does not overlap its own invocations, and Persistent=false
does not replay missed windows automatically. An authorized operator may
rerun one settled UTC hour by adding `--replay-end <UTC epoch seconds>`
to the command above and removing `--trace`. The requested end must be
hour-aligned and no more than 24 hours before the latest settled hour end.
Replay uses the currently approved signed model, not a historical model,
and produces only a local aggregate report marked `replay_requested`.

The audit pins the exact signed approval payload across the database read
and inference; a valid renewal or generation change during a run fails
closed instead of producing a mixed-approval report. Reports include
verified approval issue and expiry epochs. Before rotating an artifact,
an authorized operator can add `--check-approval` to the command above
and remove `--trace` to verify new independent pins and report expiry
without database access or inference. Stop the timer, stage the new
independently approved artifact, manifest and pins, run the preflight,
then resume only after success. This is not automatic rotation, a durable
rollback fence.

An authorized operator can separately retain retired model payloads in a
private, single-signer archive directory containing only
`<generation>.manifest.json` and `<generation>.model.json` files. The
active model, manifest and public key must remain outside that directory.
Stop audit and rotation activity and ensure exclusive operator access
before running the retention command. Use the independently maintained
active pins, not values copied from archive manifests. For example:

```sh
python -m backend.evaluation.shadow_retention --archive PRIVATE_ARCHIVE \
  --artifact model.json --pin ARTIFACT_SHA --manifest manifest.json \
  --public-key public.key --key-pin KEY_SHA --generation APPROVED_GENERATION
```

The default is a read-only plan with seven days of grace after signed
expiry (configurable from zero to 30 days). Only strictly older, expired
payloads with a different digest from the active model are eligible.
Review the plan against organizational retention and legal-hold policy;
append `--apply` only when authorized to remove those archived payloads.
Signed manifests remain as evidence; their retention is a separate policy.
The tool verifies archived signatures at issuance solely to establish
historical authenticity, never to authorize expired inference. It rejects
unknown files, linked files, inconsistent models and oversized inventories
(64 entries, 64 MiB). It never writes to PostgreSQL, alters the active
configuration, runs from the service, or grants promotion authority.
The archive must be exclusively controlled and quiescent; concurrent
rotation, multi-signer archives and automatic deletion are not supported.
A deletion failure may leave a partial batch; rerun the plan to reconcile.

For retained coverage diagnostics, export the structured aggregate reports
from one trusted, access-controlled tenant/service stream as a JSON array,
for one model generation and artifact. Run:

```sh
python -m backend.evaluation.shadow_coverage --input reports.json \
  --start UTC_START_EPOCH --end UTC_END_EPOCH --pin ARTIFACT_SHA \
  --generation APPROVED_GENERATION
```

Alternatively, an already-authorized operator can use the existing service
journal directly, without changing service permissions. Export only the
intended service account and time interval into an access-controlled file:

```sh
umask 077
journalctl --no-pager --output=json --since "$SINCE" --until "$UNTIL" \
  _SYSTEMD_UNIT=opsblaze-shadow-audit.service _UID="$SHADOW_UID" \
  _TRANSPORT=stdout > shadow-journal.jsonl
python -m backend.evaluation.shadow_coverage --journal-input shadow-journal.jsonl \
  --journal-uid "$SHADOW_UID" --start UTC_START_EPOCH --end UTC_END_EPOCH \
  --pin ARTIFACT_SHA --generation APPROVED_GENERATION
```

Choose the export interval to include only the requested audit windows
and account for scheduling delay; out-of-scope reports are rejected.
The reader checks the unit, non-root UID, stdout transport and unique
journal cursors. Failed-audit notices without a report do not count as
observations; unexpected or malformed messages fail closed. The export
is bounded to 4,096 entries, 16 MiB total and 64 KiB per entry. Use a new
file in a private directory and retain it only under approved policy.
This checks report coverage, not trace delivery, and cannot authenticate
an exported journal, guarantee persistence, or distinguish tenant
configuration changes in the same unit. Independently establish a
single tenant and model generation before interpreting the result.

The report distinguishes missing scheduled hours, zero-data observations,
explicitly replayed hours and duplicate scheduled reports. It accepts at
most seven days and 1,024 reports per query, rejects mismatched scope or
window metadata, and returns nonzero for missing or duplicate scheduled
reports. Replays do not erase scheduling gaps. Keep exports under the
same access and retention controls as their source. The tool cannot
authenticate saved reports or independently establish tenant provenance;
do not combine streams. Late commits, automatic catch-up, durable journal
configuration and collector receipt remain unqualified. This is not a
durable exactly-once streaming pipeline.

Before deploying, an authorized operator must provision the dedicated
opsblaze-shadow Unix account and separately qualified database read
identity, with only necessary route columns and independently enforced
tenant access. The application-side tenant predicate alone is not
database-enforced tenant isolation. Keep the owner credentials out of
the service environment. Place the independently approved model,
manifest and raw public key under /etc/opsblaze/shadow/ with read-only
access for the service account; do not install a signing private key.
Provide a protected /etc/opsblaze/shadow.env with the dedicated database
URL, OPSBLAZE_SHADOW_TENANT, OPSBLAZE_SHADOW_ARTIFACT_PIN,
OPSBLAZE_SHADOW_KEY_PIN, OPSBLAZE_SHADOW_GENERATION and the approved
existing OTLP traces settings. The example service requires tracing;
the command can also be run without --trace. Install the existing
observability extra when enabling tracing.

Inspect the unit files and validate them on the actual host before
installing the two examples under /etc/systemd/system/. Only then may an
authorized operator enable opsblaze-shadow-audit.timer. Configure access
and retention for the resulting aggregate journal records, and renew the
signed model approval before expiry. Reports retain the artifact digest
and UTC window bounds; raw route features are not printed. The existing
trace exporter emits aggregate diagnostics and validated UTC window bounds
for scheduled signed reports, without tenant IDs or artifact digests.
Replay reports cannot be exported through the shadow trace function.
Sampled or dropped traces cannot establish complete window coverage;
collector receipt is not guaranteed by flush success.

Local verification: 77 focused tests passed, including 22 new window,
signature, reader-contract and static timer tests; the systemd calendar
expression was parsed by systemd-analyze. The reader tests use a fake
connection, not native PostgreSQL. Native execution, deployed timer
behavior and live collector delivery remain unverified.


### Operations overview workspace

The Overview navigation entry (/#operations-overview) provides a responsive
dark operations dashboard based on tenant-authorized queue, recent incident,
and monitoring APIs. The existing incident workspace remains the default
entrypoint for credential setup. Overview fetches the three read-only APIs
when opened by an authenticated session, with a 15-second cancellation
deadline and a new fetch 60 seconds after completion. Navigating away,
changing authentication scope or selecting a new monitoring source cancels
the old request; results are bound to their source and scope. An absent or
failed API response is displayed as unavailable rather than a zero count.
The three reads are not an atomic database snapshot.

Active incidents and pending approvals are the existing tenant queue counts.
Investigation counts, search, status filtering and affected-target rankings
are limited to the latest 50 incident records, not a full inventory. An
affected target's count is not measured service impact. The selected
investigation links to its recorded evidence; the recovery link opens the
existing simulator review workflow without authorizing any action.
Monitoring observations show their recorded timestamp, completeness and
review status rather than asserting live service health.

The reference dashboard's percentile latency curves, actual error rate,
regional health, 7-day SLO availability, active anomaly inventory, severity,
ownership, global search, notifications and verified model confidence need
separate data contracts and authorization. Unavailable values are explicitly
labeled; no invented trends or operational success claims are rendered.
This is the first connected overview slice, not full implementation of
the reference dashboard.

Local verification: eight Node contract tests, standalone strict TypeScript
checking of the overview data helper against the current API types used by
it, and TSX/CSS syntax parsing. The full React/Vite build and browser checks
require repository dependencies; they have not been executed locally.
Existing frontend CI discovers the new contract tests and the packaged
accessibility script now includes the Overview workspace.


### Incident command center

The incident register pages on the server using the existing tenant,
creation-time, and incident-ID index. Each filtered page is limited to 12
records in the workbench. Next and Previous keep the admission cutoff
from page one. Refresh starts from the latest admissions. Status and
coordination can change as the live incident progresses.

The Incidents workspace includes tenant-wide current incident counts, a bounded
register with target/UUID, status, severity, owner-team and creation-window
filters, and a selected-incident overview, evidence, timeline and recovery view.

- `GET /v1/operations/incidents`: tenant-wide lifecycle counts and up to 50
  matching records; the filter window is based on creation time.
- `GET /v1/operations/incidents/{incident_id}`: scoped evidence-source and
  evidence-target counts, retained trace references, up to 50 operational events,
  current plan metadata and the latest 20 coordination revisions.
- `PUT /v1/operations/incidents/{incident_id}/coordination`: operator-only
  severity, owner-team label, acknowledgement and acknowledgement/resolution
  time targets. Supply the current coordination revision in `If-Match`;
  stale revisions conflict rather than overwriting another operator's changes.
  Closed incidents cannot be edited. This is not an effect authorization.

Apply migration `0061_incident_coordination` using `alembic upgrade head`
before using the new endpoints. Older incidents have unset coordination fields.
The acknowledgement KPI counts active incidents with an explicit recorded
acknowledgement; review acknowledgement is a separate workflow state.
Time targets are operator-defined, measured from incident creation, and are
not contractual SLAs. Verified (24h) counts incidents currently verified
that entered that state within the last 24 hours.

Evidence targets and trace-reference counts are observed records, not verified
service dependencies, deduplicated alert groups, customer impact, or proof of
root cause. Those measurements require additional trusted telemetry and
correlation. No artificial trend or confidence percentages are generated.
Existing simulator-only approval and recovery boundaries are unchanged.

Focused contract checks: `node --experimental-strip-types --test frontend/tests/incidentCommand.test.mjs`
and `python -m pytest -q tests/test_openapi_contract.py`. Native PostgreSQL
migration, full frontend build and browser integration remain separate checks.


### Operational awareness and governance

The existing eleven primary workspaces include read-only tenant-scoped additions:

| Endpoint | Purpose |
| --- | --- |
| `GET /v1/operations/attention` | Groups pending approvals, unassigned incidents and overdue operator-defined targets among up to 50 oldest active incidents. A truncated result is not a complete backlog. |
| `GET /v1/operations/audit` | Retained events, coordination revisions, approval decisions/revocations, evidence access or outcome revisions for a selected 1h/24h/7d window. Pages are scoped to the tenant, category and search and share a fixed end time. Search matches event names, record and incident IDs, and exact actor pseudonyms. Responses contain metadata and allowlisted actor pseudonyms or development credential classes. Raw identities, credentials, reasons and evidence are omitted. |
| `GET /v1/operations/sources` | Enabled tenant monitoring bindings and latest observation under the current approved configuration; no credential, endpoint or configuration digest. |
| `GET /v1/operations/report` | Retained record counts over 1h/24h/7d, including probe/advisory activity and approved monitoring observations. Trace references are a cohort count for incidents created in the window. |
| `GET /v1/operations/runbooks` | Current pinned simulator procedure revision and policy, with mandatory independent approval and verification. No direct execution or rollback claim. |

The attention bell links to the Incidents inbox; audit records link to incident
drawers; Settings discovers approved sources and opens Services; Telemetry and
Investigations expose the activity report; Runbooks links to existing approvals
and Replay Lab. No new migration or recovery authority is introduced.

The attention inbox does not deliver external pages and does not deduplicate
individual telemetry alerts. Reports are not ingestion throughput or accuracy
metrics. Retained audit metadata is not a tamper-evident security/compliance
ledger. Service dependency discovery, change/deployment correlation, on-call
schedules, external notifications, postmortem task management, independent
rollback verification and real-provider production qualification remain open.

Verification: regression cases are in `tests/test_openapi_contract.py` and
`frontend/tests/workspacePaths.test.mjs`. These supplement, not replace, the full
API authorization matrix, PostgreSQL tests, frontend build and packaged browser
suite.
