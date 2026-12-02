# Security & Privacy Review

## 1. Authentication, Authorization & Tenant Isolation
- **Fail-closed API matrix** ([backend/api.py](../../backend/api.py), [backend/auth.py](../../backend/auth.py)): Verified via [tests/test_api_authorization_matrix.py](../../tests/test_api_authorization_matrix.py) and [tests/test_openapi_contract.py](../../tests/test_openapi_contract.py). Every mutating endpoint requires `local_tenant` plus an explicit role (`local_operator`, `local_reviewer`, or `local_security_admin`), except `/v1/security/idp-events` which enforces a separate audience-bound signed IdP JWT.
- **Reviewer/Operator Separation**: Development mode requires separate `OPSBLAZE_LOCAL_TOKEN` and `OPSBLAZE_REVIEW_TOKEN`; production mode enforces distinct OIDC roles, revoked-identity lookups (`RevokedIdentity`), and signed IdP replay fencing (`IdentityProviderEvent`).
- **Workbench Identity & Incident Fencing**: Verified at `9ecdaf4` that tenant/incident switches clear prior scoped state before paint and cancel stale fetches.
- **HTTP Security Headers Repair (`b0984ad`)**: Added `@app.middleware("http") _apply_security_headers` in [backend/api.py](../../backend/api.py) setting `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and `Cache-Control: no-store` on `/v1/` routes without overriding `Cache-Control: no-cache` on `/v1/incidents/{id}/stream`.

## 2. Database Privilege Separation & Privacy Controls
- **`opsblaze_projector` Restricted Role** ([scripts/projector_grants.sql](../../scripts/projector_grants.sql), [tests/test_pg_projector_role.py](../../tests/test_pg_projector_role.py)): Non-superuser, non-owner, no `BYPASSRLS`; column-limited `SELECT` on `incident`, `outcome_revision`, and `evidence`; PostgreSQL RLS denies access to `START_WORKFLOW` outbox rows, source secrets/excerpts, and forged capsules.
- **A3-08 Evidence Redaction, Expiry & Access Audit** ([backend/probes/gateway.py](../../backend/probes/gateway.py), [backend/workers/retention.py](../../backend/workers/retention.py)): `redact_evidence_excerpt` strips Bearer tokens, `sk-...` keys, credential pairs, and PEM private keys before commit; `expires_at` (`30d`) blocks assessment (`EXPIRED_EVIDENCE`), suppresses excerpts before async scrub (`5e7a329`), and scrubs payloads via `expire_evidence_payloads` while preserving forensic SHA-256 history and `EvidenceAccessAudit` trails.

## 3. AI Tool Boundary & Control-Plane Hardening
- **No Arbitrary Execution**: `ALLOWED_PROBES` permits only `simulator.health` and `simulator.version`; `arbitrary_execution_enabled` is fixed to `False`; read-only advisory schemas use `ConfigDict(extra="forbid")` (`ReadOnlyAdvice`).
- **Telemetry Safety** ([backend/telemetry.py](../../backend/telemetry.py)): Exports only allowlisted UUIDs, outbox IDs, and scheduling latency (`record_exception=False`, `set_status_on_exception=False`).

## 4. Supply-Chain, Static Analysis & Residual Findings
- `bandit -q -ll -r backend`: **0 medium/high issues** (4 pre-existing low-severity `B101`/`B105`/`B106` items in local benchmark/preflight/retention modules).
- `scripts/check_secrets.py`: **Checked 288 tracked paths**, 0 findings.
- `npm --prefix frontend audit --omit=dev`: **0 vulnerabilities**.
- CodeQL Python & JS/TS security scans pass in GitHub Actions CI ([45848362323](https://github.com/yashaskn8/OpsBlaze/actions/runs/45848362323)).
- **Residual Risks**: Development shared tokens remain non-production credentials; real external IdP (`G1`), external adapter privacy (`G2`), and penetration/backup purge audits (`G6`) remain `BLOCKED`.
## Community data flows and authorities

```mermaid
flowchart LR
  Operator[Operator and reviewer browsers] --> API[Loopback API and workbench]
  API --> PG[(PostgreSQL)]
  API --> IdP[Configured enterprise identity issuer]
  Dispatcher[Outbox dispatcher] --> PG
  Dispatcher --> Temporal[Temporal service and history store]
  Temporal --> Worker[Investigation and workflow worker]
  Worker --> PG
  Worker --> Advisor[Optional development model provider]
  Worker --> Simulator[Version-fenced simulator]
  Simulator --> PG
  Projector[Restricted experience projector] --> PG
  Monitor[State-age monitor and retention timer] --> PG
  Worker --> Collector[Optional trace collector]
  API --> Collector
  PG --> Restore[Controlled backup and restore]
  Temporal --> Restore
