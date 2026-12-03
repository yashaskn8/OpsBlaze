# G2 Independent Acceptance Packet — External Target Adapter Qualification

- **Gate ID**: `G2` ([`docs/production-acceptance-gates.md`](../../production-acceptance-gates.md)) | **Tracker**: [`yashaskn8/OpsBlaze#1`](https://github.com/yashaskn8/OpsBlaze/issues/1)
- **Current Acceptance Disposition**: **`BLOCKED`** (Engineering Status: `IMPLEMENTED` / `TESTED` simulator & offline verifier only)
- **Independent Owners Required**: Provider Witness + Security Reviewer + Release Owner (3 distinct externally pinned Ed25519 keys)

## 1. Local Engineering Evidence Verified
- **Code & Verifier**: [`backend/adapters/qualification.py`](../../../backend/adapters/qualification.py), [`backend/adapters/simulator.py`](../../../backend/adapters/simulator.py), `tests/test_adapter_conformance.py`, `tests/test_external_adapter_qualification.py`.
- All 14 required failure scenarios (`first-apply`, `duplicate-call`, `competing-workers`, `stale-fence`, `target-version-cas`, `permit-expiry`, `external-edit`, `effect-identity-mismatch`, `lost-reply-after-commit`, `status-outage`, `oracle-outage`, `partial-apply`, `retention-gap`, `status-recovery`) and schema/signature digests are verified offline (`LAB_PASS` / `EVIDENCE_INTEGRITY_VALID_ONLY`).
- Live RepoLens integration remains strictly read-only (`auto_execute = false`, `promotion_eligible = false`). Zero non-simulator adapters are enabled in `Settings.effect_adapter` (`Literal["simulator"]`).

## 2. Required External Actions Before G2 Can Leave `BLOCKED`
1. Authorize one narrow disposable external provider sandbox with separate read-only status and independent postcondition observers.
2. Execute all 14 real provider failure scenarios verifying provider-side monotonic fencing / atomic CAS, immutable `effect_id`, documented idempotency retention, bounded retry, and safe `UNKNOWN` handling without blind retry.
3. Bind raw trace SHA-256 digests to exact commit, adapter code/config/contract digests, and have **3 independent human signers** (`provider_witness`, `security_reviewer`, `release_owner`) sign and verify via `python -m backend.adapters.qualification`.
