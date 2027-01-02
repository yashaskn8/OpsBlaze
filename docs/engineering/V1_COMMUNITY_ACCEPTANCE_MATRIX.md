# V1 Community Acceptance Matrix (`V1-01..V1-08` & `R1..R6`)

Verification status against [`docs/V1-RELEASE-CONTRACT.md`](../V1-RELEASE-CONTRACT.md) on branch `main` (pushed CI baseline `775d0b92b29ca5df876df869457f7e1f37e98b72`, [`47289424268`](https://github.com/yashaskn8/OpsBlaze/actions/runs/47289424268): `11/11` jobs `success`, plus fresh native Windows PostgreSQL 16.16 + Temporal + Playwright verification including `0062_route_risk_band_width`, G3 in-flight restore/resume, and dead-letter/SSE/reconciler fixes).

## 1. Community Candidate Checks (`verify_community_candidate.py --measure-restart`)

The current migration graph contains `67` migrations and ends at `0067_projector_evidence_check`. This head enables restricted, scope-bound verification of evidence for experience projection without reading private source columns. The preceding `0066_capacity_accounting` corrects the admission counters introduced in `0065_admission_capacity_buckets`. The earlier `0064_durable_agentic_defense` migration adds persistent investigation, memory, audit-chain, and suspension tables; `0063_a2a_tasks` remains the opt-in interoperability extension. The verification records below describe their original revisions.

- **Local Native PG16.16 + Temporal Run** ([`v1_community_candidate_evidence.json`](v1_community_candidate_evidence.json), `9847edf`):
  - **Result**: **`PASS`** (`22.947 s` elapsed, `artifact_sha256: f710ffeeb91229a825ac5dac58e45f89b3d05f4ed242cd57f35b0489c43ca2a8`).
  - **Burst & Restart Drain**: `12` requests -> `4` accepted `202`, `8` shed `429` (`tenant_active_cap=4`), `admission_p95_ms = 242.776 ms`, `durable_backlog_before_restart = 4`, **`restart_to_drained_ms = 3,717 ms`**, `post_drain_admitted = true` (`18.126 ms`), **`unexpected_effects = 0`**.
- **Linux Clean-Runner CI (`775d0b9`, Run `47289424268`, Job `Clean runner installation and simulator recovery`)**:
  - **Result**: **`PASS`** (`6.823 s` elapsed, `PostgreSQL 16.16`, `artifact_sha256: deef3153c10d3f56de68a5c0fdc2c8ba57349a4034a7c30f96a650e434ecfff4`, `admission_p95_ms = 125.188 ms`, **`restart_to_drained_ms = 835 ms`**, `post_drain_admitted = true` [`8.02 ms`], `unexpected_effects = 0`).

## 2. Capability & Release Matrix (`V1-01..V1-08`, `R1..R6`)

| ID | Scope | Status | Concrete Evidence & Exact Verification Commands |
|---|---|---|---|
| **V1-01** | All 11 workspaces + Replay Lab, navigation, drawer, 320/1280px reflow, states | `VERIFIED` | `node frontend/tests/packaged-accessibility.mjs` (`PASS` across 9 viewports `320x680..1920x1080`, all 12 workspaces, 1280px & 320px stream loss, handoff, drawer escape/back/forward, 55-row pagination, `0` serious/critical axe violations). |
| **V1-02** | Signal intake, deterministic noise reduction & snapshot replay | `VERIFIED` | `59/59` `pg_e2e` tests passed (including `test_pg_monitoring_run.py`); `node --experimental-strip-types --test frontend/tests/*.test.mjs` (`59/59` contract tests); native Prometheus 3.16 + Loki 3.7.11 + OTel 0.166.0 run passed in CI & RepoLens live integration. |
| **V1-03** | Durable incident coordination, restart, quotas, tenant isolation | `VERIFIED` | `verify_community_candidate.py --measure-restart` (`PASS`, `3,717 ms` local Win / `835 ms` Linux CI `47289424268` drain, `4` accepted `202`, `8` shed `429`); `59/59` native PG16 `pg_e2e` passed. |
| **V1-04** | Evidence-backed investigation & fail-closed insufficient evidence | `VERIFIED` | `tests/test_repolens_integration.py` (`PASS`), `scripts/repolens_live_fault_eval.py` (`5/5` opaque live cases, `0` unsupported conclusions); targeted investigation/assessment suites & adaptive intelligence corpus (`PASS`). |
| **V1-05** | Read-only service reliability & trusted dependency mapping | `VERIFIED` | `backend/repolens_monitoring.py` (`classify_edge_provenance` distinguishes `observed`/`configured`/`optional`/`unavailable`); no invented CMDB edges or mutations. |
| **V1-06** | Controlled simulator recovery & independent approval | `VERIFIED` | `verify_community_candidate.py`: creator self-approval refused `403`, separate reviewer `201`, effect `VERIFIED`, target `version=2`, Temporal workflow `VERIFIED`, `unexpected_effects=0`. |
| **V1-07** | Consent-scoped learning, outcome disputes, revocation | `VERIFIED` | Paired PG16 + Temporal restore (`pg_restore_smoke.py` in CI run `47289424268`: `PASS`, `migration_revision = 0062_route_risk_band_width`, `loss_of_verified_sentinels = 0`, `capsule_status = REVOKED`, `capsule_reuse_blocked_after_restore = true`, `experience_revocations_replayed_after_restore = true`). |
| **V1-08** | Operational governance, RBAC, restricted DB roles, secret hygiene | `VERIFIED` | `staging_oidc_qualification.json` (2 PG16-backed production replicas), `check_secrets.py` (`558` paths, `0` findings), `projector_grants.sql` + RLS rollback checks (`0036_projector_outbox_rls`) in PG16. |
| **R1** | Clean build, compile, ruff, lint-imports, bandit, tsc/vite, depcruise, audit | `VERIFIED` | `tsc --noEmit && vite build` (`1.56 s`), `depcruise` (`0` violations across 34 modules), `npm audit --audit-level=high` (`0` vulnerabilities), `lint-imports` (`6/6`), `bandit`, `ruff`, `check_migrations` (`62` migrations; head `0062_route_risk_band_width`), `check_secrets`. |
| **R2** | Backend, frontend, native PG16 migrations & drift checks | `VERIFIED` | `59/59` `pg_e2e` (`0` skips), `1,668` non-integration backend tests passed locally (`0` failures; `7` POSIX-only `O_NOFOLLOW` `E1-WIN` skips run in Linux CI), `59/59` frontend Node tests. |
| **R3** | Packaged browser suite across 11 workspaces & Replay Lab | `VERIFIED` | `node frontend/tests/packaged-accessibility.mjs` and `node frontend/tests/p208-approval-a11y.mjs` (`PASS` on freshly built `frontend/dist`). |
| **R4** | Native PG16 + Temporal candidate exercise | `VERIFIED` | CI artifact `candidate-install-evidence.json` (`775d0b9`, Run `47289424268`: `PASS`, `6.823 s`, `835 ms` drain) & local [`v1_community_candidate_evidence.json`](v1_community_candidate_evidence.json) (`PASS`, `22.947 s`). |
| **R5** | Security, retention, release & restore gates | `VERIFIED` | `pg_restore_smoke.py` (`PASS`, RPO upper bound `935 ms`, RTO `1,139 ms` in CI `47289424268`) + local G3 paired restore (`rto_ms = 2,641.0 ms`, `inflight_workflow_resumed_and_verified = true`); `G1–G6` recorded separately below and kept `BLOCKED`. |
| **R6 / P2-08** | Named evidence & manual spoken-output screen-reader sign-off | **`MANUAL PENDING`** | All software gates (`R1–R5`, `V1-01..V1-08`) `VERIFIED`; `P2-08` requires human accessibility reviewer listening test ([`P2_08_SCREEN_READER_PACKET.md`](acceptance-packets/P2_08_SCREEN_READER_PACKET.md)). |

> [!NOTE]
> Community simulator qualification is strictly separate from Enterprise `G1–G6` production authorization. All external `G1–G6` gates remain **`BLOCKED`** on [`yashaskn8/OpsBlaze#1`](https://github.com/yashaskn8/OpsBlaze/issues/1).
