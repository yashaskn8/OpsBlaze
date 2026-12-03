# Mutation Testing, Branch Coverage & Code Quality Report

## 1. Branch Coverage Progression (`pytest-cov --cov-branch`)

| Run Scope | Tests Passed | Statements | Branches | Combined Coverage | Artifact |
|---|---:|---:|---:|---:|---|
| Stage 1 Baseline (`-m "not integration" -k "not symlink and not hardlink"`) | 1,527 (`5` Windows `O_NOFOLLOW` fail) | `10,609 / 13,006` (`81.57%`) | `3,064 / 4,384` (`69.89%`) | `78.63%` | `.venv/opsblaze-native/baseline-coverage.json` |
| **Stage 5 Full Non-PG (`-m "not pg_e2e" -k "not symlink and not hardlink"`)** | **1,562** (`5` Windows `O_NOFOLLOW` fail) | **`10,977 / 13,277` (`82.68%`)** | **`3,225 / 4,526` (`71.25%`)** | **`79.77%`** | `.venv/opsblaze-native/stage5-full-coverage.json` |

### Critical-Path Module Coverage (`Stage 5 Full Run`)

| Module | Statements | Branches | Combined Coverage |
|---|---:|---:|---:|
| `backend/operations.py` | `77 / 77` | `10 / 10` | **100.00%** |
| `backend/evaluation/ml_quality.py` | `80 / 81` | `31 / 32` | **98.23%** |
| `backend/workers/dispatcher.py` | `116 / 120` | `25 / 28` | **95.27%** |
| `backend/workers/outbox.py` | `57 / 59` | `18 / 20` | **94.94%** |
| `backend/security/revocation.py` | `46 / 47` | `23 / 26` | **94.52%** |
| `backend/workers/lineage_rebuild.py` | `25 / 26` | `7 / 8` | **94.12%** |
| `backend/plans.py` | `140 / 152` | `60 / 68` | **90.91%** |
| `backend/evaluation/telemetry_benchmark.py` | `152 / 164` | `58 / 68` | **90.52%** |
| `backend/services.py` | `104 / 113` | `30 / 38` | **88.74%** |
| `backend/workflows/incident.py` | `54 / 62` | `13 / 16` | **85.90%** |

> Remaining uncovered lines in `outbox.py` (`line 68` `projector_intent_ready`), `revocation.py` (`line 23` `pg_advisory_xact_lock`), and `services.py` (PostgreSQL `advisory_lock`) execute specifically inside the **58 / 58 passing `pg_e2e` PostgreSQL 16 integration suite**.

## 2. Targeted Mutation Testing (`24 / 24 = 100.00% Killed`)

Executed 24 single-point semantic mutations in isolated `try/finally` restoration passes (`scratch/mutation_check.py`):

| Module | Mutants Injected | Killed | Survived | Key Invariants Verified |
|---|---:|---:|---:|---|
| `backend/services.py` | 5 | **5** | 0 | Positive quota floor, atomic `accepted < limit`, global/tenant active capacity `>=`, idempotency conflict check |
| `backend/workers/outbox.py` | 4 | **4** | 0 | Valid domain guard, batch limit `[1..20]`, fenced `attempt == claim[5]`, exact `rowcount == 1` ACK |
| `backend/security/revocation.py` | 4 | **4** | 0 | Non-self revocation, reason length `8..256`, `APPROVED` plan cascade, `REVOKED` grant transition |
| `backend/evaluation/ml_quality.py` | 4 | **4** | 0 | Binary `{0,1}` label check, probability `[0,1]` bounds, `abs(gap)` in ECE, normalized Brier average |
| `backend/alert_triage.py` | 4 | **4** | 0 | 100% `critical` recall, `slo_burn` escalation, `min_pending_seconds` guard, noise-reduction ratio |
| `backend/evaluation/telemetry_benchmark.py` | 3 | **3** | 0 | Minimum `pre` series length (`>= 3`), earliness tie-breaker weighting, positive `early_horizon` guard |
| **Total** | **24** | **24** | **0** | **100.00% Kill Rate** |

## 3. Safe Ruff Style Cleanup

- Correctness rules (`--select F,W,B023,ISC004`): **0 errors** before and after cleanup.
- Total style backlog (`--statistics`): reduced from **`1,073` down to `519` (-51.6%)** by auto-fixing `I001`, `UP017`, `UP012`, `C413`, `PLR0402`, `SIM114`, `RET501`, `PLR1711`, and unused imports cleanly without altering semantics or workflow determinism.


## Phase D Branch Coverage, 64-Mutant Campaign & Windows POSIX Hygiene (`6aceec1`)

