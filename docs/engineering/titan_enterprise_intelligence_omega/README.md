# OpsBlaze — Operation Titan Enterprise Intelligence Omega

Starting commit: `f4ac0673d413c8d11e28a4d130fd3f8b5f04e075` (`main == origin/main`).
Execution mode: **single primary agent only (no subagents, no delegation)**, Windows-native PowerShell 5.1, Python 3.12 (`.venv`), pinned BLAS (`OPENBLAS_NUM_THREADS=1`, `OMP_NUM_THREADS=1`, `MKL_NUM_THREADS=1`), CPU-only. Internally reproduced on a shared Windows host (not externally independent).

All safety defaults remain intact: `auto_execute=False`, `promotion_eligible=False`, `default_scm_mode="off"`, `real_world_effect_authorized=False`. `frontend/` has **zero modifications** (`git diff f4ac0673d413c8d11e28a4d130fd3f8b5f04e075 -- frontend/` is empty). `origin/ui-redesign` (`7aca2e762d96018ea5f76a3590f5ea2234b7be10`) and all 5 historical worktrees remain untouched.

## 1. Reproduced Defects & Production Backend Modifications

1. **Tiered runtime end-to-end deadlines, lifecycle, and grounded Tier 3 attestation ([`backend/investigator/tiered_runtime.py`](../../../backend/investigator/tiered_runtime.py)):**
   - Prior pool started `deadline` *after* lock acquisition and worker spawning, accepted bare formatted Tier 3 attestation strings without trust/digest verification, and lacked spawn-failure fallback, response size cap, prewarming, and `process_local` budget disclosure.
   - Now starts `deadline = time.monotonic() + timeout_s` **before** `_acquire` lock wait, spawn, IPC send, compute, recv, and cleanup, reporting `queue_wait_ms`, `spawn_ms`, `compute_ms`, `cleanup_ms`, and `total_caller_ms` separately. Adds `prewarm_tier2_pool()`, `OPSBLAZE_TIER2_MAX_WORKERS` (clamped `[1, 4]`, `scope="process_local"`), `MAX_SHADOW_RESPONSE_BYTES = 512 KiB`, `FALLBACK_SPAWN_FAILED`, and grounded Tier 3 attestation (`trusted_verifiers` registry, `schema_version="tier3-attestation-v1"`, `tenant_id` match, non-expired UTC `expires_at`, recomputed canonical SHA-256 of `evidence_payload`). Still returns `ELIGIBLE_FOR_OFFLINE_RESEARCH_ONLY` (`promotion_eligible=False`).
2. **PostgreSQL admission lock hold-time & lock-free replay ([`backend/services.py`](../../../backend/services.py)):**
   - Profiling `c=32` showed `pg_advisory_xact_lock(817263)` waited `21,770 ms` cumulative across 64 calls (`p50=341.95 ms`) while individual statements took only `1.3–5.1 ms`.
   - Added a fast **lock-free idempotency replay lookup** before contending on the global lock, and fused existing-check + active counts + quota upsert + incident insert into **one Core CTE** (`_PG_ADMIT_CHECK_AND_INCIDENT_SQL`), cutting lock hold time in half while **preserving** the advisory lock, cross-process capacity guarantees, idempotency, rate limits, and transaction atomicity.
3. **Recovery lab StaticPool race reproduced & fixed ([`scripts/titan_ascension_recovery_lab.py`](../../../scripts/titan_ascension_recovery_lab.py), [`scripts/titan_hardening_recovery_lab.py`](../../../scripts/titan_hardening_recovery_lab.py)):**
   - Under `asyncio.gather`, `:memory:` SQLite `StaticPool` shared one DBAPI connection across concurrent `AsyncSession`s, allowing one coroutine's rollback to wipe the other's uncommitted `EffectReceipt` (`EffectConflict: existing rows=[]`). Switched labs to temporary **file-backed WAL SQLite** databases so concurrent sessions have independent transactions matching PostgreSQL semantics.

## 2. P0 — Matched Throughput & Latency (3-Rep Mean ± Std)

Single-machine Windows-native loopback PG16 + in-process ASGI (`pool_size=20, overflow=0`, 3 matched reps). Artifact: [`load_lab_omega.json`](load_lab_omega.json).