```

| Crossing | Failure or exposure | Trusted control and checklist reference |
|---|---|---|
| Browser to API and issuer | Tenant confusion, stale grants or disclosure through browser content | Server-side role and tenant checks, protected review and CSP. SH-SEC-02, OB-P2-08c, G1. |
| API and dispatcher to durable stores | Duplicate admission, lost start acknowledgement or inconsistent recovery | Atomic outbox, stable workflow identity, paired restore controls. OB-B1-01, OB-B1-08a, G3. |
| Worker to model and simulator | Exposed evidence, malformed tool output or repeated effects | Fixed outbound data, one reserved request, capability gateway, separate review and fenced receipts. AI-ARC-01, AI-GRD-02, G2. |
| Projector, retention and metrics consumers | Cross-tenant reads, old consent or sensitive telemetry | Restricted PostgreSQL role, current consent, evidence expiry and allowlisted fields. SH-DAT-01, SH-OPS-01, G6. |
| Backup operators and external reviewers | Resurrected grants, incomplete restore, unsupported release claims | Post-restore revocation checks and independent release evidence. SH-DAT-02, SH-DAT-03, G3–G6. |


## 5. Stage 4–5 Security Gate Re-Verification (`ab20cdf` -> `2c3a0b7`)

- `bandit -q -r backend -ll`: exit code **`0`** (`0` medium/high issues).
- `scripts/check_secrets.py`: **`Checked 490 tracked paths`**, `0` findings.
- Targeted security, authorization, tenant-isolation, and redteam pytest run: **`294 passed`** (`4` Windows symlink/O_NOFOLLOW privilege exclusions in `tests/test_external_adapter_qualification.py`, which execute natively on Linux CI).
- Critical revocation enforcement ([backend/security/revocation.py](../../backend/security/revocation.py)): **`94.52%` coverage** (`46/47` stmts, `23/26` branches) and **`4 / 4` (100%) killed mutants** verifying self-revocation rejection, reason bounds (`8–256`), IdP replay identity matching, and cascading `APPROVED -> REVOKED` plan/grant transitions.


## Phase D–F Security & Static Verification Update (`6aceec1` -> `fcbab89`)

- **Secrets scan (`scripts/check_secrets.py`)**: Checked `498` tracked paths -> **`0` findings**.
- **External adapter symlink/hardlink qualification (`backend/adapters/qualification.py`)**: Added explicit fail-closed Windows/non-POSIX coverage (`test_non_posix_platform_fails_closed_without_o_nofollow` in [tests/test_external_adapter_qualification.py](../../tests/test_external_adapter_qualification.py)) and scoped 7 POSIX `O_NOFOLLOW`/`O_DIRECTORY` race tests via `_REQUIRES_POSIX_OPEN` so Windows test runs report `45 passed, 7 skipped` with zero weakened security guarantees.
- **Ruff correctness & import boundaries**: `ruff check --select F,W,B023,ISC004 backend tests scripts` -> **`0` errors**; `lint-imports` -> **`6` contracts kept, `0` broken**.
- **External `G1`/`G2`/`G5`/`G6` status**: Preserved strictly **`EXTERNALLY BLOCKED`** (development token remains simulator-only; real IdP, external effect provider, signed E6 rollout, and external pentest remain required outside the repo).
