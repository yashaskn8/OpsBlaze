# G3 Independent Acceptance Packet — Multi-Host Recovery, Restore & Operational Reliability

- **Gate ID**: `G3` ([`docs/production-acceptance-gates.md`](../../production-acceptance-gates.md)) | **Tracker**: [`yashaskn8/OpsBlaze#1`](https://github.com/yashaskn8/OpsBlaze/issues/1)
- **Current Acceptance Disposition**: **`BLOCKED`** (Engineering Status: `IMPLEMENTED` / `PARTIALLY VERIFIED` on single-host PG16 + Temporal)
- **Independent Owners Required**: Platform Owner + Independent Reliability Reviewer

## 1. Single-Host Engineering Evidence Verified (Does Not Establish Multi-Host HA)
- **Native PG16 + Persistent Temporal Fault-Injection, Load & Restore Qualification** ([`g3_fault_and_load_qualification.py`](../../../scripts/g3_fault_and_load_qualification.py) -> [`g3_fault_and_load_evidence.json`](../g3_fault_and_load_evidence.json)):
  - 4 OS-process & boundary fault drills (dispatcher kill after PG commit, lost ACK after `start_workflow`, worker kill mid-workflow + replacement failover, lost reply after `SENT` -> `UNKNOWN` -> independent reconcile): `1` applied effect and `0` duplicates per drill.
  - 40-incident concurrent load (`4` tenants, `2` worker OS processes): `40/40` verified (`1.218` incidents/sec vs `0.856` baseline, `0` duplicate logical effects, admission latency `p50=922.0 ms` / `p95=1250.0 ms` vs `593.0/719.0 ms` baseline under transactional `pg_notify` burst, E2E latency `p50=28110.0 ms` / `p95=31953.0 ms` vs `39000.0/43890.0 ms` baseline), `recovery_audit` exit code `0`.
  - Paired PG16 + Temporal SQLite restore into isolated DB: backup `390.0 ms`, RTO `3281.0 ms`, `0` lost verified records (`restored_recovery_audit_exit_code=0`). (`multi_host_certified=false`; single Windows host non-HA Temporal SQLite).
- **Native PG16 Continuous WAL Archival PITR + Persistent Temporal Recovery** ([`run_titan_temporal_recovery.py`](../../../scripts/run_titan_temporal_recovery.py) -> [`TITAN_TEMPORAL_RECOVERY.json`](../TITAN_TEMPORAL_RECOVERY.json)):
  - Online `pg_basebackup` (`39.71 MB`) + `5` archived WAL segments (`67.11 MB`) + `recovery.signal` PITR recovered `7,000` signed security events (`6,000` pre-backup + `1,000` post-backup purely via WAL), `24` SHA-256 hash-chained durable agentic audit entries, durable memory, and suspension controls (`RPO = 0`, `RTO = 3.195s`).
  - Native Go Temporal CLI (`1.32.2`, `activity_failure_include_heartbeat = true`, zero warnings, heartbeat retry survival verified) persisted to `--db-filename` (`700.4 KB`), terminated, restored into an isolated Standby server, and `2` persisted workflow histories replayed via `Replayer`. (`multi_host_certified = false`; single-host non-HA SQLite Temporal).
- **Paired PG16 + Temporal Restore**: [`pg_restore_smoke.py`](../../../scripts/pg_restore_smoke.py) -> [`pg_temporal_restore_evidence.json`](../pg_temporal_restore_evidence.json) (`loss_of_verified_sentinels = 0`, revoked identities, IdP event replay fence, `UNKNOWN` effect receipt, pending `START_WORKFLOW` outbox, Temporal workflow history, RLS policies, and restricted `opsblaze_projector` grants all preserved).
- **Read-Only G3 Recovery Audit**: [`backend/workers/recovery_audit.py`](../../../backend/workers/recovery_audit.py) + systemd unit contracts ([`scripts/check_native_services.py`](../../../scripts/check_native_services.py)).
- **Explicit Limitation**: Two processes on one runner/host do NOT establish physically/virtually independent hosts or multi-host Temporal/PG HA.

## 2. Required External Actions Before G3 Can Leave `BLOCKED`
1. Provision >= 2 independently inventoried physical or virtual staging hosts with native PostgreSQL 16 (managed backups + replica) and persistent Temporal backed by PostgreSQL (not SQLite).
2. Inject mid-flight worker/RPC kills after PG commit, Temporal start, effect `SENT`, remote commit, and pre-ACK; record timestamped hardware/versions, RPO, RTO, p50/p95/p99 latency, and zero duplicate logical effects under preregistered load.
3. Rehearse isolated snapshot restore of both PG16 and Temporal persistence and complete security review of restored RLS, revoked identities, and grants before reopening mutation paths.
