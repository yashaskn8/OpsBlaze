# Verification & Test Evidence Ledger

## TITAN-20 v2.0 working-tree evidence

The Community candidate started from `c88065af312e2d2ea52150e6b47e1e69c9baaed8`. Local verification ran 791 Windows-compatible backend tests plus a targeted run of 11 profile and ledger tests, including the launcher checks introduced after full-suite collection. Combined coverage was 78.97% across 8,368 statements and 2,670 branch opportunities. The nine documented POSIX-only cases remained in Linux CI.

Native Windows PostgreSQL 16.16 passed 41 integration cases, the no-drift check, restricted grants, the restore sentinel and downgrade. Temporal passed 12 separate native integration and replay cases. The PostgreSQL run retained a pre-existing asyncpg cancellation-cleanup warning. The frontend passed 17 contract tests and the production build. Isolated Playwright MCP verified keyboard navigation and rejection at 390 px. Spoken output remains pending.

The profile tests reject Enterprise selection, unknown profiles, a missing frontend build and a public host argument. They exercise the existing authorization route through the same-origin launcher. The generated requirement report preserves all 176 atomic IDs, records C1–C6 separately and derives applicability and acceptance totals from the ledger. Actionlint, Ruff, Bandit, Import Linter, Dependency Cruiser and the native service source check passed.

All counts below come directly from executed runs on the local repository (`main` at `7c2d567` / `b0984ad`).

## 1. Executed Test Suites

| Check / Suite | Exact Command | Result | Notes / Exclusions |
|---|---|---|---|
| **OpenAPI, Security Headers & Auth Matrix** | `.venv\Scripts\python.exe -m pytest -q tests/test_openapi_contract.py tests/test_b2_reservation_invariants.py tests/test_api_contract.py tests/test_api_authorization_matrix.py tests/test_simulator_effects.py tests/test_adapter_conformance.py tests/test_events_sse.py` | **`73 passed in 15.58s`** | Added 7 new contract & B2 stateful property tests (`b0984ad`) |
| **Native PostgreSQL 16 Integration (`pg_e2e`)** | `pg16_omega_drill.py` running `pytest -q -m "integration and pg_e2e" tests/test_pg_projector_role.py tests/test_pg_redrive_concurrency.py tests/test_pg_two_worker_failover.py tests/test_pg_restore_sentinel.py` | **`3 passed, 17 deselected in 5.66s`** | Full Windows/CI PG suites also run in Linux CI (`45848362323` passed all 10 jobs) |
| **Native Temporal Integration & Replay** | `.venv\Scripts\python.exe -m pytest -q -m "integration or not integration" tests/test_temporal_history_replay.py tests/test_temporal_worker_restart.py tests/test_temporal_dispatch_recovery.py tests/test_temporal_signal_idempotency.py tests/test_temporal_workflow.py` | **`9 passed in 12.14s`** | Includes pinned source replay & worker restart across phases |
| **Windows Full Non-Integration Backend Suite** | `.venv\Scripts\python.exe -m pytest -q` (at `b0984ad`) | **`770 passed, 49 deselected in 119.73s`** | Deselected default `integration` marker + 9 POSIX symlink/hardlink `windows_only_exclusions` |
| **Frontend Node Contract Tests** | `node --test frontend/tests/*.test.mjs` | **`17 passed, 0 failed`** | Stubbed `fetch` HTTP & SSE parser/paging/diagnostics invariants |
| **Frontend Production Build** | `npm --prefix frontend run build` (`tsc --noEmit && vite build`) | **PASS** | `37` modules transformed, `dist/assets/index-DlHWJ9j4.js` `339.42 kB` |
| **Migrations & Secrets** | `.venv\Scripts\python.exe scripts/check_migrations.py` & `scripts/check_secrets.py` | **PASS** | `54 migrations; head: 0054_evidence_lifecycle`; `Checked 288 tracked paths` |
| **Architecture & Static Gates** | `lint-imports.exe`, `depcruise`, `ruff check backend tests --select F,W,B023,ISC004`, `bandit -q -ll -r backend`, `npm --prefix frontend audit --omit=dev` | **PASS** | `6 kept, 0 broken`; `0` depcruise violations; `0` Bandit medium/high; `0` npm vulns |