| Workload | Ascension (`a384cff`) | Hardening (`f4ac067`) | Omega (3-Rep Mean ± Std) | Delta vs Ascension |
|---|---:|---:|---:|---:|
| `POST /v1/incidents` (`c=1`) | `72.67 rps` (p95 `12.78 ms`) | `125.79 rps` (`7.82 ms`) | **`137.61 ± 15.99 rps`** (p95 `8.09 ± 1.87 ms`) | **`1.89×` rps, `-36.7%` p95** |
| `POST /v1/incidents` (`c=8`) | `66.25 rps` (p95 `317.79 ms`) | `114.69 rps` (`160.74 ms`) | **`137.31 ± 4.29 rps`** (p95 `158.87 ± 11.19 ms`) | **`2.07×` rps, `-50.0%` p95** |
| `POST /v1/incidents` (`c=32`) | `41.34 rps` (p95 `1106.81 ms`) | `68.28 rps` (`739.13 ms`) | **`85.48 ± 12.58 rps`** (p95 **`626.68 ± 113.68 ms`**) | **`2.07×` rps, `-43.4%` p95** |
| `POST /v1/incidents` (`c=64`, total) | `69.10 rps` (p95 `1465.90 ms`) | `117.23 rps` (`825.23 ms`) | **`143.07 ± 14.64 rps`** (`96× 202 + 32× 503`) | **`2.07×` rps, `-51.9%` p95** |
| `POST /v1/incidents` idem burst (`c=32`) | `79.18 rps` (p95 `618.20 ms`) | `92.76 rps` (`544.47 ms`) | **`156.15 ± 7.03 rps`** (p95 `391.51 ± 20.47 ms`) | **`1.97×` rps, `-36.7%` p95** |
| `GET /v1/incidents/{id}` (`c=16`) | `361.62 rps` | `385.78 rps` | **`429.64 ± 36.15 rps`** (p95 `55.08 ± 24.33 ms`) | **`+18.8%` rps** |
| Outbox 4-worker drain | `510.11 eps` | `521.24 eps` | **`608.13 ± 46.60 eps`** (`0` dup, `0` lost) | **`+19.2%` eps** |

**Both P0 scalability targets met vs Ascension baseline (`≥2×` write throughput at `c=32` AND `≥40%` write P95 reduction)** while retaining `pg_advisory_xact_lock(817263)` and exact `MAX_CONCURRENT_BODY_READS=32` backpressure.

## 3. P0 — Multimodal Enterprise Root-Cause Intelligence

All evaluations use exact hypergeometric tie-aware combinatorics and issue **`0` unsupported causal certifications**.

### A. Nezha selective streaming multimodal (**606 minute files, ~2.58 GB streamed, 0 B raw disk**)
Script: [`titan_omega_nezha_multimodal.py`](../../../scripts/titan_omega_nezha_multimodal.py), artifact: [`nezha_multimodal_results.json`](nezha_multimodal_results.json).
*Exposure note:* Metrics were previously evaluated in Hardening; trace and log minutes are newly streamed here (`EXPOSED_METRICS_PRIOR_FRESH_TRACES_LOGS`).

| System | `metrics_only` (Hardening base) | `traces_only` | `logs_only` | `multimodal_fused` |
|---|---:|---:|---:|---:|
| **Overall (`n=101`)** | `18.51` (`18.3%`, MRR `0.3127`) | `27.00` (`26.7%`, MRR `0.3643`) | `18.00` (`17.8%`, MRR `0.3490`) | **`32.00` (`31.7%`, top-3 `50.5%`, MRR `0.4552`)** |
| **Online Boutique (`n=56`)** | `17.31` (`30.9%`, MRR `0.4889`) | `25.00` (`44.6%`, `cpu_contention` **`81.2%`**, `cpu_consumed` **`70.0%`**) | `8.00` (`14.3%`) | **`26.00` (`46.4%`, top-3 `66.1%`, top-5 `78.6%`, MRR `0.6184`, `exception` `57.1%`)** |
| **TrainTicket (`n=45`)** | `1.20` (`2.7%`, MRR `0.0934`) | `2.00` (`4.4%`, MRR `0.1017`) | **`10.00` (`22.2%`, `return` `63.6%`, MRR `0.3060`)** | `6.00` (`13.3%`, MRR `0.2521`) |

