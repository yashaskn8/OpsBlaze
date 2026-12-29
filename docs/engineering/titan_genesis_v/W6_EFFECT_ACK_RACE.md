# Native gateway: lost reply after independent status reconciliation

Preserve the receipt state machine and one-winner dispatch boundary. Only the
disposable simulator is exercised; no real target, production response,
external action, new permission or new approval gate is enabled.

At source 9ff4ce44772fbe595a256c0bdb092697703a6acc, the dispatch path marked
a receipt SENT then awaited the simulator. After a successful commit, an
independent status reconciliation could persist VERIFIED before a late
TimeoutError or ConnectionError reached the original caller. That exception
handler tried to transition the same receipt to UNKNOWN; the monotonic state
machine correctly rejected it, but the original dispatch failed with an
unhandled EffectConflict. A parallel case where the read-only reconciler had
persisted CONFIRMED but independent target witness was unavailable also failed,
rather than returning an honest UNKNOWN.

All three executable local controls failed on the original revision. They use
a real in-memory SQLite simulator, one dispatched effect, durable receipt
state, separate status-only reconciliation, and an unavailable acknowledgment
or independent witness. No fake affirmative receipt or external effects.

The correction catches only the EffectConflict when recording UNKNOWN after
an already-dispatched transport failure, then performs existing status-only
reconciliation on the exact immutable effect identity. Never retry apply or
replace a more advanced receipt with stale state. Existing review and
observation checks remain unchanged; unavailable independent witness still
returns UNKNOWN and retains CONFIRMED, not automatic verification. A later
valid witness can reconcile once. Original permitted/idempotent calls remain.

Actual results:
- Original same final test file: 3 failed in 1.07s. Log SHA256
  78f6b5af6114d438323512e5802737cdb31d971fd88770499e6feafbfa03f1a4.
- Corrected scoped simulator, effect receipt, lineage and nearby fail-closed
  suite: 86 unique test nodes passed, no failure/skip, 16.32s; all three new
  controls pass, exact single application verified and unresolved oracle
  does not confer certainty. JUnit SHA256
  a3103699dcec859b6dfe73fdd83fdb7dadc8fe850443f7e97105286bbddc7eb9.
- No native PostgreSQL locking/concurrency or Temporal cumulative
  qualification is inferred from local SQLite interleavings. This correctness
  fix preserves attempt and identity checks and does not improve model
  detection/RCA accuracy.
