# Database Reliability & Disaster Recovery Drill Report

## 1. Native PostgreSQL 16 Backup & Restore Drill (Measured `2026-11-27`)

Executed against disposable native PostgreSQL 16.16 (`127.0.0.1:55435`) at commit `b0984ad`:

| Phase | Command / Action | Measured Duration | Result |
|---|---|---:|---|
| Migration upgrade (`0001 -> 0054`) | `alembic upgrade head` | `3,415.56 ms` | `0054_evidence_lifecycle` active |
| Schema drift check | `alembic check` | `1,882.17 ms` | Zero drift detected |
| Rollback & re-upgrade verification | `alembic downgrade 0053_eval_canary_adapters` -> `upgrade head` | `1,550.87 ms` + `1,507.35 ms` | Clean reversible DDL |
| Native PG concurrency & failover tests | `pytest -m "integration and pg_e2e"` (`test_pg_projector_role`, `test_pg_redrive_concurrency`, `test_pg_two_worker_failover`, `test_pg_restore_sentinel`) | `7,686.06 ms` (`5.66s` pytest) | `3 passed` (`pg_e2e` subset) |
| Seed synthetic restore sentinel | `scripts/pg_restore_smoke.py seed` | Included in drill | Revocations, `UNKNOWN` effect, `START_WORKFLOW` pending intent |
| Logical backup (`pg_dump --no-owner --no-acl`) | `pg_dump.exe -U opsblaze -d opsblaze` | `337.39 ms` | **`105,587 bytes`** SQL archive |
| Fresh database restore (`psql`) | `psql.exe -d opsblaze_restore_omega -v ON_ERROR_STOP=1` | `1,596.65 ms` | Clean schema + data load |
| Restricted role grant & trigger lock reapplication | `psql.exe -d opsblaze_restore_omega -f scripts/projector_grants.sql` | `153.73 ms` | `opsblaze_projector` grants & 2 outbox RLS policies restored |
| Post-restore invariant verification | `scripts/pg_restore_smoke.py verify` | `3,807.40 ms` | **`PASS` (`production_certified: false`)** |

- **Measured Single-Host Restore + Regrant Time (Synthetic RTO)**: **`1,750.38 ms`** (`psql_restore_ms` + `regrant_ms`).
- **Measured Data Loss on Restored Sentinel Records (RPO)**: **0** — preserved `revocation_rows=2`, `identity_revocation_preserved=true`, `idp_event_replay_fence_preserved=true`, `unresolved_effect_state_preserved="UNKNOWN"` (`attempt_count=1`), `capsule_status="REVOKED"`, `pending_temporal_start_preserved=true` (`attempt_count=2`), `rls_tables_preserved=7`, `forged_capsule_denied_after_restore=true`, and verified pending Temporal starts remained hidden from `opsblaze_projector`.

## 2. Native Temporal Workflow Replay & Interruption Recovery

Executed `.venv\Scripts\python.exe -m pytest -q -m "integration or not integration"` across `test_temporal_history_replay.py`, `test_temporal_worker_restart.py`, `test_temporal_dispatch_recovery.py`, `test_temporal_signal_idempotency.py`, and `test_temporal_workflow.py`:
- Result: **`9 passed in 12.14s`**.
- Verified pinned source history replay without nondeterminism errors, worker shutdown/restart across `INVESTIGATING`, `AWAITING_APPROVAL`, and `EXECUTING`, duplicate signal idempotency, and outbox crash recovery without repeating applied effects.

## 3. Conditional Limits (`G3` Remains `BLOCKED`)