## 2. Unavailable Optional Tools (`BLOCKED` in Current `.venv`)

| Check | Status | Reason & Substituted Coverage |
|---|---|---|
| **Hypothesis CLI / library** | `BLOCKED` | `hypothesis` is not installed in locked `.venv`. Deterministic randomized state-machine tests (`random.Random(2027)`, 120 transitions) in `tests/test_b2_reservation_invariants.py` cover stateful fencing, renewal, release, expiry, and `apply`. |
| **Schemathesis CLI** | `BLOCKED` | `schemathesis` is not installed in locked `.venv`. OpenAPI 3.x validation, unauthenticated refusal, and response header contracts run in `tests/test_openapi_contract.py` + `tests/test_api_authorization_matrix.py`. |
| **9 Windows-excluded Linux tests** | `BLOCKED` (Windows) / `VERIFIED` (Linux CI) | POSIX symlink/hardlink qualification & oversize archive checks in `tests/test_external_adapter_qualification.py` (8) and `tests/test_replay_archive.py` (1) run in Linux GitHub Actions CI (`45848362323`, `45821688845`). |
| **Manual screen-reader AT (`P2-08`)** | `BLOCKED` | Automated Playwright keyboard/focus/ARIA checks passed; manual Windows Narrator spoken-output acceptance is deferred to UI redesign ([README.md](../../README.md)). |


## 3. Stages 2–5 Verification Summary (`b599185` -> `2c3a0b7`)

| Check / Suite | Scope | Result | Reference |
|---|---|---|---|
| **Full Non-PG Pytest + Branch Coverage (`2c3a0b7`)** | `pytest -q -m "not pg_e2e" -k "not symlink and not hardlink" --cov=backend --cov-branch` | **`1,562 passed`**, `62` deselected, `5` documented Windows `O_NOFOLLOW` failures (`test_external_adapter_qualification.py`); **`79.77%` combined (`82.68%` stmts, `71.25%` br)** | [`MUTATION_AND_COVERAGE_REPORT.md`](MUTATION_AND_COVERAGE_REPORT.md) |
| **Native PostgreSQL 16 Full Suite (`541e14c`)** | Ephemeral PG16 + `opsblaze_projector` + `opsblaze_monitor_ci` + RLS (`-m pg_e2e`) | **`58 passed, 0 failed` in `58.40 s`** | [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml) |
| **Native Temporal Integration & Replay** | `-m "integration and not pg_e2e"` | **`15 passed, 0 failed` in `24.51 s`** | — |
| **Targeted Mutation Testing (`2c3a0b7`)** | 24 semantic mutants across `services`, `outbox`, `revocation`, `ml_quality`, `alert_triage`, `telemetry_benchmark` | **`24 / 24 killed (100.00%)`** | [`MUTATION_AND_COVERAGE_REPORT.md`](MUTATION_AND_COVERAGE_REPORT.md) |
| **RCAEval Blind `re1-ob` (`b599185`)** | 125 `online-boutique` cases (`sustained_shift`, `standard` window) | **Service AC@1 `0.928`**, AC@3 `0.952`, AC@5 **`1.000`**, MRR **`0.9493`** | [`RCA_BENCHMARK_REPORT.md`](RCA_BENCHMARK_REPORT.md) |
| **Frontend Build, Contract & Packaged A11y** | `node --test`, `vite build`, `depcruise`, `packaged-accessibility.mjs` | **`59 / 59` pass**, app chunk `186.62 kB`, `0` depcruise violations, **PASS** `320–1920 px` (`0` axe violations) | [`FRONTEND_PERFORMANCE_REPORT.md`](FRONTEND_PERFORMANCE_REPORT.md) |
| **Architecture & Static Hygiene** | `check_migrations`, `check_secrets`, `lint-imports`, `ruff` | `61` migrations, `490` paths `0` secrets, `6 kept / 0 broken`, `0` Ruff correctness errors (`519` style items) | [`OPTIMIZATION_LEDGER.json`](OPTIMIZATION_LEDGER.json) |


