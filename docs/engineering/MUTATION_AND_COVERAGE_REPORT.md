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
