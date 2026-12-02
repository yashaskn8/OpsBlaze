# V1 Community Acceptance Matrix (`V1-01..V1-08` & `R1..R6`)

Verification status of the V1 Community Release Contract ([docs/V1-RELEASE-CONTRACT.md](../V1-RELEASE-CONTRACT.md)) against branch `main` at commit `fcbab896b66b51957887a153785e3f0775dce5e7`.

## 1. Community Candidate Checks (`verify_community_candidate.py --measure-restart`)

Executed against isolated native PostgreSQL `16.16`, native Temporal dev server, and production Vite bundle (`frontend/dist`), writing `.venv/opsblaze-native/phaseF-v1-community.json` (`artifact_sha256: be28fc1cda932ea82c2324c4ab4bebcb17dc1c6bde164295acf3ed86daf8e33a`):

- **Overall Verdict**: **`PASS`** (`20.779 s` elapsed)
- **All 10 Harness Assertions Passed**:
  1. `migrations`: Alembic head `0061_incident_coordination` (`61` migrations verified via `scripts/check_migrations.py`)
  2. `schema_drift`: Zero schema drift against native PostgreSQL `16.16`
  3. `simulator_conformance`: Simulator adapter conformance verified fail-closed
  4. `liveness`: API `/healthz` liveness verified
  5. `readiness`: API `/readyz` database & worker readiness verified
  6. `built_ui`: Packaged `frontend/dist` served cleanly by FastAPI
  7. `anonymous_refusal`: Unauthenticated requests rejected fail-closed
  8. `reviewer_separation`: Separate reviewer approval enforced (creator cannot approve own mutation)
  9. `durable_simulator_recovery`: Durable restart recovery under bounded burst (`4` accepted `202`, `8` shed `429` at `tenant_active_cap=4`, `admission_p95_ms=266.937 ms`, `durable_backlog_before_restart=4`, **`restart_to_drained_ms=3,290 ms`**, `post_drain_admitted=true`, `post_drain_admission_ms=22.516 ms`)
  10. `verified_postcondition`: Target postcondition verified with **`unexpected_effects = 0`**

## 2. Capability & Release Gate Mapping (`V1-01..V1-08`, `R1..R6`)

| Contract Scope | Verification Status | Measured Local Evidence (`fcbab89`) | Reproduction Command |
|---|---|---|---|
| **V1-01..V1-08 (Core Admission, Durable Workflow, Simulator Execution, Reviewer Separation, Auth, Lineage, Policy, Accessibility UI)** | **`VERIFIED` (Automated Loopback)** | `verify_community_candidate.py` `PASS`; `58/58` PG16 `pg_e2e` tests; `1,558 passed, 0 failed, 7 skipped (POSIX O_NOFOLLOW only)` non-PG tests; `97 passed, 2 deselected` targeted auth/adapter/prereg/cost/policy/SBOM checks; `packaged-accessibility.mjs` `PASS` across 9 viewports & 12 workspaces | `python scripts/verify_community_candidate.py --measure-restart`; `pytest -m pg_e2e`; `node frontend/tests/packaged-accessibility.mjs` |
| **R1–R5 (Migrations, Secrets, Boundaries, SBOM/Release Hygiene, Restart DR)** | **`VERIFIED`** | `61` migrations (`0061_incident_coordination`); `check_secrets.py` `0` findings across `498` paths; `lint-imports` `6 kept, 0 broken`; `depcruise` `0` violations; `ruff --select F,W,B023,ISC004` `0` errors; paired DR `4,844 ms` RTO + worker failover `10.728 s` (`0` duplicates) | `python scripts/check_migrations.py`; `python scripts/check_secrets.py`; `.venv\Scripts\lint-imports.exe` |
| **R6 / `P2-08` Manual Accessibility Spoken-Output Sign-Off** | **`MANUAL PENDING`** | Automated WCAG/DOM checks (`packaged-accessibility.mjs`) `PASS`; live Windows Narrator / screen-reader manual human listening check cannot be certified unattended by CI | Manual operator Narrator session on built UI |
| **Single-Host Production / Enterprise Promotion** | **`EXTERNALLY BLOCKED`** | `single_host_workload: null` in local harness; development auth token is simulator-only; real Enterprise IdP (`G1`), external effect provider (`G2`), multi-host HA (`G3`), independent `G4`, signed E6 (`G5`), and external pentest (`G6`) are outside Community scope | See [`G1_G6_CLOSURE_AND_HANDOFF.md`](G1_G6_CLOSURE_AND_HANDOFF.md) |
