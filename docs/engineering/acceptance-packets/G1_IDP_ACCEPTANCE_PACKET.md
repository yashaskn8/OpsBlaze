# G1 Independent Acceptance Packet — Identity-Provider Integration and Governance

- **Gate ID**: `G1` ([`docs/production-acceptance-gates.md`](../../production-acceptance-gates.md)) | **Tracker**: [`yashaskn8/OpsBlaze#1`](https://github.com/yashaskn8/OpsBlaze/issues/1)
- **Current Acceptance Disposition**: **`BLOCKED`** (Engineering Status: `IMPLEMENTED` / `TESTED` in local & ephemeral staging)
- **Independent Owners Required**: Identity Administrator + Independent Security Reviewer

## 1. Local & Ephemeral Staging Engineering Evidence Verified
- **Code & Configuration**: [`backend/auth.py`](../../../backend/auth.py), [`backend/security/jwks.py`](../../../backend/security/jwks.py), [`backend/security/idp_events.py`](../../../backend/security/idp_events.py), [`backend/security/revocation.py`](../../../backend/security/revocation.py), [`backend/security/provider_preflight.py`](../../../backend/security/provider_preflight.py), [`frontend/src/auth.ts`](../../../frontend/src/auth.ts).
- **Standalone Open-Source HTTPS `oidc-provider@9.16.0` + Playwright Chromium Browser PKCE + PG16 Two-Replica Run** ([`g1_standalone_idp_evidence.json`](../g1_standalone_idp_evidence.json), [`g1_oidc_provider_server.mjs`](../../../scripts/g1_oidc_provider_server.mjs), [`oidc-browser-qualification.mjs`](../../../frontend/tests/oidc-browser-qualification.mjs)):
  - Real Chromium browser interactive OIDC Authorization Code + `S256` PKCE flow (`window.location` scrubbed of `code`) against standalone `oidc-provider@9.16.0` + OIDC-configured `frontend/dist` build (`operator` RS256 Bearer `kid-staging-1`).
  - Cross-replica enforcement against two `uvicorn` replicas backed by native PG16 (`replica1_admit_status=202`, `replica2_cross_tenant_status=403`, `replica2_viewer_mutation_status=403`), live RS256 JWKS rotation (`kid-staging-1` -> `kid-staging-2`, `replica2_rotated_kid2_status=200`), wrong-audience IdP event refusal (`401`), signed IdP revocation on Replica 1 (`202`), `jti` replay conflict (`409`), immediate post-revocation rejection on Replica 1 & Replica 2 (`403`), and active SSE stream close on Replica 2 (`revoked_sse_stream_closed_replica2=true`). Remains `BLOCKED` pending real enterprise/external IdP & independent human sign-off.
- **Ephemeral HTTPS OIDC + Native PG16 Two-Replica Run** ([`staging_oidc_qualification.json`](../staging_oidc_qualification.json)):
  - `provider_preflight_status = PROVIDER_METADATA_VALID` (strict HTTPS origin matching + `S256` PKCE + `RS256` + RSA `>= 2048` bit keys; `OPSBLAZE_OIDC_CA_FILE` pinned CA verification).
  - Real Authorization Code + `S256` PKCE exchange (bad `code_verifier` refused `400`).
  - Two independent API replicas (`OPSBLAZE_ENVIRONMENT=production`) backed by PG16 enforced: `admit_status_replica1=202`, `cross_tenant_refused_status_replica2=403`, `viewer_mutation_refused_status_replica2=403`, `expired_token_refused_status=401`, live JWKS `kid-staging-2` key rotation (`200`), wrong-audience IdP event refusal (`401`), signed IdP revocation (`aud=opsblaze-security-events`, `202`), `jti` conflict refusal (`409`), cross-replica rejection after revocation (`403` on R1 & R2), non-security-admin revoke refusal (`403`), and security-admin self-revoke refusal (`403`).

## 2. Required External Actions Before G1 Can Leave `BLOCKED`
1. Provision a real, authorized enterprise/staging OIDC Identity Provider with pinned HTTPS issuer & JWKS URI, separate `OPSBLAZE_OIDC_AUDIENCE` (`api`) and `OPSBLAZE_IDP_EVENT_AUDIENCE` (`security-events`), and `S256` PKCE SPA client.
2. Execute credential-free `python -m backend.security.provider_preflight` against the live staging IdP.
3. Have human test operators/reviewers execute interactive browser login, PKCE redirect/callback, creator != reviewer enforcement, live key rotation, role withdrawal, stale approval rejection, and signed IdP revocation propagation across API replicas.
4. Independent Identity Administrator and Security Reviewer record redacted audit evidence, key rotation dates, and sign-off on [`yashaskn8/OpsBlaze#1`](https://github.com/yashaskn8/OpsBlaze/issues/1) (never committing tokens, subjects, or private keys).
