# G3 Independent Acceptance Packet — Multi-Host Recovery, Restore & Operational Reliability

- **Gate ID**: `G3` ([`docs/production-acceptance-gates.md`](../../production-acceptance-gates.md)) | **Tracker**: [`yashaskn8/OpsBlaze#1`](https://github.com/yashaskn8/OpsBlaze/issues/1)
- **Current Acceptance Disposition**: **`BLOCKED`** (Engineering Status: `IMPLEMENTED` / `PARTIALLY VERIFIED` on single-host PG16 + Temporal)
- **Independent Owners Required**: Platform Owner + Independent Reliability Reviewer

## 1. Single-Host Engineering Evidence Verified (Does Not Establish Multi-Host HA)
- **Paired PG16 + Temporal Restore**: [`pg_restore_smoke.py`](../../../scripts/pg_restore_smoke.py) -> [`pg_temporal_restore_evidence.json`](../pg_temporal_restore_evidence.json) (`loss_of_verified_sentinels = 0`, revoked identities, IdP event replay fence, `UNKNOWN` effect receipt, pending `START_WORKFLOW` outbox, Temporal workflow history, RLS policies, and restricted `opsblaze_projector` grants all preserved).
- **Read-Only G3 Recovery Audit**: [`backend/workers/recovery_audit.py`](../../../backend/workers/recovery_audit.py) + systemd unit contracts ([`scripts/check_native_services.py`](../../../scripts/check_native_services.py)).
- **Explicit Limitation**: Two processes on one runner/host do NOT establish physically/virtually independent hosts or multi-host Temporal/PG HA.

## 2. Required External Actions Before G3 Can Leave `BLOCKED`
1. Provision >= 2 independently inventoried physical or virtual staging hosts with native PostgreSQL 16 (managed backups + replica) and persistent Temporal backed by PostgreSQL (not SQLite).
2. Inject mid-flight worker/RPC kills after PG commit, Temporal start, effect `SENT`, remote commit, and pre-ACK; record timestamped hardware/versions, RPO, RTO, p50/p95/p99 latency, and zero duplicate logical effects under preregistered load.
3. Rehearse isolated snapshot restore of both PG16 and Temporal persistence and complete security review of restored RLS, revoked identities, and grants before reopening mutation paths.
