# Native local simulator: current qualification at dispatch

Separate from the lost-ack fix in 9a0cc37, the plan-bound dispatcher used to
check adapter qualification before obtaining a resource reservation, but not
inside the actual SENT/approval-consumption boundary.

On exact source 9ff4ce44772fbe595a256c0bdb092697703a6acc, three disposable
SQLite controls first qualified the real local simulator and created an
approved, valid evidenced plan. After the successful initial precheck and
actual reservation, the current qualification changed to failed, expired,
or absent. The original dispatch returned VERIFIED in all three cases,
contrary to the current-qualification requirement, and did not block the
simulator effect. The repair reuses the existing conformance reader before
consuming the approval in the plan-bound receipt transaction. The same three
controls now return NEEDS_REVIEW, keep grant unconsumed/APPROVED, record zero
attempts, retain target version/health, and release the reservation. The
ordinary valid path is unchanged.

Two further actual report integrity issues:

- Malformed conformance JSON structures (null, mapping instead of list,
  non-mapping row, unhashable scenario) threw exceptions rather than producing
  a fail-closed eligibility verdict. A malformed persisted LAB_PASS envelope
  demonstrated the same failure. A bounded exact roster reader now rejects
  these shapes, duplicate/missing scenarios and nonliteral boolean passes.
- When a passing and failing record have the same latest timestamp, a random
  UUID is not revision ordering. Prior selection could admit the pass solely
  because its UUID sorted first. Read a single-statement latest timestamp
  cohort, bounded at 64 with a sentinel; any invalid tied record or overflow
  means not qualified. Multiple equally timed valid complete passes continue
  to qualify; an older failure does not override a strictly newer valid pass.

Neither the checks nor the digest receipt establish physical target trust,
external certification, global serializability of concurrent qualification
writers, or real-world permission. The new tied check bounds returned rows,
not arbitrary persisted JSON byte sizes. There is no new external adapter,
network operation, API authority, or mutation of a protected evaluation.
Existing recursive status transition-conflict reconciliation remains unchanged;
sustained malicious contentions and arbitrary writer rollback are not
qualified. Two additional actual local late-ack controls ensure a confirmed
receipt whose original identity no longer qualifies (foreign adapter or
different permit digest) returns NEEDS_REVIEW, performs no further witness
read and never reapplies; original single attempt remains.

## Exact local evidence

| Frozen original mechanism | Outcome before correction |
|---|---|
| Failed, expired or absent current conformance after reservation | 3 false-VERIFIED outcomes, all 3 controls failed |
| Malformed conformance shapes/actual persisted envelope | 5 test failures from exceptions, 3 already passed |
| Equal clock pass-first conflict and 65-row overflow, plus unaffected controls | 2 failed, 3 passed |

Original full-case log SHA256: qualification
4dfb31aaed60134530e62d9c8cb7b815a3e6a74378ce1b3a9a2dc4d8f2ebcee7;
malformed 7fab631321ab3aed97cfb864975cd2cc764afa7b2e65aeb186ed0188880a93c8;
ties e62fdbcfa413d913d4a82a0c022b8ffc06ebe1f8e46e7c89716aa3c362097b61.

Final combined exact local scope: 153 unique nodes pass, 0 failures/errors/skips,
1 marker-deselected, 66.16 seconds. Includes all prior lost-ack, new identity and
qualification guards plus native simulator, approval, revocation, receipt
integrity, shape, lineage and local API boundary controls. JUnit SHA256
bbe4383a1f717ebb91159b25f0217df83227cf0bfe63d8a7e1e89668abdbf6.
No native PostgreSQL locking or Temporal cumulative execution is asserted.
No analytical accuracy improvement is inferred.
