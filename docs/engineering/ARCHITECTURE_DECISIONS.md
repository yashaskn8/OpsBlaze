# Community architecture decisions

## ADR-001: PostgreSQL owns state and the outbox

**Context.** Incident admission, approval and effects must survive retries and process loss. A Temporal start can succeed before the dispatcher receives its reply.

**Decision.** Commit domain writes and their outbox intent in one PostgreSQL transaction. Use a deterministic Temporal workflow ID and a bounded dispatcher that acknowledges by claim version after delivery. PostgreSQL also serializes effect receipts and fences.

**Consequences.** Status shown in the workbench can lag the workflow. A retry preserves intent, workflow and effect identities. Recovery must account for both durable stores. The native dispatcher, admission and paired-restore tests cover these boundaries. [Native verification and release evidence](RELEASE_VERIFICATION.md)

## ADR-002: Community uses native single-host services

**Context.** The supported lab runs from one native installation and needs a recovery path with clear ownership.

**Decision.** Package a loopback API and a Temporal development service with a persistent SQLite history file. Keep PostgreSQL native. Install the release from the attested archive and run the clean-install check on a fresh runner. The Linux service units provide separate OS identities, resource limits and a protected Temporal state directory.

**Consequences.** Capture PostgreSQL and Temporal together during a quiesced snapshot. The current accepted use is a simulator lab. Independently provisioned failover, reboot and clean-host recovery measurements require further evidence. [Native service units](../../deploy/systemd/README.md) · [Recovery drill](RECOVERY_DRILL_REPORT.md)

## ADR-003: Limit the experience projector to its own database principal

**Context.** The worker that derives lesson candidates needs consent and source provenance. It must avoid reading source excerpts or delivering Temporal intents.

**Decision.** Use a separate PostgreSQL login with restricted column access, row-level policies and a bounded projection-order check. Maintain the privileges in migration-backed schema and an explicit restore grant script. Any restored or expired content must remain ineligible until the corresponding consent and validity predicates pass.

**Consequences.** Migrations, rollback and restore verification inspect effective role permissions. A maintainer rotating credentials or restoring an archive must reapply the documented grants before starting the projector. [Security review](SECURITY_REVIEW.md) · [Field inventory](DATA_INVENTORY.md)

## ADR-004: Model calls can advise only the deterministic simulator

**Context.** A model provider can fail, time out, return ambiguous output or spend beyond expectations. Investigators need a reproducible record that excludes raw incident data.

**Decision.** Pin the advisory protocol and reserve tokens in PostgreSQL. Send a fixed observation after checking fresh evidence. The provider can choose one of two typed, argument-free functions. The capability gateway resolves the actual target, and the human approval path owns effects.

**Consequences.** Replays use durable advisory outcomes and preserve due attention to fresh evidence. Provider failure selects a deterministic fallback. SDK and workflow tests verify contract behavior. Demonstrated model benefit requires a separate controlled comparison and independent evidence before production. [Advisory register](ADVISORY_REGISTER.md)