**Key scientific insight (information gain vs fusion):** Adding traces + logs delivered **`+73%` relative overall top-1 (`18.3% → 31.7%`)** and **`8.3×` TrainTicket top-1 on `logs_only` (`2.7% → 22.2%`, `return` `4.5% → 63.6%`)**. However, naive fixed-weight fusion diluted TrainTicket log hits (`10 → 6`) due to noisy TrainTicket metrics/traces, and `network_delay` (`0/14` TS, `2/16` OB) remains hard without span-level client-vs-server network RTT decomposition.

### B. ITBench-Lite HTTP Range onset-aligned traces (**EXPOSED diagnostic — REJECTED**)
Script: [`titan_omega_itbench_range.py`](../../../scripts/titan_omega_itbench_range.py), artifact: [`itbench_range_multimodal_results.json`](itbench_range_multimodal_results.json).
Streamed `419.99 MB` (`12/35` non-zero binary-searched Range seeks, `19.09` avg edges, `0 B` raw disk). `range_aligned_multimodal` achieved **`11.00/31` service top-1 / `14.00/31` top-3 / `MRR 0.4481`** vs `loso_onset_tfidf` `11.00/31` / `15.00/31` / `0.4544` (`range_aligned_trace_only` `2.00/31`). **Rejected — not promoted** (raw trace error-rate jumps inside onset windows are dominated by upstream `frontend-proxy` timeouts when downstream pods stall/throttle).

## 4. P0 — Fresh Untouched Backblaze Q4 2025 (14-Day Selective Range Slice)

Script: [`titan_omega_backblaze_q4.py`](../../../scripts/titan_omega_backblaze_q4.py), artifact: [`backblaze_q4_2025_results.json`](backblaze_q4_2025_results.json).
**Scope:** `2025-10-01` .. `2025-10-14` (`4,648,068` rows, `192` unique failures, `102.15 MB` exact-`int64` zstd Parquet, `0 B` raw CSV retained, `blake2b`-64 hashed serials). Zero prior OpsBlaze exposure. **Explicitly NOT full 92-day Q4 2025** (B2 throttles single Range streams to `0.11 MB/s`; ingested via 14 parallel Range streams).

Strict chronological split: Fit `Oct 1–7` (`232,014` sampled 1:10 negs, `259` pos) | Cal `Oct 8–9` (`663,754` full, `66` pos, **thresholds frozen here**) | Test `Oct 10–11` (`664,843` full, `45` pos, `Oct 12–14` label buffer).

| Model | `@1.0/1k` Realized | TP/45 (Recall) | Precision | Lead (d) | PR-AUC | Brier | ECE | `@0.5/1k` TP/45 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **`baseline_raw_lr`** | `0.993/1k` | **`10/45` (`22.2%`)** | **`1.52%`** | `1.5` | **`0.0583`** | `0.000131` | `0.001043` | **`8/45` (`17.8%`)** |
| `baseline_raw_hgb` | `0.954/1k` | `4/45` (`8.9%`) | `0.63%` | `2.5` | `0.0084` | `0.000107` | `0.000786` | `4/45` (`8.9%`) |
| `candidate_hw_longitudinal_hgb` | `0.975/1k` | `7/45` (`15.6%`) | `1.08%` | `2.0` | `0.0189` | `0.000118` | `0.000804` | `7/45` (`15.6%`) |
| `candidate_survival_blend` | `0.961/1k` | `7/45` (`15.6%`) | `1.10%` | `2.0` | `0.0308` | `0.000112` | `0.000883` | `7/45` (`15.6%`) |

**Honest disposition:** While `candidate_hw_longitudinal_hgb` and `candidate_survival_blend` beat `baseline_raw_hgb` (`+3/-0` paired at `1/1k`), **both are REJECTED against the strongest reproducible baseline (`baseline_raw_lr`: `10/45 = 22.2%`, `PR-AUC 0.0583`)**. Realized alert rates (`0.954–0.993/1k`) closely matched the frozen `1.0/1k` Cal budget, and the untouched holdout was NOT re-opened for tuning.

## 5. P1 — Multi-Process Local HA & Persistent PG16 Restart Recovery