### 1. Merged Test Suite & Statement/Branch Coverage (`phaseD-coverage-before.json` -> `phaseD-coverage.json`)
- **Non-PG pytest suite**: **`1,558 passed, 0 failed, 7 skipped`** (`_REQUIRES_POSIX_OPEN` skips 7 POSIX-only `O_NOFOLLOW` / `O_DIRECTORY` symlink/hardlink race tests on Windows `nt`, while `test_non_posix_platform_fails_closed_without_o_nofollow` verifies fail-closed rejection on non-POSIX hosts; `test_replay_archive.py` retains regular-file + oversized-history verification with symlink privilege fallback).
- **Native PG16 `pg_e2e` suite**: **`58 passed, 0 failed`**.
- **Global coverage growth**:
  - Statements: `84.55%` (`11,379 / 13,458`) -> **`85.83%`** (`11,551 / 13,458`)
  - Branches: `73.54%` (`3,386 / 4,604`) -> **`75.17%`** (`3,461 / 4,604`)
  - Combined line+branch: `81.75%` -> **`83.11%`**

### 2. Critical-Module Coverage (`phaseD-coverage.json`)
- `backend/routing/decision.py`: **`100.00%` stmts** (`97/97`), **`100.00%` branches** (`28/28`)
- `backend/investigator/baseline.py`: **`100.00%` stmts** (`149/149`), **`93.18%` branches** (`41/44`), `98.45%` combined
- `backend/workers/dispatcher.py`: **`100.00%` stmts** (`125/125`), **`92.86%` branches** (`26/28`), `98.69%` combined
- `backend/security/revocation.py`: **`100.00%` stmts** (`47/47`), **`92.31%` branches** (`24/26`), `97.26%` combined
- `backend/lineage_projection.py`: **`96.97%` stmts** (`128/132`), **`93.75%` branches** (`60/64`), `95.92%` combined
- `backend/evaluation/ml_quality.py`: **`96.15%` stmts** (`225/234`), **`89.58%` branches** (`86/96`), `94.24%` combined
- `backend/investigator/abstain.py`: **`93.82%` stmts** (`167/178`), **`89.53%` branches** (`77/86`), `92.42%` combined
- `backend/services.py`: **`93.91%` stmts** (`108/115`), **`87.50%` branches** (`35/40`), `92.26%` combined
- `backend/evaluation/telemetry_benchmark.py`: **`92.68%` stmts** (`152/164`), **`85.29%` branches** (`58/68`), `90.52%` combined
- `backend/probes/gateway.py`: **`92.36%` stmts** (`254/275`), **`85.34%` branches** (`99/116`), `90.28%` combined
- `backend/alert_triage.py`: **`88.54%` stmts** (`286/323`), **`74.38%` branches** (`119/160`), `83.85%` combined

### 3. Broadened 64-Mutant Campaign (`phaseD-mutations.json`)
- **Scope**: `64` semantic mutants across `14` modules (`63` valid single-site mutants + `1` multi-match invalid mutant `#6` in `backend/services.py`).
- **Result**: **`60 / 63` valid mutants killed (`95.24%`)**.
- **Surviving 3 mutants (transparently recorded)**:
  - `#18` (`backend/probes/gateway.py`): `simulator.health max_calls_per_incident: 2 -> 99`
  - `#20` (`backend/probes/gateway.py`): `FRESHNESS_WINDOW = timedelta(minutes=5) -> timedelta(days=30)`
  - `#23` (`backend/effects/gateway.py`): `or receipt.expected_version != permit.expected_version -> and ...` (shadowed in unit suite because `permit_digest` also changes when target version changes).


## Step 5 Branch Coverage Closure & 81-Mutant Campaign (`06acb0b`)

- **Coverage Profiler Root-Cause Fix ([`pyproject.toml`](../../pyproject.toml))**: Configured `[tool.coverage.run]` with `branch = true` and `concurrency = ["greenlet", "thread"]` so SQLAlchemy `greenlet_spawn` async frames and FastAPI `TestClient` worker threads retain accurate coverage attribution.
- **Merged Statement & Branch Coverage (`phase5-coverage.json`)**:
  - **Statements**: **`91.85%`** (`12,617 / 13,737`, target `>= 90%`)
  - **Branches**: **`85.10%`** (`4,010 / 4,712`, target `>= 85%`)
  - **Combined**: **`90.12%`**
- **Expanded Mutation Testing Campaign (`phase5-mutations.json`)**:
  - **Scope**: **`81` semantic mutants across `25` backend files** (covering `services`, `routing`, `abstain`, `probes`, `effects`, `policy`, `auth`, `lineage`, `alert_triage`, `ml_quality`, `ml_triage`, `outbox`, `dispatcher`, `reconciler`, `revocation`, `qualification`, `plans`, `telemetry`, `shadow_ml`, `kubernetes_inventory`, `prometheus_alerts`, `benchmark_runner`, `telemetry_benchmark`, `operational_governance`, `incident_coordination`).
  - **Outcome**: **`81 / 81` (`100.00%`) KILLED**, `survived = 0`, `invalid = 0`, `timeout = 0` — closing all 3 prior Step-D survivors (`#18`, `#20`, `#23`) plus fixing `#6` via `tests/test_mutant_kills.py`.