The paired single-host drill at `01afb3656d7acec8ad096fd1bf9130e07e79538d` passed in the [native PostgreSQL and Temporal CI job](https://github.com/yashaskn8/OpsBlaze/actions/runs/46049377476). It stages a workflow with a pending acknowledgment, stops Temporal, restores a cold copy and a PostgreSQL dump into separate stores, and checks the original workflow history. The restored dispatcher acknowledges the row with the same run ID. The drill also passed on Windows with PostgreSQL 16.16 and Temporal CLI 1.10.1.

The candidate CI drill records elapsed monotonic time from creation of the restore destination through validation of the restored PostgreSQL records, Temporal history and dispatcher reconciliation. It also records how many verified sentinel records were lost. That count measures this quiesced synthetic snapshot. Time-based RPO under active writes and recovery on an independent host require separate measurements.

The drill uses a quiesced single-host snapshot window and synthetic data. Continue to require independent evidence of physical multi-host availability, network partition recovery, RPO, RTO and failover for G3.


## 4. Stage 4 Paired PG16 + Temporal Restore & Live Worker Crash Failover Drills (`ab20cdf`)

1. **Paired PG16 + Temporal Cold Restore Drill (`scripts/pg_restore_smoke.py verify`, `.venv/opsblaze-native/stage4-dr-drill.json`)**:
   - **Result**: `PASS` (`0061_incident_coordination`, `production_certified: false`).
   - **Measured RTO (`recovery_elapsed_ms`)**: **`4,844 ms`** (~`4.84 s` across `pg_restore --no-owner --no-acl`, `scripts/projector_grants.sql`, Temporal SQLite copy, and full invariant verification).
   - **Measured RPO upper bound (`recovery_point_age_upper_bound_ms`)**: **`2,610 ms`**, `loss_of_verified_sentinels = 0`, `rls_tables_preserved = 7`, `outbox_rls_policies_preserved = 2`.
2. **Live Dispatcher + Incident Worker Hard-Kill Failover Drill**:
   - Admitted 2 incidents until started in Temporal, hard-killed (`SIGKILL` / `TerminateProcess`) both `dispatcher` and `incident_worker`, admitted 3 more incidents while workers were down, and spawned replacement workers.
   - **Outcome**: All **5 / 5** incidents reached `NEEDS_REVIEW` cleanly with **`failover_rto_seconds = 10.728 s`**, **`rpo_data_loss_incidents = 0`**, **`duplicate_executions = 0`**, and **`undelivered_start_intents = 0`**.
   - **G3 Boundary**: Single-host synthetic drills do not certify multi-host HA (`G3`).


## Phase F V1 Community Candidate Restart & Recovery Check (`fcbab89`)

Executed `scripts/verify_community_candidate.py --measure-restart` against an isolated native PostgreSQL `16.16` database, Temporal dev server, and production-built frontend (`frontend/dist`) at commit `fcbab896b66b51957887a153785e3f0775dce5e7` (`artifact_sha256: be28fc1cda932ea82c2324c4ab4bebcb17dc1c6bde164295acf3ed86daf8e33a`):

- **Overall Result**: **`PASS`** (`20.779 s` elapsed)
- **Checks Executed**: `migrations`, `schema_drift`, `simulator_conformance`, `liveness`, `readiness`, `built_ui`, `anonymous_refusal`, `reviewer_separation`, `durable_simulator_recovery`, `verified_postcondition`.
- **Bounded Restart Profile (`LOOPBACK_SIMULATOR_BURST`)**:
  - `requests`: `12` against `tenant_active_cap: 4` -> **`4` accepted (`202`), `8` shed (`429`)** (`admission_p95_ms: 266.937 ms`).
  - `durable_backlog_before_restart`: `4`
  - **`restart_to_drained_ms`: `3,290 ms`** (`post_drain_admitted: true`, `post_drain_admission_ms: 22.516 ms`)
  - **`unexpected_effects`: `0`**
- **Scope Boundary**: Native single-host community loopsback verification only (`single_host_workload: null`); external multi-host HA failover (`G3`) remains blocked.


## Step 7 Isolated Staging Chaos, OTLP & Backup/Restore Drill (`phase7-staging-drill.json`)

Executed against disposable isolated PostgreSQL `16.16` (Alembic head `0061_incident_coordination` + `projector_grants.sql`), WAL-backed Temporal dev server (`--db-filename`), loopback OTLP HTTP/protobuf collector, `backend.community` API, `dispatcher`, and 2 `incident_worker` processes (`752d58cb`):

- **Workload & Chaos Recovery**: Submitted `25` multi-tenant incidents (`10` sustained across `tenant-a`/`tenant-b`, `10` concurrent burst, plus `5` admitted while `dispatcher`, both workers, and Temporal WAL server were down mid-flight). Restarted WAL Temporal + workers: **`25 / 25` recovered to `NEEDS_REVIEW` (`chaos_recovery_seconds = 16.078 s`, `total_drill_seconds = 21.773 s`)** with **`0` lost incidents**, **`0` undelivered `START_WORKFLOW` outbox rows**, and **`0` duplicate or unauthorized `EffectReceipt`s**.
- **Tenant & Authorization Enforcement**: Verified cross-tenant incident GET returned **`404`**, wrong operator token returned **`401`**, and operator token on reviewer `/decisions` returned **`403`**.
- **Logical `pg_dump` -> `pg_restore` Parity**: **`pg_restore_parity: true`** across `incident` (`25`), `outbox` (`25`), `ui_event` (`75`), `policy_assignment` (`25`), and `effect_receipt` (`0`).
- **Live Telemetry**: Loopback OTLP collector ingested **`245` spans (`20` posts)** and **`75` metrics (`35` posts)**.
- **Re-verified V1 Community Candidate (`scripts/verify_community_candidate.py --measure-restart` at `752d58cb`, `phase7-v1-community.json`)**: **`PASS`** in `20.411 s`, `restart_to_drained_ms = 3,475 ms`, `post_drain_admitted = true`, `post_drain_admission_ms = 12.972 ms`, `unexpected_effects = 0`. External multi-host `G3` remains blocked.
