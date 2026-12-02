# Enterprise Production Gates (`G1–G6`) Closure & Operator Handoff

Truthful accounting of software readiness vs external qualification blockers on branch `main` at commit `fcbab896b66b51957887a153785e3f0775dce5e7`. External gates `G1–G6` are **never** self-certified inside the development sandbox and remain strictly **`EXTERNALLY BLOCKED`**.

## 1. G1–G6 Status Matrix

Status vocabulary: `IMPLEMENTED`, `TESTED`, `VERIFIED`, `INCONCLUSIVE`, `EXTERNALLY BLOCKED`.

| Gate | Software Implementation | Local Software Verification (`fcbab89`) | External Release Gate Status | What External Infrastructure / Custody Is Required |
|---|---|---|---|---|
| **G1 — Enterprise IdP & Multi-Tenant Auth** | `IMPLEMENTED` | `TESTED` / `VERIFIED` (`tests/test_oidc_auth.py` + fail-closed anonymous refusal + `vendor-oidc` lazy loading in `frontend/src/auth.ts`) | **`EXTERNALLY BLOCKED`** | Live production OIDC Identity Provider (JWKS rotation, tenant claims binding, revocation SLA); development token must remain disabled outside loopback |
| **G2 — External Action / Effect Provider** | `IMPLEMENTED` | `TESTED` / `VERIFIED` (`tests/test_adapter_conformance.py`, `backend/adapters/qualification.py` fail-closed `O_NOFOLLOW`/non-POSIX checks, simulator conformance `PASS`, `0` unexpected effects) | **`EXTERNALLY BLOCKED`** | Non-simulator external provider sandbox & production credentials, idempotency receipt verification against live third-party APIs, and `O_NOFOLLOW` POSIX host execution for race tests |
| **G3 — Multi-Host HA & Failover** | `IMPLEMENTED` | `TESTED` / `VERIFIED` (Stage 4 paired PG16+Temporal DR `4,844 ms` RTO, `0` lost sentinels, `7` RLS tables; live worker failover `10.728 s` RTO, `0` duplicates; Phase F restart drain `3,290 ms`) | **`EXTERNALLY BLOCKED`** | Multi-AZ PostgreSQL primary/replica failover, Temporal multi-node cluster (`PostgreSQL`/`Cassandra` persistence instead of dev SQLite), and multi-host load balancer chaos testing |
| **G4 — Independent Empirical Efficacy** | `IMPLEMENTED` | `TESTED` / `VERIFIED` (Frozen protocol at `4b33dc8`: `re1-ob` `0.928`, `re1-ss` `0.944`, `re1-tt` `0.784`, 375-case macro `0.8853` vs BARO `0.7147`; 5-fold OOF Platt `ECE 0.01668`) | **`EXTERNALLY BLOCKED`** | Independent third-party custody evaluation (`E4-07`), shadow production traffic comparison, and human clinical/SRE adjudicator scoring outside repo control |
| **G5 — Production Cutover & Signed E6 Rollout** | `IMPLEMENTED` | `TESTED` / `VERIFIED` (`tests/test_release_sbom.py`, `tests/test_policy_drafts.py`, `tests/test_preregistration.py`, `scripts/check_migrations.py` `61/61`, `scripts/check_secrets.py` `0/498`) | **`EXTERNALLY BLOCKED`** | Separate human evaluator, security reviewer, and release owner Ed25519 cryptographic signatures + change-advisory sign-off for E6 promotion |
| **G6 — Penetration Test, Privacy & Manual AT** | `IMPLEMENTED` | `TESTED` / `VERIFIED` (`packaged-accessibility.mjs` `PASS` across 9 viewports/12 workspaces, `ruff`/`lint-imports`/`depcruise` clean, `60/63 = 95.24%` mutant kill rate) | **`EXTERNALLY BLOCKED`** | Independent external penetration test, privacy/DPA sign-off, and manual human screen-reader (`P2-08` Windows Narrator spoken output) acceptance session |

## 2. Operator & Reviewer Verification Handoff Runbook

Run all commands from the repo root (`OpsBlaze/`) on `main`:

1. **Static & Schema Gates**:
   - `.venv\Scripts\python.exe scripts\check_migrations.py`
   - `.venv\Scripts\python.exe scripts\check_secrets.py`
   - `.venv\Scripts\ruff.exe check --select F,W,B023,ISC004 backend tests scripts`
   - `.venv\Scripts\lint-imports.exe`
   - `.\frontend\node_modules\.bin\depcruise.cmd --config frontend\.dependency-cruiser.cjs frontend\src`
2. **Backend Unit, PG16 & Temporal Qualification**:
   - `.venv\Scripts\pytest.exe -q -m "not pg_e2e"` (`1,558 passed, 7 skipped` POSIX-only on Windows)
   - With native PG16 test DB env configured: `.venv\Scripts\pytest.exe -q -m pg_e2e` (`58 passed`)
   - V1 Community E2E (isolated native PG16 + Temporal + built `frontend/dist`): `python scripts/verify_community_candidate.py --measure-restart`
3. **Frontend Build, Unit & Accessibility Layout Freeze**:
   - `npm --prefix frontend run build`
   - `npm --prefix frontend test` (`59` Node unit tests)
   - `node frontend/tests/packaged-accessibility.mjs` (`PASS` across `320px–1920px` and `12` workspaces)
4. **Offline ML & Alert Benchmarks**:
   - `python -m backend.evaluation.rcaeval_blind --dataset re1-ob --strategy sustained_shift --window-mode standard --early-weight 0.80 --early-horizon 30 --persistence 5`