- **Multi-process HA ([`multiprocess_ha_results.json`](multiprocess_ha_results.json), single-host NOT multi-node HA):** `2` independent OS admission processes + `2` independent OS outbox drainer processes on isolated loopback PG16:
  - Global cap `40`: **exact `40` admitted** (never breached across 80 concurrent cross-process attempts).
  - Tenant cap `25`: **exact `25` noisy-tenant rows** (never breached).
  - Cross-process idempotency (`16` concurrent identical requests across 2 processes): **`1` unique incident ID**.
  - `16` excess burst requests shed cleanly with **`503:REQUEST_INTAKE_BUSY`** (zero 500s).
  - Outbox across 2 OS processes: **`40/40` claimed, `40` unique, `0` duplicates, `40` acked, `0` undelivered**.
- **Persistent PG16 stop/restart durable recovery ([`pg_restart_recovery.json`](pg_restart_recovery.json)):** Actually stopped and restarted PostgreSQL 16 mid-recovery (`pg_restart_ms=2,743.58 ms`): `pre_restart_state=UNKNOWN` (`receipt=CONFIRMED`) → `post_restart_state=VERIFIED` (`target_healthy=true, target_version=2, receipt_count=1`).

## 6. Verification Matrix

| Gate | Result |
|---|---|
| Primary backend `pytest` (`--ignore=tests/test_genesis34_forward_trajectory.py`) | **`5,434 passed, 2 skipped, 82 deselected, 11 warnings, 785 subtests passed`** (`574.46 s`) |
| Omega + Hardening + Ascension `pytest` (WAL recovery labs) | **`20 passed`** (`34.63 s`) |
| Isolated `scikit-learn 1.8.0` (`.venv\sklearn18`) | **`5 passed`** (`3.89 s`) |
| Isolated native PG16 + Temporal (`-m "integration or pg_e2e"`) | **`82 passed`** (`162.47 s`) |
| `compileall -q backend scripts tests` | **EXIT 0** |
| `ruff check backend tests scripts/titan_omega_*.py scripts/titan_*_recovery_lab.py --select F,W,B023,ISC004` | **EXIT 0** |
| `bandit -q -ll -r backend` | **EXIT 0** |
| `lint-imports.exe` | **6 kept, 0 broken** |
| `scripts/check_python_imports.py` | **1,499 modules, 4,027 edges, 0 cycles** |
| `scripts/check_migrations.py` | **64 migrations, head `0064_durable_agentic_defense`** |
| `scripts/check_secrets.py` | **3,066 tracked paths clean** |
| Frontend freeze (`git diff f4ac067 -- frontend/`) | **0 lines changed** |
| `npm --prefix frontend run build` | **EXIT 0** (`1.65 s`) |
| `node --experimental-strip-types --test frontend/tests/*.test.mjs` | **`72/72` passed** |
| `depcruise --config frontend/.dependency-cruiser.cjs frontend/src` | **0 violations** (`37` modules, `85` deps) |

## 7. Rejected Candidates & Honest Limitations

1. **ITBench `range_aligned_multimodal`:** Rejected (`MRR 0.4481` vs `0.4544`).
2. **Backblaze Q4 2025 `candidate_hw_longitudinal_hgb` & `candidate_survival_blend`:** Rejected vs `baseline_raw_lr` (`7/45` vs `10/45`, `PR-AUC 0.0189/0.0308` vs `0.0583`); 14-day slice is NOT full 92-day Q4.
3. **Nezha naive fixed-weight fusion on TrainTicket:** Diluted `logs_only` (`10/45 → 6/45`); `network_delay` remains weak (`0/14` TS, `2/16` OB).
4. **Live `ops.*` evidence gap:** Advanced Tier 3 algorithms (fast temporal, source-basis, resource-Pareto, hardware forecast) stay strictly research-only until live collectors emit grounded replicate/topology evidence.
5. **Single-host scope:** Multi-process HA is single-host loopback PG16 (not multi-node distributed HA); commercial comparison remains architectural/open-benchmark only (no SaaS head-to-head).
6. **Raw data hygiene:** All raw downloaded caches (`cmapss`, `itbench_lite`, `nezha`, `nezha_rca`, `backblaze_q4_2025`) remain strictly outside Git/OneDrive under `%LOCALAPPDATA%\OpsBlazeCache\`.