## Phase A–F Consolidated Test & Verification Evidence (`4b33dc8` -> `fcbab89`)

- **Non-PG Python backend & evaluation suite**: **`1,558 passed, 0 failed, 7 skipped`** (7 POSIX-only `O_NOFOLLOW`/`O_DIRECTORY` tests in `tests/test_external_adapter_qualification.py`; fail-closed non-POSIX path explicitly tested).
- **Native PostgreSQL 16 `pg_e2e` suite**: **`58 passed, 0 failed`**.
- **Schema migrations (`scripts/check_migrations.py`)**: **`61` migrations verified; head `0061_incident_coordination`**.
- **V1 Security/Auth/Policy/SBOM targeted checks**: `97 passed, 2 deselected` (`tests/test_oidc_auth.py`, `tests/test_adapter_conformance.py`, `tests/test_preregistration.py`, `tests/test_recovery_cost.py`, `tests/test_policy_drafts.py`, `tests/test_release_sbom.py`).
- **V1 Community Candidate E2E (`scripts/verify_community_candidate.py --measure-restart`, PG `16.16` + Temporal + `frontend/dist`)**: **`PASS`** (`20.779 s`, `restart_to_drained_ms: 3,290 ms`, `unexpected_effects: 0`).
- **Frontend**: `59 passed, 0 failed` Node unit tests; `depcruise` `0` violations; `node frontend/tests/packaged-accessibility.mjs` **`PASS`** across `9` viewports and `12` workspaces.
- **Architectural & static checks**: `lint-imports` **`6 kept, 0 broken`**; `ruff check --select F,W,B023,ISC004` **`0` issues**; `check_secrets.py` **`0` findings across `498` paths**.


## Campaign Steps 1–7 Final Verification Snapshot (`752d58cb`)

- **Full Non-PG Backend Suite (`python -m pytest -q -o "addopts=" -m "not pg_e2e"`)**: **`1,624 passed, 7 skipped, 59 deselected in 320.90s`** (`0` failures; `7` skipped are documented POSIX `O_NOFOLLOW`/`O_DIRECTORY` tests on Windows `nt`, covered on Linux CI).
- **Full Native PG16 Integration Suite (`-m pg_e2e`)**: **`59 passed, 1,631 deselected in 60.23s`** (`0` failures; `alembic upgrade head` + `alembic check` zero drift).
- **Merged Coverage (`phase5-coverage.json`)**: **`91.85%` statements** (`12,617 / 13,737`), **`85.10%` branches** (`4,010 / 4,712`), **`90.12%` combined**.
- **Mutation Testing (`phase5-mutations.json`)**: **`81 / 81` (`100.00%`) KILLED** across `25` backend files (`0` survived, `0` invalid, `0` timeouts).
- **V1 Community Candidate (`752d58cb`, PG `16.16` + Temporal + `frontend/dist`)**: **`PASS`** (`20.411 s`, `restart_to_drained_ms: 3,475 ms`, `unexpected_effects: 0`).
- **Frontend Gates**: `node --test frontend/tests/*.test.mjs` **`59 passed, 0 failed`**; `depcruise` **`0` violations** (`34` modules, `79` deps); `node frontend/tests/packaged-accessibility.mjs` **`PASS`** (`9` viewports, `12` workspaces, `0` serious/critical axe violations); Playwright Chromium median initial JS transfer **`121,821 B`** (`<= 300 KiB` budget).
- **Static & Security Gates**: `check_migrations.py` (`61` migrations, head `0061_incident_coordination`), `check_secrets.py` (`0` findings across `511` tracked paths), `compileall -q backend` clean, `ruff check --select F,W,B023,ISC004 backend tests scripts` **`0` issues**, `bandit -q -ll -r backend` **`0` findings**, `lint-imports` **`6 kept, 0 broken`**.
- **External Issue #1 Boundary**: `G1–G6`, `P2-08`, and `E4-07` remain **`OPEN` / `EXTERNALLY BLOCKED`**.
